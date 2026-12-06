import json
import math
import pytest

from scripts.adjust_subtitles import POP_TAG, format_time_ass, generate_ass_from_file


def _run_generate(tmp_path, segments, *, gap_limit=0.5, mode="highlight", words_per_block=3,
                  enable_hook_header=False, hook_title=None, filename="000_sample_processed.json",
                  layout_mode=None, face_modes=None):
    input_json = tmp_path / filename
    output_ass = tmp_path / "output.ass"
    payload = {"segments": segments}
    if hook_title is not None:
        payload["hook_title"] = hook_title
    input_json.write_text(json.dumps(payload), encoding="utf-8")

    extra_kwargs = {}
    if layout_mode is not None:
        extra_kwargs["layout_mode"] = layout_mode

    generate_ass_from_file(
        input_path=str(input_json),
        output_path=str(output_ass),
        project_folder=str(tmp_path),
        base_color="&H00FFFFFF",
        base_size=24,
        highlight_size=28,
        highlight_color="&H0000FF00",
        words_per_block=words_per_block,
        gap_limit=gap_limit,
        mode=mode,
        vertical_position=150,
        alignment=2,
        font="Montserrat-ExtraBold",
        outline_color="&H00000000",
        shadow_color="&H00000000",
        bold=True,
        italic=False,
        underline=False,
        strikeout=False,
        border_style=1,
        outline_thickness=2,
        shadow_size=1,
        uppercase=False,
        face_modes=face_modes or {},
        remove_punctuation=False,
        enable_hook_header=enable_hook_header,
        hook_title=hook_title,
        **extra_kwargs,
    )
    return output_ass.read_text(encoding="utf-8")


def _dialogue_lines(ass_text, style=None):
    rows = []
    for line in ass_text.splitlines():
        if not line.startswith("Dialogue:"):
            continue
        parts = line.split(",", 9)
        row = {
            "layer": parts[0].split(":", 1)[1].strip(),
            "start": parts[1],
            "end": parts[2],
            "style": parts[3],
            "text": parts[9],
        }
        if style is None or row["style"] == style:
            rows.append(row)
    return rows


# ---------------------------------------------------------------------------
# Group 1: Clip-start preservation across modes and HookHeader settings
# ---------------------------------------------------------------------------

@pytest.mark.parametrize(
    "mode",
    [
        "highlight",
        "word_by_word",
        "palavra_por_palavra",
        "no_highlight",
        "sem_higlight",
        "unknown_fallback_mode",
    ],
)
@pytest.mark.parametrize("enable_hook_header", [False, True])
def test_clip_start_not_pulled_back_across_modes(tmp_path, mode, enable_hook_header):
    segments = [
        {
            "start": 0.4,
            "end": 1.4,
            "text": "Halo dunia",
            "words": [
                {"word": "Halo", "start": 0.4, "end": 0.8},
                {"word": "dunia", "start": 1.0, "end": 1.4},
            ],
        }
    ]
    ass_text = _run_generate(
        tmp_path,
        segments,
        gap_limit=0.5,
        mode=mode,
        enable_hook_header=enable_hook_header,
        hook_title="HOOK TEST" if enable_hook_header else None,
    )

    default_lines = _dialogue_lines(ass_text, style="Default")
    assert len(default_lines) == 2
    assert default_lines[0]["start"] == "0:00:00.40"
    assert default_lines[0]["end"] == "0:00:01.00"
    assert default_lines[1]["start"] == "0:00:01.00"
    assert default_lines[1]["end"] == format_time_ass(1.4)

    hook_lines = _dialogue_lines(ass_text, style="HookHeader")
    if enable_hook_header:
        assert len(hook_lines) == 1
        assert hook_lines[0]["layer"] == "1"
        assert hook_lines[0]["start"] == "0:00:00.00"
    else:
        assert hook_lines == []


# ---------------------------------------------------------------------------
# Group 2: Intra-block & cross-block pauses < gap_limit bridge forward; >= does not
# ---------------------------------------------------------------------------

