import pytest
from scripts.smart_clipping import (
    extract_words_from_transcript,
    snap_time_to_word_boundary,
    snap_segment_boundaries,
)

SAMPLE_TRANSCRIPT = {
    "segments": [
        {
            "start": 1.0,
            "end": 3.0,
            "text": "Halo semuanya selamat datang",
            "words": [
                {"word": "Halo", "start": 1.05, "end": 1.40, "score": 0.9},
                {"word": "semuanya", "start": 1.45, "end": 2.10, "score": 0.95},
                {"word": "selamat", "start": 2.15, "end": 2.50, "score": 0.92},
                {"word": "datang", "start": 2.55, "end": 2.95, "score": 0.96},
            ],
        },
        {
            "start": 4.0,
            "end": 6.5,
            "text": "hari ini kita bahas topik seru",
            "words": [
                {"word": "hari", "start": 4.10, "end": 4.35, "score": 0.88},
                {"word": "ini", "start": 4.38, "end": 4.55, "score": 0.91},
                {"word": "kita", "start": 4.60, "end": 4.85, "score": 0.90},
                {"word": "bahas", "start": 4.90, "end": 5.25, "score": 0.94},
                {"word": "topik", "start": 5.30, "end": 5.70, "score": 0.93},
                {"word": "seru", "start": 5.75, "end": 6.20, "score": 0.95},
            ],
        }
    ]
}

def test_extract_words_from_transcript():
    words = extract_words_from_transcript(SAMPLE_TRANSCRIPT)
    assert len(words) == 10
    assert words[0]["word"] == "Halo"
    assert words[0]["start"] == 1.05
    assert words[-1]["word"] == "seru"
    assert words[-1]["end"] == 6.20

def test_snap_time_to_word_boundary_start():
    words = extract_words_from_transcript(SAMPLE_TRANSCRIPT)
    # Target 1.2s falls near "Halo" (1.05-1.40), start should snap to word start (1.05) minus margin (0.05) = 1.00
    snapped = snap_time_to_word_boundary(1.20, words, is_start=True, margin=0.05)
    assert snapped == pytest.approx(1.00, abs=0.01)

def test_snap_time_to_word_boundary_end():
    words = extract_words_from_transcript(SAMPLE_TRANSCRIPT)
    # Target 2.8s falls near "datang" (2.55-2.95), end should snap to word end (2.95) plus margin (0.05) = 3.00
    snapped = snap_time_to_word_boundary(2.80, words, is_start=False, margin=0.05)
    assert snapped == pytest.approx(3.00, abs=0.01)

def test_snap_segment_boundaries():
    words = extract_words_from_transcript(SAMPLE_TRANSCRIPT)
    start, end = snap_segment_boundaries(1.20, 2.80, words, margin=0.05)
    assert start == pytest.approx(1.00, abs=0.01)
    assert end == pytest.approx(3.00, abs=0.01)
    assert end > start


def test_snap_prefers_sentence_over_closer_mid_sentence_word():
    # Sentence ends at "selesai." (end=2.0), while closer mid-sentence word "lanjut" ends at 2.7 (diff=0.1 from 2.8)
    words = [
        {"word": "Ini", "start": 1.0, "end": 1.3},
        {"word": "kalimat", "start": 1.35, "end": 1.65},
        {"word": "selesai.", "start": 1.70, "end": 2.00},
        {"word": "Lalu", "start": 2.10, "end": 2.35},
        {"word": "lanjut", "start": 2.40, "end": 2.70},
        {"word": "terus", "start": 2.75, "end": 3.00},
        {"word": "lagi", "start": 3.05, "end": 3.90},
    ]
    # Target end 2.80 is 0.10s from "lanjut" (2.70) and 0.80s from "selesai." (2.00); "lagi" (3.90) is outside window=1.0
    snapped_end = snap_time_to_word_boundary(2.80, words, is_start=False, window=1.0, margin=0.05)
    assert snapped_end == pytest.approx(2.05, abs=0.01)

    # Target start 2.70 is 0.05s from "terus" (2.75) and 0.60s from "Lalu" (2.10, preceded by "selesai.") -> sentence start wins
    snapped_start = snap_time_to_word_boundary(2.70, words, is_start=True, window=1.0, margin=0.05)
    assert snapped_start == pytest.approx(2.05, abs=0.01)


