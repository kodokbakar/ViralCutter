import pytest
from scripts.smart_clipping import (
    build_narrative_prompt,
    parse_narrative_topics,
    snap_narrative_topic_segments,
    chunk_transcript_text,
    query_ai_backend,
)

SAMPLE_LLM_RESPONSE = """
```json
{
  "topics": [
    {
      "title": "Rahasia Sukses Produktif",
      "rationale": "Hook kuat tentang bangun pagi dilanjutkan tips praktis dan kesimpulan mengejutkan.",
      "target_duration": 45.0,
      "segments": {
        "hook": {
          "start_time": 1.2,
          "end_time": 4.5,
          "text": "Kenapa kamu selalu bangun kesiangan?"
        },
        "core": {
          "start_time": 10.0,
          "end_time": 30.0,
          "text": "Trik utama adalah meletakkan alarm di luar kamar..."
        },
        "payoff": {
          "start_time": 50.0,
          "end_time": 60.0,
          "text": "Hasilnya, energimu meningkat 2 kali lipat."
        }
      }
    }
  ]
}
```
"""

SAMPLE_WORDS = [
    {"word": "Kenapa", "start": 1.15, "end": 1.45, "score": 0.95},
    {"word": "kesiangan", "start": 4.10, "end": 4.60, "score": 0.92},
    {"word": "Trik", "start": 9.95, "end": 10.20, "score": 0.91},
    {"word": "kamar", "start": 29.80, "end": 30.15, "score": 0.93},
    {"word": "Hasilnya", "start": 49.90, "end": 50.30, "score": 0.94},
    {"word": "lipat", "start": 59.85, "end": 60.25, "score": 0.96},
]

def test_build_narrative_prompt():
    prompt = build_narrative_prompt("transcript sample", target_min=15, target_max=60, num_topics=2)
    assert "Hook" in prompt
    assert "Pembahasan Inti" in prompt or "core" in prompt.lower()
    assert "Payoff" in prompt
    assert "transcript sample" in prompt

def test_parse_narrative_topics():
    topics = parse_narrative_topics(SAMPLE_LLM_RESPONSE)
    assert len(topics) == 1
    t = topics[0]
    assert t["title"] == "Rahasia Sukses Produktif"
    assert "hook" in t["segments"]
    assert "core" in t["segments"]
    assert "payoff" in t["segments"]
    assert t["segments"]["hook"]["start_time"] == 1.2
    assert t["segments"]["payoff"]["end_time"] == 60.0

def test_snap_narrative_topic_segments():
    topics = parse_narrative_topics(SAMPLE_LLM_RESPONSE)
    snapped_topic = snap_narrative_topic_segments(topics[0], SAMPLE_WORDS, margin=0.05)
    hook = snapped_topic["segments"]["hook"]
    core = snapped_topic["segments"]["core"]
    payoff = snapped_topic["segments"]["payoff"]

    # Hook: start near 1.15 -> snapped 1.10; end near 4.60 -> snapped 4.65
    assert hook["snapped_start"] == pytest.approx(1.10, abs=0.02)
    assert hook["snapped_end"] == pytest.approx(4.65, abs=0.02)

    # Core: start near 9.95 -> snapped 9.90; end near 30.15 -> snapped 30.20
    assert core["snapped_start"] == pytest.approx(9.90, abs=0.02)
    assert core["snapped_end"] == pytest.approx(30.20, abs=0.02)

    # Payoff: start near 49.90 -> snapped 49.85; end near 60.25 -> snapped 60.30
    assert payoff["snapped_start"] == pytest.approx(49.85, abs=0.02)
    assert payoff["snapped_end"] == pytest.approx(60.30, abs=0.02)

def test_chunk_transcript_text_short():
    text = "Short transcript under limit."
    chunks = chunk_transcript_text(text, chunk_size=100)
    assert len(chunks) == 1
    assert chunks[0] == text

def test_chunk_transcript_text_long():
    words = ["word" + str(i) for i in range(200)]
    text = " ".join(words)
    chunks = chunk_transcript_text(text, chunk_size=200, overlap_size=40)
    assert len(chunks) > 1
    # All words must be represented across chunks
    assert "word0" in chunks[0]
    assert "word199" in chunks[-1]

def test_query_ai_backend_safe_on_error():
    from unittest.mock import patch
    with patch("scripts.create_viral_segments.call_custom_api", side_effect=Exception("Read timed out")):
        resp = query_ai_backend("prompt", ai_backend="custom", base_url="http://fake:1234/v1")
        assert resp == ""