def test_intra_and_cross_block_gap_bridging(tmp_path):
    segments = [
        {
            "start": 1.0,
            "end": 3.0,
            "text": "satu dua tiga empat",
            "words": [
                {"word": "satu", "start": 1.0, "end": 1.2},
                {"word": "dua", "start": 1.4, "end": 1.6},    # 0.2s intra-block pause (< 0.5)
                {"word": "tiga", "start": 2.0, "end": 2.2},   # 0.4s cross-block pause (< 0.5, >= 0.35 smart break)
                {"word": "empat", "start": 2.8, "end": 3.0},  # 0.6s pause (>= 0.5, not bridged)
            ],
        }
    ]
    ass_text = _run_generate(tmp_path, segments, gap_limit=0.5, words_per_block=3)
    lines = _dialogue_lines(ass_text, style="Default")

    assert [(r["start"], r["end"]) for r in lines] == [
        ("0:00:01.00", format_time_ass(1.4)),
        (format_time_ass(1.4), "0:00:02.00"),
        ("0:00:02.00", format_time_ass(2.2)),
        (format_time_ass(2.8), "0:00:03.00"),
    ]


# ---------------------------------------------------------------------------
# Group 3: Actual overlaps (intra-segment +0.05s, inter-segment, fully contained)
# ---------------------------------------------------------------------------

def test_intra_segment_minimum_duration_overlap(tmp_path):
    segments = [
        {
            "start": 1.0,
            "end": 1.5,
            "text": "cepat sekali",
            "words": [
                {"word": "cepat", "start": 1.0, "end": 1.3},
                {"word": "sekali", "start": 1.02, "end": 1.4},
            ],
        }
    ]
    ass_text = _run_generate(tmp_path, segments, gap_limit=0.5)
    lines = _dialogue_lines(ass_text, style="Default")

    assert [(r["start"], r["end"]) for r in lines] == [
        ("0:00:01.00", "0:00:01.05"),
        ("0:00:01.05", format_time_ass(1.4)),
    ]


def test_inter_segment_overlap_and_fully_contained_word(tmp_path):
    segments = [
        {
            "start": 1.0,
            "end": 2.0,
            "text": "awal panjang",
            "words": [
                {"word": "awal", "start": 1.0, "end": 1.5},
                {"word": "panjang", "start": 1.5, "end": 2.5},
            ],
        },
        {
            "start": 1.3,
            "end": 3.0,
            "text": "tumpang lanjut",
            "words": [
                {"word": "tumpang", "start": 1.8, "end": 2.2},  # fully contained inside 1.5..2.5
                {"word": "lanjut", "start": 2.3, "end": 2.9},   # partial overlap with clamped 2.5
            ],
        },
    ]
    ass_text = _run_generate(tmp_path, segments, gap_limit=0.5)
    lines = _dialogue_lines(ass_text, style="Default")

    assert [(r["start"], r["end"]) for r in lines] == [
        ("0:00:01.00", "0:00:01.50"),
        ("0:00:01.50", "0:00:02.50"),
        ("0:00:02.50", "0:00:02.50"),
        ("0:00:02.50", format_time_ass(2.9)),
    ]


# ---------------------------------------------------------------------------
# Group 4: gap_limit edge values (0.0 / None / negative) & timeline_data mid_time
# ---------------------------------------------------------------------------

@pytest.mark.parametrize("gap_limit", [0.0, None, -0.5])
def test_zero_or_invalid_gap_limit_does_not_bridge(tmp_path, gap_limit):
    segments = [
        {
            "start": 0.4,
            "end": 2.0,
            "text": "satu dua",
            "words": [
                {"word": "satu", "start": 0.4, "end": 0.8},
                {"word": "dua", "start": 1.0, "end": 1.4},
            ],
        }
    ]
    ass_text = _run_generate(tmp_path, segments, gap_limit=gap_limit)
    lines = _dialogue_lines(ass_text, style="Default")

    assert [(r["start"], r["end"]) for r in lines] == [
        ("0:00:00.40", "0:00:00.80"),
        ("0:00:01.00", format_time_ass(1.4)),
    ]


def test_timeline_mode_2_uses_post_extension_mid_time(tmp_path):
    final_dir = tmp_path / "final"
    final_dir.mkdir(parents=True, exist_ok=True)
    # Pre-extension mid_time for word1 (1.0..1.2) is 1.1 (mode 1).
    # Post-extension mid_time after bridging to 1.6 is 1.3 (mode 2).
    timeline = [
        {"start": 0.0, "end": 1.25, "mode": "1"},
        {"start": 1.25, "end": 2.0, "mode": "2"},
    ]
    (final_dir / "000_sample_timeline.json").write_text(json.dumps(timeline), encoding="utf-8")

    segments = [
        {
            "start": 1.0,
            "end": 1.8,
            "text": "bridge check",
            "words": [
                {"word": "bridge", "start": 1.0, "end": 1.2},
                {"word": "check", "start": 1.6, "end": 1.8},
            ],
        }
    ]
    ass_text = _run_generate(tmp_path, segments, gap_limit=0.5, mode="word_by_word")
    lines = _dialogue_lines(ass_text, style="Default")

    assert len(lines) == 2
    assert lines[0]["start"] == "0:00:01.00"
    assert lines[0]["end"] == "0:00:01.60"
    assert lines[0]["text"].startswith("{\\an5\\pos(180,320)}")


