import gc
import logging
import math
import os
import re
from typing import Any, Dict, List, Optional, Sequence, Tuple, Union

logger = logging.getLogger(__name__)

# (regex_pattern, base_weight 0..100)
DEFAULT_OCR_PATTERNS: Tuple[Tuple[str, float], ...] = (
    # High-impact round/match climaxes (90-100)
    (r"\bACE\b", 95.0),
    (r"\bPENTAKILL\b", 100.0),
    (r"\bSAVAGE\b", 98.0),
    (r"\bRAMPAGE\b", 95.0),
    (r"\bMANIAC\b", 95.0),
    (r"\bTEAM\s*WIPE\b", 95.0),
    (r"\bCLUTCH\b", 95.0),
    (r"\bVICTORY\b", 92.0),
    (r"\bWIN\b", 90.0),
    (r"\bBOOYAH\b", 95.0),
    (r"\bCHICKEN\s*DINNER\b", 95.0),
    # Impact multi-kills and key events (70-85)
    (r"\bQUADRA\s*KILL\b", 85.0),
    (r"\bTRIPLE\s*KILL\b", 82.0),
    (r"\bDOUBLE\s*KILL\b", 75.0),
    (r"\bMEGA\s*KILL\b", 85.0),
    (r"\bULTRA\s*KILL\b", 85.0),
    (r"\bHEADSHOT\b", 80.0),
    (r"\bKNOCKED\b", 75.0),
    (r"\bELIMINATED\b", 75.0),
    (r"\bFIRST\s*BLOOD\b", 80.0),
    (r"\bPLANTED\b", 72.0),
    (r"\bDEFUSED\b", 78.0),
    (r"\bKILLING\s*SPREE\b", 82.0),
    # Generic killfeed terms (55-65)
    (r"\bKILL\b", 60.0),
    (r"\bKILLED\b", 60.0),
    (r"\bDEAD\b", 55.0),
    (r"\bWIPE\b", 65.0),
    (r"\bMVP\b", 65.0),
    (r"\bFLAWLESS\b", 65.0),
    (r"\bTHRIFTY\b", 62.0),
)

_OCR_ENGINE: Any = None


def _safe_float(val: Any, default: Optional[float] = 0.0) -> Optional[float]:
    """Safely converts input to float, guarding against None, bool, NaN, and Inf."""
    if val is None or isinstance(val, bool):
        return default
    try:
        res = float(val)
        if math.isnan(res) or math.isinf(res):
            return default
        return res
    except (ValueError, TypeError):
        return default


def _has_cuda() -> bool:
    """Safely checks whether CUDA is available via PyTorch without top-level import."""
    try:
        import torch

        return bool(torch.cuda.is_available())
    except Exception:
        return False


def is_paddleocr_available() -> bool:
    """Probes whether the optional paddleocr package can be imported."""
    try:
        import paddleocr  # noqa: F401

        return True
    except Exception:
        return False


def _get_ocr_engine() -> Any:
    """Lazily initializes and returns the singleton PaddleOCR engine."""
    global _OCR_ENGINE
    if _OCR_ENGINE is not None:
        return _OCR_ENGINE

    try:
        from paddleocr import PaddleOCR
    except Exception as exc:
        logger.warning("PaddleOCR is unavailable (%s); skipping killfeed OCR.", exc)
        return None

    use_gpu = _has_cuda()
    try:
        _OCR_ENGINE = PaddleOCR(use_gpu=use_gpu, lang="en", show_log=False)
        return _OCR_ENGINE
    except TypeError:
        # PaddleOCR v3 removed use_gpu/show_log kwargs in favor of device / minimal args.
        try:
            _OCR_ENGINE = PaddleOCR(lang="en", device="gpu" if use_gpu else "cpu")
            return _OCR_ENGINE
        except TypeError:
            try:
                _OCR_ENGINE = PaddleOCR(lang="en")
                return _OCR_ENGINE
            except Exception as exc:
                logger.warning("Failed to initialize PaddleOCR engine: %s", exc)
                return None
        except Exception as exc:
            logger.warning("Failed to initialize PaddleOCR engine: %s", exc)
            return None
    except Exception as exc:
        logger.warning("Failed to initialize PaddleOCR engine: %s", exc)
        return None