def test_query_ai_backend_guard_parameters_forwarding():
    from unittest.mock import patch

    # 1. Gemini
    with patch("scripts.create_viral_segments.call_gemini", return_value="gemini-ok") as mock_gemini:
        resp = query_ai_backend(
            prompt="gemini prompt",
            ai_backend="gemini",
            api_key="gem-key",
            timeout=8.0,
            max_tokens=1024,
            max_retries=1,
            response_mime_type="application/json",
        )
        assert resp == "gemini-ok"
        mock_gemini.assert_called_once()
        k = mock_gemini.call_args[1]
        assert k["timeout"] == 8.0
        assert k["max_tokens"] == 1024
        assert k["max_retries"] == 1
        assert k["response_mime_type"] == "application/json"

    # 2. Custom API
    with patch("scripts.create_viral_segments.call_custom_api", return_value="custom-ok") as mock_custom:
        resp = query_ai_backend(
            prompt="custom prompt",
            ai_backend="custom",
            base_url="http://localhost:11434/v1",
            timeout=8.0,
            max_tokens=1024,
            response_mime_type="application/json",
        )
        assert resp == "custom-ok"
        mock_custom.assert_called_once()
        k = mock_custom.call_args[1]
        assert k["timeout"] == 8.0
        assert k["max_tokens"] == 1024
        assert k["response_mime_type"] == "application/json"

    # 3. G4F
    with patch("scripts.create_viral_segments.call_g4f", return_value="g4f-ok") as mock_g4f:
        resp = query_ai_backend(
            prompt="g4f prompt",
            ai_backend="g4f",
            timeout=8.0,
            max_retries=1,
        )
        assert resp == "g4f-ok"
        mock_g4f.assert_called_once()
        k = mock_g4f.call_args[1]
        assert k["timeout"] == 8.0
        assert k["max_retries"] == 1


def test_query_ai_backend_default_preservation():
    from unittest.mock import patch

    with patch("scripts.create_viral_segments.call_custom_api", return_value="ok") as mock_custom:
        query_ai_backend("prompt", ai_backend="custom", base_url="http://localhost:11434/v1")
        mock_custom.assert_called_once()
        k = mock_custom.call_args[1]
        assert "timeout" not in k
        assert "response_mime_type" not in k
        assert k.get("max_tokens") == 131072

    with patch("scripts.create_viral_segments.call_gemini", return_value="ok") as mock_gemini:
        query_ai_backend("prompt", ai_backend="gemini", api_key="test-key")
        mock_gemini.assert_called_once()
        k = mock_gemini.call_args[1]
        assert "timeout" not in k
        assert "max_tokens" not in k
        assert "max_retries" not in k
        assert "response_mime_type" not in k


def test_query_ai_backend_mock_network_timeout_and_exceptions():
    import requests
    from unittest.mock import patch
    for exc in [
        requests.exceptions.ConnectTimeout("Timeout connecting to backend"),
        requests.exceptions.ReadTimeout("Read timed out"),
        ConnectionRefusedError("Connection refused"),
    ]:
        with patch("scripts.create_viral_segments.call_custom_api", side_effect=exc):
            resp = query_ai_backend("prompt", ai_backend="custom", base_url="http://localhost:11434/v1")
            assert resp == ""


def test_parse_narrative_topics_flexible_core_list_and_cap():
    import json
    from scripts.smart_clipping import MAX_CORE_SLICES

    assert MAX_CORE_SLICES == 5

    payload = json.dumps({
        "topics": [{
            "title": "Flexible Core Topic",
            "score": 91,
            "segments": {
                "hook": {"start_time": 1.0, "end_time": 5.0, "text": "Hook!"},
                "core": [
                    {"start_time": 40.0, "end_time": 46.0, "text": "Core 5"},
                    {"start_time": 10.0, "end_time": 15.0, "text": "Core 1"},
                    {"start_time": 25.0, "end_time": 26.0, "text": "Core tiny"},
                    {"start_time": 16.0, "end_time": 24.0, "text": "Core 2"},
                    {"start_time": 27.0, "end_time": 34.0, "text": "Core 3"},
                    {"start_time": 35.0, "end_time": 39.0, "text": "Core 4"},
                ],
                "payoff": {"start_time": 50.0, "end_time": 58.0, "text": "Payoff."},
            }
        }]
    })

    topics = parse_narrative_topics(payload)
    assert len(topics) == 1
    core = topics[0]["segments"]["core"]
    assert isinstance(core, list)
    assert len(core) == 5
    # Must be sorted chronologically and drop shortest ("Core tiny", dur=1.0)
    starts = [c["start_time"] for c in core]
    assert starts == sorted(starts)
    assert all(c["text"] != "Core tiny" for c in core)

    # Legacy single-dict core still parses as dict for backwards compatibility
    legacy_topics = parse_narrative_topics(SAMPLE_LLM_RESPONSE)
    assert isinstance(legacy_topics[0]["segments"]["core"], dict)