# ---------------------------------------------------------------------------
# Group 5: Negative start timestamp clamping
# ---------------------------------------------------------------------------

def test_negative_start_timestamp_clamped_to_zero(tmp_path):
    segments = [
        {
            "start": -0.5,
            "end": 0.6,
            "text": "mulai awal",
            "words": [
                {"word": "mulai", "start": -0.25, "end": 0.3},
                {"word": "awal", "start": 0.4, "end": 0.6},
            ],
        }
    ]
    ass_text = _run_generate(tmp_path, segments, gap_limit=0.5)
    lines = _dialogue_lines(ass_text, style="Default")

    assert [(r["start"], r["end"]) for r in lines] == [
        ("0:00:00.00", "0:00:00.40"),
        ("0:00:00.40", "0:00:00.60"),
    ]


# ---------------------------------------------------------------------------
# Group 6: Empty inputs, string/non-finite gap_limit, centisecond equality,
#          gaming+timeline mid_time, and missing-words / cross-segment fallback
# ---------------------------------------------------------------------------

@pytest.mark.parametrize("enable_hook_header", [False, True])
def test_empty_segments_list_handles_cleanly(tmp_path, enable_hook_header):
    ass_text = _run_generate(
        tmp_path,
        [],
        enable_hook_header=enable_hook_header,
        hook_title="EMPTY TEST" if enable_hook_header else None,
    )

    assert _dialogue_lines(ass_text, style="Default") == []
    hook_lines = _dialogue_lines(ass_text, style="HookHeader")
    if enable_hook_header:
        assert len(hook_lines) == 1
        assert hook_lines[0]["start"] == "0:00:00.00"
    else:
        assert hook_lines == []


def test_empty_words_and_blank_text_segment_skipped_cleanly(tmp_path):
    segments = [
        {"start": 0.1, "end": 0.5, "text": "", "words": []},
        {
            "start": 0.8,
            "end": 1.6,
            "text": "lanjut lagi",
            "words": [
                {"word": "lanjut", "start": 0.8, "end": 1.1},
                {"word": "lagi", "start": 1.3, "end": 1.6},
            ],
        },
    ]
    ass_text = _run_generate(tmp_path, segments, gap_limit=0.5)
    lines = _dialogue_lines(ass_text, style="Default")

    assert [(r["start"], r["end"]) for r in lines] == [
        ("0:00:00.80", "0:00:01.30"),
        ("0:00:01.30", "0:00:01.60"),
    ]


def test_string_gap_limit_bridges_short_gaps(tmp_path):
    segments = [
        {
            "start": 0.5,
            "end": 1.6,
            "text": "satu dua",
            "words": [
                {"word": "satu", "start": 0.5, "end": 0.9},
                {"word": "dua", "start": 1.2, "end": 1.6},
            ],
        }
    ]
    ass_text = _run_generate(tmp_path, segments, gap_limit="0.5")
    lines = _dialogue_lines(ass_text, style="Default")

    assert [(r["start"], r["end"]) for r in lines] == [
        ("0:00:00.50", format_time_ass(1.2)),
        (format_time_ass(1.2), format_time_ass(1.6)),
    ]


@pytest.mark.parametrize(
    "gap_limit",
    [math.nan, math.inf, -math.inf, "not-a-number"],
)
def test_non_finite_or_non_numeric_gap_limit_does_not_bridge(tmp_path, gap_limit):
    segments = [
        {
            "start": 0.5,
            "end": 1.6,
            "text": "satu dua",
            "words": [
                {"word": "satu", "start": 0.5, "end": 0.9},
                {"word": "dua", "start": 1.2, "end": 1.6},
            ],
        }
    ]
    ass_text = _run_generate(tmp_path, segments, gap_limit=gap_limit)
    lines = _dialogue_lines(ass_text, style="Default")

    assert [(r["start"], r["end"]) for r in lines] == [
        ("0:00:00.50", format_time_ass(0.9)),
        (format_time_ass(1.2), format_time_ass(1.6)),
    ]


