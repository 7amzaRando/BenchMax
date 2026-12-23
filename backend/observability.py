"""Helpers for the expanded per-run / per-sample observability fields.

Everything here is best-effort: a missing optional signal yields ``None`` or an
empty dict, never an exception that could fail a benchmark sample.
"""

from __future__ import annotations

import hashlib
import json
import logging
import math
import platform
import re
import sys
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, Iterable, Optional

import psutil

from backend import version as app_version
from backend.lm_studio.kv_cache import detect_kv_cache_quant

logger = logging.getLogger(__name__)

# Single source lives in benchmarks/scoring.py; this alias keeps the existing
# importers (base, rescore, exports) working.
from backend.benchmarks.scoring import SCORING_REV  # noqa: E402

SCORER_REV = SCORING_REV


def utcnow() -> datetime:
    return datetime.now(timezone.utc)


def json_safe(value: Any) -> Any:
    """Recursively replace non-finite floats (nan/inf) with None.

    Python's ``json.dumps`` emits bare ``NaN``/``Infinity`` by default, which
    is not valid JSON: it breaks strict consumers and escapes the API layer's
    render-boundary sanitizer (exports read the DB directly).
    """
    if isinstance(value, float):
        return value if math.isfinite(value) else None
    if isinstance(value, dict):
        return {k: json_safe(v) for k, v in value.items()}
    if isinstance(value, (list, tuple)):
        return [json_safe(v) for v in value]
    return value


def environment_meta() -> Dict[str, Any]:
    return {
        "app_version": getattr(app_version, "__version__", "unknown"),
        "python_version": sys.version.split()[0],
        "os": platform.platform(),
        "scorer_rev": SCORER_REV,
    }


def dataset_meta(path: Optional[Path], sample_count: int = 0) -> Dict[str, Any]:
    if not path or not Path(path).exists():
        return {"dataset_file": "", "dataset_sha256": None, "dataset_samples": int(sample_count)}
    try:
        h = hashlib.sha256()
        with open(path, "rb") as fh:
            for chunk in iter(lambda: fh.read(1 << 20), b""):
                h.update(chunk)
        return {"dataset_file": Path(path).name,
                "dataset_sha256": h.hexdigest(),
                "dataset_samples": int(sample_count)}
    except OSError as exc:
        logger.debug("dataset hash failed: %s", exc)
        return {"dataset_file": Path(path).name, "dataset_sha256": None,
                "dataset_samples": int(sample_count)}


