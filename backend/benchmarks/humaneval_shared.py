"""Shared generations for paired HumanEval / HumanEval+ runs.

Starting either benchmark creates two linked Run rows (see
``backend.ops.bench.expand_paired_benchmarks``). The first one in the chain
generates a completion for every task; the second one reuses that *exact*
generation and only pays for its own grader. The model is therefore called
once instead of twice, while both benchmark scores keep their existing,
independent result rows and scoring semantics.

Entries are keyed by ``(pair token, task id, prompt digest, config digest)``.
The pair token is unique per invocation, so a stale generation can never leak
between unrelated runs. Entries expire after ``PAIR_TTL_SECONDS`` and the
companion clears its token in ``cleanup()`` — a halted/abandoned pair cannot
keep generations in memory forever.
"""

from __future__ import annotations

import hashlib
import json
import threading
import time
from typing import Any, Dict

_LOCK = threading.RLock()
_ENTRIES: Dict[str, Dict[str, Dict[str, Any]]] = {}
_CREATED: Dict[str, float] = {}

PAIR_TTL_SECONDS = 6 * 60 * 60  # a queued companion can wait this long at most
_MAX_PAIRS = 12


def pair_token(params: Dict[str, Any] | None) -> str | None:
    """Return the pair token stored in a run's parameters, if any."""
    if not params:
        return None
    token = params.get("_he_pair_token")
    return token if isinstance(token, str) and token else None


def config_digest(params: Dict[str, Any] | None) -> str:
    """Digest of generation-affecting config (guards retry/resume reuse)."""
    params = params or {}
    raw = json.dumps({
        "temperature": params.get("temperature", 0.0),
        "max_completion_tokens": params.get("max_completion_tokens"),
        "system_prompt": params.get("system_prompt"),
        "quick_test": bool(params.get("quick_test", False)),
    }, sort_keys=True, default=str)
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()[:16]


def entry_point_digest(entry_point: str) -> str:
    return hashlib.sha256((entry_point or "").encode("utf-8", "replace")).hexdigest()[:16]


def entry_key(task_id: str, entry_point: str, config: str) -> str:
    """Identify one question across the two dataset variants.

    The full HumanEval and HumanEval+ rows share task ids and entry points;
    only HumanEval/115 moves an ``import`` between versions, so keying on the
    entry point (rather than the whole prompt) lets the companion reuse that
    generation. The quick-test mini files are hand-written and one task asks
    a genuinely different question — its entry point differs, so no generation
    is reused there and neither benchmark is scored against the wrong answer.
    """
    return f"{task_id}|{entry_point_digest(entry_point)}|{config}"


def _evict_expired(now: float) -> None:
    expired = [token for token, created in _CREATED.items()
               if now - created > PAIR_TTL_SECONDS]
    for token in expired:
        _ENTRIES.pop(token, None)
        _CREATED.pop(token, None)


def store(token: str, key: str, payload: Dict[str, Any]) -> None:
    """Cache one generation payload for a paired run."""
    if not token:
        return
    now = time.monotonic()
    with _LOCK:
        _evict_expired(now)
        if token not in _ENTRIES:
            # Bound memory even if many pairs are queued in one session.
            while len(_ENTRIES) >= _MAX_PAIRS:
                oldest = min(_CREATED, key=_CREATED.get)
                _ENTRIES.pop(oldest, None)
                _CREATED.pop(oldest, None)
            _CREATED[token] = now
            _ENTRIES[token] = {}
        _ENTRIES[token][key] = payload


def get(token: str | None, key: str) -> Dict[str, Any] | None:
    """Return a cached payload (peek, not consume) or ``None``."""
    if not token:
        return None
    with _LOCK:
        _evict_expired(time.monotonic())
        return _ENTRIES.get(token, {}).get(key)


def clear(token: str | None) -> None:
    """Release every generation cached for one pair."""
    if not token:
        return
    with _LOCK:
        _ENTRIES.pop(token, None)
        _CREATED.pop(token, None)