def test_centisecond_exact_equality_on_fractional_and_subcentisecond_gaps(tmp_path):
    segments = [
        {
            "start": 1.004,
            "end": 2.1,
            "text": "satu dua tiga",
            "words": [
                {"word": "satu", "start": 1.004, "end": 1.201},
                # Sub-centisecond gap: 0.008s (< 0.5)
                {"word": "dua", "start": 1.209, "end": 1.456},
                # Fractional gap: 0.147s (< 0.5)
                {"word": "tiga", "start": 1.603, "end": 2.008},
            ],
        }
    ]
    ass_text = _run_generate(tmp_path, segments, gap_limit=0.5)
    lines = _dialogue_lines(ass_text, style="Default")

    assert len(lines) == 3
    assert lines[0]["end"] == lines[1]["start"] == format_time_ass(1.209)
    assert lines[1]["end"] == lines[2]["start"] == format_time_ass(1.603)


def test_gaming_mode_with_timeline_uses_post_extension_mid_time(tmp_path):
    final_dir = tmp_path / "final"
    final_dir.mkdir(parents=True, exist_ok=True)
    # Word 0 starts 1.0..1.2 (pre-extension mid=1.1 -> mode 1),
    # bridged forward to 1.6 (post-extension mid=1.3 -> mode 2).
    # Word 1 is 1.6..1.9 (mid=1.75 -> mode 1).
    timeline = [
        {"start": 0.0, "end": 1.25, "mode": "1"},
        {"start": 1.25, "end": 1.70, "mode": "2"},
        {"start": 1.70, "end": 3.0, "mode": "1"},
    ]
    (final_dir / "000_sample_timeline.json").write_text(json.dumps(timeline), encoding="utf-8")

    segments = [
        {
            "start": 1.0,
            "end": 1.9,
            "text": "BOOM normal",
            "words": [
                {"word": "BOOM", "start": 1.0, "end": 1.2, "is_shout": True},
                {"word": "normal", "start": 1.6, "end": 1.9},
            ],
        }
    ]
    ass_text = _run_generate(
        tmp_path,
        segments,
        gap_limit=0.5,
        mode="word_by_word",
        layout_mode="9:16_gaming_split",
    )

    style_lines = [l for l in ass_text.splitlines() if l.startswith("Style: Default")]
    assert len(style_lines) == 1
    style_parts = style_lines[0].split(",")
    assert style_parts[-5] == "2"
    assert style_parts[-2] == "400"

    lines = _dialogue_lines(ass_text, style="Default")
    assert len(lines) == 2
    assert lines[0]["start"] == "0:00:01.00"
    assert lines[0]["end"] == "0:00:01.60"
    assert lines[0]["text"] == f"{{\\an5\\pos(180,320)}}{POP_TAG}BOOM"
    assert lines[1]["start"] == format_time_ass(1.6)
    assert lines[1]["end"] == format_time_ass(1.9)
    assert lines[1]["text"] == "normal"


def test_segment_without_words_fallback_and_cross_segment_gap_bridging(tmp_path):
    segments = [
        {"start": 0.5, "end": 1.5, "text": "Satu dua"},
        {
            "start": 1.7,
            "end": 3.2,
            "text": "tiga empat",
            "words": [
                {"word": "tiga", "start": 1.7, "end": 2.0},     # 0.2s cross-segment gap (< 0.5)
                {"word": "empat", "start": None, "end": None},  # interpolated to 2.0..3.2
            ],
        },
        {"start": 3.8, "end": 4.4, "text": "lima"},  # 0.6s cross-segment gap (>= 0.5)
    ]
    ass_text = _run_generate(tmp_path, segments, gap_limit=0.5, mode="word_by_word")
    lines = _dialogue_lines(ass_text, style="Default")

    assert [(r["start"], r["end"]) for r in lines] == [
        ("0:00:00.50", "0:00:01.00"),
        ("0:00:01.00", format_time_ass(1.7)),
        (format_time_ass(1.7), "0:00:02.00"),
        ("0:00:02.00", format_time_ass(3.2)),
        (format_time_ass(3.8), format_time_ass(4.4)),
    ]
