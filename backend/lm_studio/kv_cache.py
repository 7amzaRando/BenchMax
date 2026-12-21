"""Best-effort detection of LM Studio's KV-cache quantization types.

LM Studio does not expose the KV-cache quantization through its REST API
(``/api/v1/models`` lists context length, flash attention, batch sizes and
other load config, but not the cache types), and its server logs no longer
carry llama.cpp's load banner. The per-model load defaults are persisted as
JSON under the LM Studio data directory, so we read them from there.

This is inherently best-effort: the file is LM Studio's saved default load
config for a model, not a runtime override chosen in a session. A run that
loaded a model with explicit config overrides could differ. Anything that
cannot be resolved returns ``None`` -- callers must never fail a run over it.
"""
import json
import logging
import os
from pathlib import Path
from typing import Any, Dict, Optional, Tuple

logger = logging.getLogger(__name__)

# LM Studio's llama.cpp load-setting keys.
_K_KEY = "kCacheQuantizationType"
_V_KEY = "vCacheQuantizationType"


def lmstudio_home() -> Path:
    """LM Studio data directory (``LMSTUDIO_HOME`` overrides for tests)."""
    override = os.environ.get("LMSTUDIO_HOME")
    if override:
        return Path(override).expanduser()
    return Path.home() / ".lmstudio"


def _config_root() -> Path:
    return lmstudio_home() / ".internal" / "user-concrete-model-default-config"


def _score(rel_path: str, model_key: str, publisher: str) -> int:
    """Rank a config file path against a model key (higher is better)."""
    rel = rel_path.lower().replace("\\", "/")
    name = rel.rsplit("/", 1)[-1]
    stem = name[:-5] if name.endswith(".json") else name
    score = 0
    if publisher and rel.split("/", 1)[0] == publisher.lower():
        score += 100
    if rel == f"{model_key}.json":
        score += 100
    elif stem == model_key:
        score += 60
    elif stem.startswith(model_key):
        score += 40
    elif model_key in rel:
        score += 20
    else:
        return 0
    return score


def _parse_kv(path: Path) -> Tuple[Optional[str], Optional[str]]:
    """Extract (k, v) cache quantization from one LM Studio load config."""
    with open(path, "r", encoding="utf-8") as fh:
        data = json.load(fh)
    fields = ((data.get("load") or {}).get("fields") or []) if isinstance(data, dict) else []
    k: Optional[str] = None
    v: Optional[str] = None
    for field in fields:
        if not isinstance(field, dict):
            continue
        key = str(field.get("key") or "")
        if not key.endswith(_K_KEY) and not key.endswith(_V_KEY):
            continue
        value: Any = field.get("value")
        if isinstance(value, dict):
            # Unchecked means the quantization toggle is off (fp16 default).
            value = value.get("value") if value.get("checked") is not False else None
        if value is None or value == "":
            continue
        if key.endswith(_K_KEY):
            k = str(value)
        else:
            v = str(value)
    return k, v


def detect_kv_cache_quant(model_key: str, publisher: Optional[str] = None,
                          root: Optional[Path] = None) -> Dict[str, Optional[str]]:
    """Return ``{"k_cache_quant": ..., "v_cache_quant": ...}`` for a model.

    Never raises: unknown models, a missing LM Studio install, or a changed
    internal format all yield ``None`` values.
    """
    out: Dict[str, Optional[str]] = {"k_cache_quant": None, "v_cache_quant": None}
    try:
        if not model_key:
            return out
        cfg_root = Path(root) if root is not None else _config_root()
        if not cfg_root.is_dir():
            return out
        key = model_key.strip().lower()
        publisher_l = (publisher or "").strip().lower()
        candidates = []
        for path in cfg_root.rglob("*.json"):
            rel = path.relative_to(cfg_root).as_posix()
            # A known publisher is authoritative: never borrow another
            # publisher's config just because the model key looks similar.
            if publisher_l and rel.split("/", 1)[0].lower() != publisher_l:
                continue
            score = _score(rel, key, publisher_l)
            if score:
                candidates.append((score, rel, path))
        for _, _, path in sorted(candidates, key=lambda c: (-c[0], c[1])):
            # One malformed candidate config must not abort detection: the
            # next-best candidate can still answer.
            try:
                k, v = _parse_kv(path)
            except Exception as exc:
                logger.debug("KV cache config %s unreadable: %s", path, exc)
                continue
            if k or v:
                out["k_cache_quant"], out["v_cache_quant"] = k, v
                break
    except Exception as exc:  # never break a run for observability
        logger.debug("KV cache quantization probe failed: %s", exc)
    return out