def test_snap_prefers_clause_or_pause_over_plain_word():
    clause_words = [
        {"word": "Awal", "start": 1.0, "end": 1.3},
        {"word": "kalimat,", "start": 1.35, "end": 1.70},
        {"word": "tengah", "start": 1.75, "end": 2.10},
        {"word": "biasa", "start": 2.15, "end": 2.50},
        {"word": "sambung", "start": 2.55, "end": 2.85},
        {"word": "terus", "start": 2.90, "end": 3.50},
    ]
    # End near 2.45: plain word "biasa" (diff=0.05, tier 2) vs clause word "kalimat," (end=1.70, diff=0.75, tier 1)
    snapped_clause_end = snap_time_to_word_boundary(2.45, clause_words, is_start=False, window=0.9, margin=0.05)
    assert snapped_clause_end == pytest.approx(1.75, abs=0.01)

    pause_words = [
        {"word": "Awal", "start": 0.50, "end": 1.20},
        {"word": "tengah", "start": 1.35, "end": 1.70},
        {"word": "sambung", "start": 1.75, "end": 2.05},
        {"word": "jeda", "start": 2.50, "end": 2.80},  # pause 0.45s before "jeda" (>= 0.35s)
        {"word": "akhir", "start": 2.85, "end": 3.20},
    ]
    # Start near 1.80: plain word "sambung" (start=1.75, diff=0.05) vs pause-preceded "jeda" (start=2.50, gap=0.45 >= 0.35)
    snapped_pause_start = snap_time_to_word_boundary(1.80, pause_words, is_start=True, window=0.9, margin=0.05)
    assert snapped_pause_start == pytest.approx(2.45, abs=0.01)

    # Fallback when no punctuation or pause exists in window -> nearest word
    plain_words = [
        {"word": "satu", "start": 1.0, "end": 1.3},
        {"word": "dua", "start": 1.35, "end": 1.65},
        {"word": "tiga", "start": 1.70, "end": 2.00},
        {"word": "empat", "start": 2.05, "end": 2.40},
    ]
    snapped_fallback = snap_time_to_word_boundary(1.68, plain_words, is_start=False, window=0.4, margin=0.05)
    assert snapped_fallback == pytest.approx(1.70, abs=0.01)

    # Legacy nearest-word mode when prefer_sentence_boundary=False
    snapped_legacy = snap_time_to_word_boundary(
        2.45, clause_words, is_start=False, window=0.9, margin=0.05, prefer_sentence_boundary=False
    )
    assert snapped_legacy == pytest.approx(2.55, abs=0.01)


def test_snap_segment_boundaries_min_duration_with_sentence_snapping():
    words = [
        {"word": "Mulai.", "start": 1.00, "end": 1.30},
        {"word": "Pendek.", "start": 2.10, "end": 2.50},
        {"word": "Lanjut", "start": 3.30, "end": 3.60},
        {"word": "selesai.", "start": 3.65, "end": 4.20},
    ]
    # start=2.10 snaps to "Pendek." start (2.05); end=2.55 snaps initially to "Pendek." end (2.55)
    # duration=0.50 < min_duration=1.80 -> must pick next valid sentence end "selesai." (4.25) within window=3.0
    s, e = snap_segment_boundaries(2.10, 2.55, words, margin=0.05, min_duration=1.8, window=3.0)
    assert s == pytest.approx(2.05, abs=0.01)
    assert e == pytest.approx(4.25, abs=0.01)
    assert e - s >= 1.8