def release_ocr_engine() -> None:
    """Releases the cached PaddleOCR engine and frees unused GPU memory."""
    global _OCR_ENGINE
    _OCR_ENGINE = None
    gc.collect()
    try:
        import torch

        if torch.cuda.is_available():
            torch.cuda.empty_cache()
    except Exception:
        pass


def _normalize_patterns(
    patterns: Optional[Sequence[Union[str, Tuple[str, float]]]],
) -> List[Tuple[str, float]]:
    if patterns is None:
        return list(DEFAULT_OCR_PATTERNS)
    normalized: List[Tuple[str, float]] = []
    for item in patterns:
        if isinstance(item, str):
            pat = item.strip()
            if pat:
                normalized.append((pat, 75.0))
        elif isinstance(item, (tuple, list)) and len(item) >= 2:
            pat = str(item[0]).strip()
            weight = _safe_float(item[1], 0.0) or 0.0
            if pat and weight > 0.0:
                normalized.append((pat, max(0.0, min(100.0, weight))))
    return normalized


def score_ocr_text(
    text: str,
    confidence: float = 1.0,
    patterns: Optional[Sequence[Union[str, Tuple[str, float]]]] = None,
    min_confidence: float = 0.5,
) -> Tuple[float, List[str]]:
    """
    Scores an OCR text line against gaming highlight patterns.

    Returns (score_0_to_100, sorted_unique_labels). Returns (0.0, []) when
    confidence < min_confidence or no pattern matches.
    """
    if not text or not isinstance(text, str):
        return 0.0, []

    conf = _safe_float(confidence, 0.0)
    min_conf = _safe_float(min_confidence, 0.5)
    if conf is None or min_conf is None or conf < min_conf:
        return 0.0, []

    conf_clamped = max(0.0, min(1.0, conf))
    active_patterns = _normalize_patterns(patterns)

    matched_labels: List[str] = []
    max_weight = 0.0
    hit_count = 0

    for pat, weight in active_patterns:
        try:
            match = re.search(pat, text, flags=re.IGNORECASE)
        except re.error:
            continue
        if match:
            hit_count += 1
            if weight > max_weight:
                max_weight = weight
            label = re.sub(r"\s+", " ", match.group(0).strip()).upper()
            if label:
                matched_labels.append(label)

    if hit_count == 0:
        return 0.0, []

    score = min(100.0, max_weight * conf_clamped + 10.0 * (hit_count - 1))
    return round(score, 1), sorted(set(matched_labels))


def _extract_ocr_lines(raw_result: Any) -> List[Tuple[str, float]]:
    """
    Normalizes both PaddleOCR v2 nested lists [[[bbox, (text, conf)], ...]]
    and PaddleOCR v3 dict/result objects {"rec_texts": [...], "rec_scores": [...]}
    into a flat list of (text, confidence) tuples.
    """
    lines: List[Tuple[str, float]] = []
    if not raw_result:
        return lines

    def _consume_v3_mapping(obj: Any) -> bool:
        rec_texts = None
        rec_scores = None
        if isinstance(obj, dict):
            if "rec_texts" not in obj:
                return False
            rec_texts = obj.get("rec_texts")
            rec_scores = obj.get("rec_scores")
        elif hasattr(obj, "rec_texts"):
            rec_texts = getattr(obj, "rec_texts", None)
            rec_scores = getattr(obj, "rec_scores", None)
        else:
            return False

        if not isinstance(rec_texts, (list, tuple)):
            return True
        scores_seq = rec_scores if isinstance(rec_scores, (list, tuple)) else []
        for idx, txt in enumerate(rec_texts):
            if not isinstance(txt, str):
                continue
            cleaned = txt.strip()
            if not cleaned:
                continue
            raw_sc = scores_seq[idx] if idx < len(scores_seq) else 1.0
            sc = _safe_float(raw_sc, 0.0) or 0.0
            lines.append((cleaned, max(0.0, min(1.0, sc))))
        return True

    def _walk(node: Any) -> None:
        if node is None:
            return
        if _consume_v3_mapping(node):
            return
        if isinstance(node, (list, tuple)):
            # PaddleOCR v2 line item shape: [bbox, (text, conf)]
            if (
                len(node) == 2
                and isinstance(node[1], (tuple, list))
                and len(node[1]) == 2
                and isinstance(node[1][0], str)
                and not isinstance(node[1][1], (dict, list, tuple, bool))
            ):
                cleaned = node[1][0].strip()
                sc = _safe_float(node[1][1], None)
                if cleaned and sc is not None:
                    lines.append((cleaned, max(0.0, min(1.0, sc))))
                return
            for item in node:
                _walk(item)

    _walk(raw_result)
    return lines