def model_meta(client: Any, model_name: str,
               metadata: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
    """Best-effort identity of the actually loaded model."""
    out: Dict[str, Any] = {"model_instance_id": None,
                          "model_quantization": None,
                          "kv_cache_k_quant": None,
                          "kv_cache_v_quant": None,
                          "context_length_actual": None,
                          "context_length_loaded": None}
    # ``get_models_metadata`` is async — callers must pass the already-awaited
    # dict. Never call it here: a coroutine would silently become {}.
    if metadata is None:
        return out
    try:
        meta = metadata or {}
        entry = meta.get(model_name) or {}
        instances = entry.get("loaded_instances") or []
        instance_id = (getattr(client, "_loaded_instance_id", None)
                       or (instances[0].get("id") if instances and isinstance(instances[0], dict)
                           else None))
        out["model_instance_id"] = instance_id
        out["model_quantization"] = entry.get("quantization")
        out["context_length_actual"] = (entry.get("max_context_length")
                                        or entry.get("context_length"))
        # The context actually in use can be smaller than the model maximum
        # (e.g. 65536 loaded vs 262144 max); keep both for historical cards.
        loaded_instances = [i for i in instances if isinstance(i, dict)]
        config = (loaded_instances[0].get("config") or {}) if loaded_instances else {}
        out["context_length_loaded"] = (entry.get("loaded_context_length")
                                        or config.get("context_length"))
        # LM Studio's API omits the KV-cache types; read its saved load
        # defaults on disk instead (best effort, None when unknown).
        kv = detect_kv_cache_quant(model_name, publisher=entry.get("publisher"))
        out["kv_cache_k_quant"] = kv["k_cache_quant"]
        out["kv_cache_v_quant"] = kv["v_cache_quant"]
    except Exception as exc:  # never break a run for telemetry
        logger.debug("model metadata probe failed: %s", exc)
    return out


def net_snapshot() -> Dict[str, int]:
    try:
        c = psutil.net_io_counters()
        return {"bytes_sent": int(c.bytes_sent), "bytes_recv": int(c.bytes_recv)}
    except Exception:
        return {"bytes_sent": 0, "bytes_recv": 0}


def net_delta(before: Optional[Dict[str, int]], after: Optional[Dict[str, int]]) -> Dict[str, int]:
    if not before or not after:
        return {}
    return {k: max(0, int(after.get(k, 0)) - int(before.get(k, 0)))
            for k in ("bytes_sent", "bytes_recv")}


# ``classify_error`` used to be a second, drifting taxonomy. It is now a thin
# adapter: legacy-only markers are checked first, then the canonical classifier
# from ops.failures decides, then the explicit mapping table there translates
# its bucket into the stable ``results.error_category`` value. Keeping the
# mapping in one place is what makes retry filtering and the failure breakdown
# agree with stored error_category values.
from backend.ops.failures import (ERROR_CATEGORIES, classify_failure,  # noqa: E402
                                  error_category_for_failure)

_TRANSPORT_MARKERS = ("connecterror", "no data", "stream", "disconnect", "upstream", "transport")
_LEGACY_EXTRACTION_MARKERS = ("no json", "fenced", "decode")
_LEGACY_EXECUTION_MARKERS = ("assertion", "compilation", "test suite")
_LEGACY_WRONG_ANSWER_MARKERS = ("expected ", "grid mismatch", "mismatch", "score")

# Invariant: the public values produced by this adapter must all be declared.
assert {"transport", "other"} <= ERROR_CATEGORIES


def classify_error(message: Optional[str], exc: Optional[BaseException] = None) -> Optional[str]:
    """Map a free-text error to a stable ``results.error_category`` value.

    Canonical decisions come from :func:`ops.failures.classify_failure`; the
    legacy-only markers below preserve the historical ``transport`` bucket
    (which has no canonical failure-type equivalent) and a few strings the
    canonical marker lists intentionally do not match.
    """
    text = f"{message or ''} {type(exc).__name__ if exc else ''}".lower()
    if not text.strip():
        return None
    if any(k in text for k in _TRANSPORT_MARKERS):
        return "transport"
    if any(k in text for k in _LEGACY_EXTRACTION_MARKERS):
        return "extraction"
    if any(k in text for k in _LEGACY_EXECUTION_MARKERS):
        return "execution"
    if any(k in text for k in _LEGACY_WRONG_ANSWER_MARKERS):
        return "wrong_answer"
    bucket = classify_failure(None, text)
    cat = error_category_for_failure(bucket)
    assert cat in ERROR_CATEGORIES
    return cat


_INLINE_IMAGE_RE = re.compile(
    r"data:image/[A-Za-z0-9.+-]+;base64,[A-Za-z0-9+/=\s]+")


def sanitize_messages(messages, max_chars: int = 200_000):
    """Strip base64 image payloads before persisting request messages.

    Vision calls carry base64 PNGs in ``messages``; storing them verbatim in
    ``sample_meta_json`` added ~0.6 GB per MMMU-Pro run and bloated every API
    read and export. The marker keeps the size and shape without the bytes.
    """
    out = []
    total = 0
    truncated = False
    for message in messages or []:
        if not isinstance(message, dict):
            continue
        item = dict(message)
        content = item.get("content")
        if isinstance(content, list):
            parts = []
            for part in content:
                p = dict(part) if isinstance(part, dict) else part
                if isinstance(p, dict) and isinstance(p.get("image_url"), dict):
                    url = p["image_url"].get("url", "")
                    if isinstance(url, str) and url.startswith("data:image/"):
                        p["image_url"] = {"url": f"<base64 image omitted: {len(url)} chars>"}
                parts.append(p)
            item["content"] = parts
        elif isinstance(content, str):
            item["content"] = _INLINE_IMAGE_RE.sub(
                lambda m: f"<base64 image omitted: {len(m.group(0))} chars>", content)
        text = json.dumps(item, default=str)
        if total + len(text) > max_chars:
            truncated = True
            break
        total += len(text)
        out.append(item)
    return out, truncated


_FENCE_RE = re.compile(r"```([A-Za-z0-9_+-]*)")


def answer_shape(answer: str, raw_response: str = "") -> Dict[str, Any]:
    """Structural facts about the response, independent of the benchmark."""
    text = answer or ""
    fences = _FENCE_RE.findall(raw_response or "")
    parsed_json = False
    candidate = text.strip()
    if candidate.startswith("{") and candidate.endswith("}"):
        try:
            json.loads(candidate)
            parsed_json = True
        except (TypeError, ValueError):
            pass
    return {
        "answer_chars": len(text),
        "answer_lines": len(text.splitlines()),
        "fenced": bool(fences),
        "fence_languages": sorted(set(f for f in fences if f)),
        "json_parse_ok": parsed_json,
        "no_answer": not bool(text.strip()),
    }


def itl_stats(samples: Iterable[float]) -> Dict[str, Optional[float]]:
    """Inter-token latency percentiles. Empty input yields explicit nulls."""
    vals = sorted(float(x) for x in samples if x is not None and x >= 0)
    if not vals:
        return {"itl_p50_ms": None, "itl_p95_ms": None, "itl_max_ms": None}
    def _pct(p: float) -> float:
        idx = min(len(vals) - 1, int(round(p * (len(vals) - 1))))
        return round(vals[idx] * 1000.0, 3)
    return {"itl_p50_ms": _pct(0.5), "itl_p95_ms": _pct(0.95),
            "itl_max_ms": round(vals[-1] * 1000.0, 3)}


def resource_peaks(run_id: int) -> Dict[str, Any]:
    """Reuse the telemetry summary already computed for the API."""
    try:
        from backend.ops.stats import get_run_telemetry
        summary = (get_run_telemetry(run_id, 0) or {}).get("summary") or {}
        return {k: v for k, v in summary.items()
                if k.startswith("peak_") or k in ("samples", "duration_s")}
    except Exception as exc:
        logger.debug("resource peak summary failed: %s", exc)
        return {}