def test_parse_narrative_topics_normalizes_rubric_and_verdict(tmp_path):
    import json
    from unittest.mock import patch
    from scripts.smart_clipping import run_smart_clipping_pipeline

    prompt = build_narrative_prompt("sample", target_min=15, target_max=60, num_topics=1)
    assert '"rubric"' in prompt
    assert '"hook_strength"' in prompt
    assert '"verdict"' in prompt

    llm_resp = json.dumps({
        "topics": [{
            "title": "Rubric Clamping",
            "rationale": "Fallback rationale",
            "score": 88,
            "rubric": {
                "hook_strength": 15.0,
                "retention_flow": -3.0,
                "emotional_resonance": 8.2,
                "shareability": 9.1,
                "verdict": "LLM custom verdict"
            },
            "segments": {
                "hook": {"start_time": 1.0, "end_time": 6.0, "text": "Hook text."},
                "core": [{"start_time": 10.0, "end_time": 20.0, "text": "Core text."}],
                "payoff": {"start_time": 25.0, "end_time": 30.0, "text": "Payoff text."},
            }
        }]
    })
    topics = parse_narrative_topics(llm_resp)
    rubric = topics[0]["rubric"]
    assert rubric["hook_strength"] == 10.0
    assert rubric["retention_flow"] == 1.0
    assert rubric["emotional_resonance"] == 8.2
    assert rubric["shareability"] == 9.1
    assert rubric["verdict"] == "LLM custom verdict"

    with patch("scripts.create_viral_segments.load_transcript", return_value=[]), \
         patch("scripts.create_viral_segments.preprocess_transcript_for_ai", return_value="sample"), \
         patch("scripts.smart_clipping.query_ai_backend", return_value=llm_resp), \
         patch("scripts.smart_clipping.compute_audio_energy_score", return_value=80.0):
        res = run_smart_clipping_pipeline(project_folder=str(tmp_path), min_duration=10.0, max_duration=60.0)
    assert res["segments"][0]["rubric"]["verdict"] == "LLM custom verdict"


def test_build_narrative_prompt_honors_themes_and_prompt_file(tmp_path):
    # 1. Themes injected cleanly
    themed_prompt = build_narrative_prompt("transcript here", themes="finance, investing")
    assert "finance, investing" in themed_prompt
    assert "THEME FOCUS" in themed_prompt

    # 2. Plain-text editorial prompt_file (WebUI prompt_template style)
    plain_file = tmp_path / "plain_prompt.txt"
    plain_file.write_text("Focus on controversial founder lessons.", encoding="utf-8")
    plain_prompt = build_narrative_prompt("transcript here", prompt_file=str(plain_file))
    assert "CUSTOM EDITORIAL INSTRUCTIONS" in plain_prompt
    assert "Focus on controversial founder lessons." in plain_prompt
    assert '"topics"' in plain_prompt

    # 3. Modified prompt.txt-style {json_template} override preserves "topics" schema
    tmpl_file = tmp_path / "custom_tmpl.txt"
    tmpl_file.write_text(
        "Custom header {virality_instruction}\nTRANSCRIPT:\n{transcript_chunk}\nJSON:\n{json_template}",
        encoding="utf-8",
    )
    tmpl_prompt = build_narrative_prompt(
        "my custom transcript",
        num_topics=2,
        themes="ai",
        prompt_file=str(tmpl_file),
    )
    assert "Custom header" in tmpl_prompt
    assert "ai" in tmpl_prompt
    assert "my custom transcript" in tmpl_prompt
    assert '"topics"' in tmpl_prompt
    assert '"segments"' in tmpl_prompt

    # 4. Default repo prompt.txt fallback safety: keeps built-in narrative prompt
    import os
    repo_prompt = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "prompt.txt")
    if os.path.exists(repo_prompt):
        safe_prompt = build_narrative_prompt("transcript here", prompt_file=repo_prompt)
        assert '"topics"' in safe_prompt
        assert '"segments"' in safe_prompt