def cluster_ocr_events(
    raw_events: List[Dict[str, Any]],
    window_sec: float = 4.0,
) -> List[Dict[str, Any]]:
    """
    Groups raw OCR hits within window_sec into deduplicated highlight events
    compatible with scripts.gaming_scorer.fuse_gaming_scores().
    """
    if not raw_events:
        return []

    win = max(0.0, _safe_float(window_sec, 4.0) or 0.0)
    valid: List[Dict[str, Any]] = []
    for ev in raw_events:
        if not isinstance(ev, dict):
            continue
        ts = _safe_float(ev.get("timestamp"), None)
        if ts is None or ts < 0.0:
            continue
        sc = _safe_float(ev.get("score"), 0.0) or 0.0
        if sc <= 0.0:
            continue
        labels = ev.get("matched_patterns", [])
        if isinstance(labels, (list, tuple, set)):
            clean_labels = [str(lbl) for lbl in labels if lbl]
        else:
            clean_labels = []
        valid.append({
            "timestamp": ts,
            "score": sc,
            "matched_patterns": clean_labels,
            "raw_text": str(ev.get("raw_text") or ""),
        })

    if not valid:
        return []

    valid.sort(key=lambda e: (e["timestamp"], -e["score"]))

    clusters: List[List[Dict[str, Any]]] = []
    for ev in valid:
        if not clusters or (ev["timestamp"] - clusters[-1][0]["timestamp"]) > win:
            clusters.append([ev])
        else:
            clusters[-1].append(ev)

    output: List[Dict[str, Any]] = []
    for cluster in clusters:
        peak = max(cluster, key=lambda e: (e["score"], -e["timestamp"]))
        n = len(cluster)
        unique_labels = sorted({lbl for e in cluster for lbl in e["matched_patterns"]})
        boosted_score = min(100.0, peak["score"] + 8.0 * (n - 1))
        output.append({
            "timestamp": round(peak["timestamp"], 2),
            "score": round(boosted_score, 1),
            "matched_patterns": unique_labels,
            "raw_text": peak["raw_text"][:120],
            "hit_count": n,
        })

    return output


def _run_ocr_on_frame(engine: Any, roi: Any) -> Any:
    """Invokes PaddleOCR v2 (ocr) or v3 (predict) API safely on a single frame ROI."""
    if hasattr(engine, "ocr"):
        try:
            return engine.ocr(roi, cls=False)
        except TypeError:
            return engine.ocr(roi)
    if hasattr(engine, "predict"):
        return engine.predict(roi)
    raise AttributeError("OCR engine exposes neither 'ocr' nor 'predict' method.")


def detect_killfeed_events(
    video_path: str,
    killfeed_box_str: Optional[str],
    sample_stride_sec: float = 1.0,
    min_confidence: float = 0.5,
    patterns: Optional[Sequence[Union[str, Tuple[str, float]]]] = None,
    cluster_window_sec: float = 4.0,
    max_timestamp: Optional[float] = None,
    keep_engine: bool = False,
) -> List[Dict[str, Any]]:
    """
    Scans a video's killfeed/HUD bounding box using optional PaddleOCR and returns
    clustered highlight event dicts ready for fuse_gaming_scores().
    """
    if not video_path or not isinstance(video_path, str):
        return []
    box_str = str(killfeed_box_str or "").strip()
    if not box_str or box_str.lower() in ("none", "off", "no", "false"):
        return []

    if not is_paddleocr_available():
        logger.warning("PaddleOCR is not installed; skipping killfeed OCR detection.")
        return []

    try:
        import cv2
    except ImportError as exc:
        logger.warning("OpenCV (cv2) is unavailable (%s); skipping killfeed OCR detection.", exc)
        return []

    engine = _get_ocr_engine()
    if engine is None:
        return []

    scratch_path: Optional[str] = None
    cap = None
    raw_events: List[Dict[str, Any]] = []

    from scripts.gaming_facecam_detector import (
        _unlink_quietly,
        extract_facecam_scratch_video,
        is_remote_or_fuse_path,
    )

    try:
        target_path = video_path
        already_cropped = False

        if is_remote_or_fuse_path(video_path):
            scratch_path = extract_facecam_scratch_video(
                video_path,
                box_str,
                max_timestamp=max_timestamp,
            )
            if not scratch_path:
                msg = (
                    f"[OCR] Warning: Scratch extraction failed for remote/FUSE path {video_path}; "
                    f"skipping killfeed OCR to avoid slow direct FUSE reads."
                )
                print(msg, flush=True)
                logger.warning(msg)
                return []
            target_path = scratch_path
            already_cropped = True

        cap = cv2.VideoCapture(target_path)
        if not cap.isOpened():
            logger.warning("Failed to open video for killfeed OCR: %s", target_path)
            return []

        fps = _safe_float(cap.get(cv2.CAP_PROP_FPS), 0.0) or 0.0
        if fps <= 0.0:
            fps = 30.0

        eff_stride_sec = max(0.25, _safe_float(sample_stride_sec, 1.0) or 1.0)
        stride_frames = max(1, int(round(fps * eff_stride_sec)))

        bx = by = 0.0
        bw = bh = 1.0
        if not already_cropped:
            from scripts.gaming_split import parse_normalized_box

            bx, by, bw, bh = parse_normalized_box(box_str)

        max_ts = _safe_float(max_timestamp, None) if max_timestamp is not None else None
        frame_idx = 0

        while True:
            ts = frame_idx / fps
            if max_ts is not None and ts > max_ts:
                break

            if frame_idx % stride_frames != 0:
                if not cap.grab():
                    break
                frame_idx += 1
                continue

            ret, frame = cap.read()
            if not ret or frame is None:
                break

            if not already_cropped:
                h, w = frame.shape[:2]
                if h <= 0 or w <= 0:
                    frame_idx += 1
                    continue
                x1 = max(0, min(w - 1, int(round(bx * w))))
                y1 = max(0, min(h - 1, int(round(by * h))))
                x2 = max(x1 + 1, min(w, int(round((bx + bw) * w))))
                y2 = max(y1 + 1, min(h, int(round((by + bh) * h))))
                roi = frame[y1:y2, x1:x2]
            else:
                roi = frame

            if roi is None or getattr(roi, "size", 1) == 0:
                frame_idx += 1
                continue

            ocr_raw = _run_ocr_on_frame(engine, roi)
            for text, conf in _extract_ocr_lines(ocr_raw):
                sc, labels = score_ocr_text(
                    text,
                    confidence=conf,
                    patterns=patterns,
                    min_confidence=min_confidence,
                )
                if sc > 0.0:
                    raw_events.append({
                        "timestamp": round(ts, 2),
                        "score": sc,
                        "matched_patterns": labels,
                        "raw_text": text,
                    })

            frame_idx += 1

        return cluster_ocr_events(raw_events, window_sec=cluster_window_sec)
    except Exception as exc:
        logger.warning("Killfeed OCR failed for %s: %s", video_path, exc)
        return []
    finally:
        if cap is not None:
            try:
                cap.release()
            except Exception:
                pass
        if scratch_path:
            _unlink_quietly(scratch_path)
        if not keep_engine:
            release_ocr_engine()