def test_build_narrative_prompt_contains_standalone_coherence_guards():
    from scripts.smart_clipping import check_splice_coherence

    prompt = build_narrative_prompt("transcript here")
    assert "JUMP-BOUNDARY PRONOUN RESOLUTION" in prompt
    assert "NO FILLER OR FRAGMENT STARTS" in prompt
    assert "hal tersebut" in prompt

    warnings = check_splice_coherence({
        "hook": {"start_time": 1.0, "end_time": 5.0, "text": "Um, kenapa startup gagal?"},
        "core": [{"start_time": 12.0, "end_time": 25.0, "text": "Itu terjadi karena cashflow."}],
        "payoff": {"start_time": 25.0, "end_time": 30.0, "text": "Jadi kita harus hati-hati."},
    })
    assert any("filler" in w.lower() for w in warnings)
    assert any("itu" in w.lower() for w in warnings)

    clean_warnings = check_splice_coherence({
        "hook": {"start_time": 1.0, "end_time": 5.0, "text": "Kenapa startup sering gagal?"},
        "core": [{"start_time": 12.0, "end_time": 25.0, "text": "Kebanyakan founder mengabaikan cashflow."}],
        "payoff": {"start_time": 25.0, "end_time": 30.0, "text": "Solusinya adalah catat arus kas harian."},
    })
    assert clean_warnings == []


def test_build_narrative_prompt_missing_prompt_file_and_transcript_text_template(tmp_path):
    # Missing prompt_file path falls back safely to built-in narrative prompt
    missing_prompt = build_narrative_prompt(
        "transcript here",
        prompt_file=str(tmp_path / "missing_prompt.txt"),
        themes="productivity",
    )
    assert '"topics"' in missing_prompt
    assert "THEME FOCUS" in missing_prompt
    assert "productivity" in missing_prompt

    # Custom {transcript_text} template without {themes}/{virality_instruction} appends THEME FOCUS
    custom_tmpl = tmp_path / "narrative_tmpl.txt"
    custom_tmpl.write_text("Analyze:\n{transcript_text}\nLimit {target_min}-{target_max}s for {num_topics} topics.", encoding="utf-8")
    rendered = build_narrative_prompt(
        "hello world",
        target_min=20,
        target_max=60,
        num_topics=2,
        themes="ai,startup",
        prompt_file=str(custom_tmpl),
    )
    assert "hello world" in rendered
    assert "Limit 20-60s for 2 topics." in rendered
    assert "THEME FOCUS: ai,startup" in rendered


def test_check_splice_coherence_words_fallback_and_contiguous_vs_cold_open():
    from scripts.smart_clipping import check_splice_coherence

    # Contiguous beats (no jump cut) must not trigger jump-boundary pronoun warning
    contiguous = check_splice_coherence({
        "hook": {"start_time": 1.0, "end_time": 5.0, "text": "Startup ini rugi besar."},
        "core": [{"start_time": 5.0, "end_time": 15.0, "text": "It happened in Q4."}],
    })
    assert contiguous == []

    # Empty beat text falls back to words slice; catches cold-open backward jump + "hal tersebut"
    words = [
        {"word": "Kenapa", "start": 45.0, "end": 45.5},
        {"word": "gagal?", "start": 45.6, "end": 49.0},
        {"word": "Hal", "start": 10.0, "end": 10.3},
        {"word": "tersebut", "start": 10.4, "end": 10.9},
        {"word": "fatal.", "start": 11.0, "end": 15.0},
    ]
    cold_open_warnings = check_splice_coherence(
        {
            "hook": {"start_time": 45.0, "end_time": 49.5, "text": ""},
            "core": [{"start_time": 10.0, "end_time": 15.0, "text": ""}],
        },
        words=words,
    )
    assert any("hal tersebut" in w.lower() for w in cold_open_warnings)


def test_parse_narrative_topics_rubric_aliases_and_omitted_rubric():
    import json

    payload = json.dumps({
        "topics": [
            {
                "title": "Alias Rubric",
                "score": 85,
                "rubric": {
                    "hook": 9.5,
                    "retention": "bad",
                    "emotion": 0.2,
                    "share": 11.0,
                    "audio_dynamics": 8.4,
                },
                "segments": {"hook": {"start_time": 0.0, "end_time": 5.0, "text": "Hook."}},
            },
            {
                "title": "Omitted Rubric",
                "score": 80,
                "segments": {"hook": {"start_time": 10.0, "end_time": 16.0, "text": "Hook 2."}},
            },
        ]
    })
    topics = parse_narrative_topics(payload)
    assert len(topics) == 2
    r0 = topics[0]["rubric"]
    assert r0["hook_strength"] == 9.5
    assert r0["retention_flow"] == 8.0
    assert r0["emotional_resonance"] == 1.0
    assert r0["shareability"] == 10.0
    assert r0["audio_dynamics"] == 8.4
    assert "verdict" not in r0
    assert topics[1]["rubric"] is None

