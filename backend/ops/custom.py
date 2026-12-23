"""Custom benchmark registry — user-authored JSON benchmark definitions.

Custom benchmarks live one-file-per-benchmark under
``ROOT/records/custom_benchmarks/<slug>.json`` (ROOT is %LOCALAPPDATA%\\BenchMax
when frozen, so definitions survive upgrades and .exe rebuilds). They reuse the
hardened scorers in ``backend/benchmarks/scoring.py::score_sample()`` verbatim —
no eval/exec/import of user content, no code execution, no Docker.

Hard constraint: **no arbitrary Python**. Only the six score_sample types are
allowed: mcq, mcq_multi, exact, exact_multi, constraint, free_form.
"""

import json
import logging
import os
import re
import threading
import time
from pathlib import Path

from backend.config import BENCHMARKS, BENCHMARK_META, ROOT

logger = logging.getLogger(__name__)

CUSTOM_DIR = ROOT / "records" / "custom_benchmarks"
SLUG_RE = re.compile(r"^[a-z0-9][a-z0-9-]{0,63}$")
MAX_SAMPLES = 20_000
MAX_BYTES = 25 * 1024 * 1024
MAX_NAME_LEN = 200

# Allowed sample types — mirrors score_sample()'s dispatch table (code type is
# deliberately excluded: it requires executing model-written code, which the
# custom builder must never do).
ALLOWED_TYPES = {"mcq", "mcq_multi", "exact", "exact_multi", "constraint", "free_form"}
# Exact rule names handled by scoring.py::_check_constraint() — do not invent new ones.
CONSTRAINT_RULES = {
    "word_count", "nth_word", "comma_count", "contains", "forbidden",
    "ends_with", "starts_with", "no_consecutive_initial", "contains_quote",
}
_VALID_MATCH_MODES = {"strict", "numeric"}
_INT_STR_RE = re.compile(r"-?\d+")


def _is_int_spec(value) -> bool:
    """True for JSON-integer-like values: int (not bool), float with integral value, or an int string."""
    if isinstance(value, bool):
        return False
    if isinstance(value, int):
        return True
    if isinstance(value, float):
        return value.is_integer()
    if isinstance(value, str):
        return bool(_INT_STR_RE.fullmatch(value.strip()))
    return False


def _validate_constraint_spec(spec: dict, prefix: str, j: int) -> list[str]:
    """Fail-closed per-rule key requirements for custom-benchmark constraints.

    A rule missing its required keys would pass vacuously at scoring time —
    reject it here instead. Returns a list of error strings (empty when valid).
    """
    rule = spec.get("rule", "")
    errors: list[str] = []

    def err(msg: str) -> None:
        errors.append(f"{prefix} constraint {j} rule '{rule}': {msg}")

    text_rules = {"contains", "starts_with", "ends_with"}
    if rule in text_rules:
        text = spec.get("text")
        if not isinstance(text, str) or not text.strip():
            err("requires a non-empty 'text' string")
        if rule == "contains" and "min_count" in spec:
            if not _is_int_spec(spec["min_count"]):
                err(f"'min_count' must be an integer (got {spec['min_count']!r})")
            elif int(spec["min_count"]) < 1:
                err(f"'min_count' must be >= 1 (got {spec['min_count']!r})")
    elif rule == "forbidden":
        words = spec.get("words")
        if not isinstance(words, list) or not words:
            err("requires a non-empty 'words' list of strings")
        elif any(not isinstance(w, str) or not w.strip() for w in words):
            err("'words' must contain only non-empty strings")
    elif rule == "nth_word":
        if not _is_int_spec(spec.get("n")):
            err(f"requires an integer 'n' (got {spec.get('n')!r})")
        word = spec.get("word")
        if not isinstance(word, str) or not word.strip():
            err("requires a non-empty 'word' string")
    elif rule == "word_count":
        bounds = [key for key in ("eq", "min", "max") if key in spec]
        if not bounds:
            err("requires at least one integer bound ('eq', 'min' or 'max')")
        else:
            for key in bounds:
                if not _is_int_spec(spec[key]):
                    err(f"'{key}' must be an integer (got {spec[key]!r})")
    elif rule == "comma_count":
        if not any(key in spec for key in ("eq", "min", "max")):
            err("requires at least one integer bound ('eq', 'min' or 'max')")
        else:
            for key in ("eq", "min", "max"):
                if key in spec and not _is_int_spec(spec[key]):
                    err(f"'{key}' must be an integer (got {spec[key]!r})")
    return errors

_lock = threading.RLock()
# 2s TTL directory cache — custom files change rarely, but a save must be
# visible to the very next run/tab refresh.
_dir_cache: dict = {"ts": 0.0, "items": []}
_DIR_CACHE_TTL = 2.0


class ValidationError(ValueError):
    """A definition failed validation; ``.errors`` holds every problem found."""

    def __init__(self, errors: list[str]):
        super().__init__("; ".join(errors[:3]) if errors else "validation failed")
        self.errors = list(errors)


def custom_dir() -> Path:
    """Directory holding custom benchmark files (created on demand)."""
    d = CUSTOM_DIR
    d.mkdir(parents=True, exist_ok=True)
    return d


def _slugify(name: str) -> str:
    """Lowercase, collapse non-alphanumerics to single dashes, trim dashes."""
    s = re.sub(r"[^a-z0-9]+", "-", (name or "").lower()).strip("-")
    return s[:64]


def _reserved_keys() -> set[str]:
    """Dash-insensitive fingerprints of every built-in benchmark name.

    Both the slugified name and the slugified name with dashes removed are
    folded in, so 'human-eval' collides with the built-in 'HumanEval'.
    """
    builtins = {n for _, n in BENCHMARKS} | set(BENCHMARK_META.keys())
    keys: set[str] = set()
    for n in builtins:
        s = _slugify(n)
        keys.add(s)
        keys.add(s.replace("-", ""))
    return keys


def _is_reserved(name: str, slug: str) -> bool:
    keys = _reserved_keys()
    for candidate in (_slugify(name), slug, _slugify(name).replace("-", ""),
                      (slug or "").replace("-", "")):
        if candidate and candidate in keys:
            return True
    return False


def _utcnow_iso() -> str:
    return time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())


def _norm_letters(value) -> str:
    """Normalize valid_letters to the string form _expand_valid_letters expects.

    Accepts "A-D,F" strings verbatim and ["A","B","C","D"] lists joined ("ABCD").
    """
    if isinstance(value, str):
        return value.strip()
    if isinstance(value, (list, tuple)):
        return "".join(str(v).strip() for v in value if str(v).strip())
    return ""


def _validate_sample(s, i: int) -> tuple[dict | None, list[str]]:
    """Validate one sample against the per-type table. Returns (normalized, errors)."""
    prefix = f"sample {i}"
    if not isinstance(s, dict):
        return None, [f"{prefix}: must be a JSON object"]
    errors: list[str] = []
    stype = s.get("type")
    if stype not in ALLOWED_TYPES:
        return None, [f"{prefix}: unknown type {stype!r} (allowed: {', '.join(sorted(ALLOWED_TYPES))})"]
    prompt = s.get("prompt")
    if not isinstance(prompt, str) or not prompt.strip():
        return None, [f"{prefix}: 'prompt' is required and must be a non-empty string"]

    norm: dict = {"type": stype, "prompt": prompt}
    if s.get("task_id") not in (None, ""):
        norm["task_id"] = str(s["task_id"])
    category = s.get("category")
    if isinstance(category, str) and category.strip():
        norm["category"] = category.strip()

    if stype == "mcq":
        answer = s.get("answer")
        if not isinstance(answer, str) or not answer.strip():
            errors.append(f"{prefix}: type 'mcq' requires a non-empty string 'answer'")
        else:
            norm["answer"] = answer.strip()
        letters = _norm_letters(s.get("valid_letters"))
        if letters:
            norm["valid_letters"] = letters
        single = s.get("single_answer")
        if isinstance(single, bool):
            norm["single_answer"] = single
    elif stype == "mcq_multi":
        answers = s.get("answers")
        if not isinstance(answers, list) or not answers or not all(
                isinstance(a, str) and a.strip() for a in answers):
            errors.append(f"{prefix}: type 'mcq_multi' requires 'answers' as a non-empty list of strings")
        else:
            norm["answers"] = [a.strip() for a in answers]
        letters = _norm_letters(s.get("valid_letters"))
        if letters:
            norm["valid_letters"] = letters
    elif stype == "exact":
        answer = s.get("answer")
        answers = s.get("answers")
        if isinstance(answers, list) and answers and all(isinstance(a, str) and a.strip() for a in answers):
            norm["answers"] = [a.strip() for a in answers]
        elif isinstance(answer, str) and answer.strip():
            norm["answer"] = answer.strip()
        else:
            errors.append(f"{prefix}: type 'exact' requires 'answer' (string) or 'answers' (list of strings)")
        match = s.get("match")
        if match is not None:
            if match not in _VALID_MATCH_MODES:
                errors.append(f"{prefix}: 'match' must be 'strict' or 'numeric' (got {match!r})")
            else:
                norm["match"] = match
    elif stype == "exact_multi":
        answers = s.get("answers")
        if not isinstance(answers, list) or not answers or not all(
                isinstance(a, str) and a.strip() for a in answers):
            errors.append(f"{prefix}: type 'exact_multi' requires 'answers' as a non-empty list of strings")
        else:
            norm["answers"] = [a.strip() for a in answers]
        match = s.get("match")
        if match is not None:
            if match not in _VALID_MATCH_MODES:
                errors.append(f"{prefix}: 'match' must be 'strict' or 'numeric' (got {match!r})")
            else:
                norm["match"] = match
    elif stype == "constraint":
        constraints = s.get("constraints")
        if not isinstance(constraints, list) or not constraints:
            errors.append(f"{prefix}: type 'constraint' requires a non-empty 'constraints' list")
        else:
            norm_constraints = []
            for j, spec in enumerate(constraints):
                if not isinstance(spec, dict) or not isinstance(spec.get("rule"), str):
                    errors.append(f"{prefix} constraint {j}: must be an object with a 'rule' string")
                    continue
                rule = spec["rule"]
                if rule not in CONSTRAINT_RULES:
                    errors.append(
                        f"{prefix} constraint {j}: unknown rule {rule!r} "
                        f"(allowed: {', '.join(sorted(CONSTRAINT_RULES))})")
                    continue
                spec_errors = _validate_constraint_spec(spec, prefix, j)
                if spec_errors:
                    errors.extend(spec_errors)
                    continue
                norm_constraints.append(spec)
            if norm_constraints and len(norm_constraints) == len(constraints):
                norm["constraints"] = norm_constraints
    elif stype == "free_form":
        answer = s.get("answer")
        if not isinstance(answer, str) or not answer.strip():
            errors.append(f"{prefix}: type 'free_form' requires a non-empty keyword string 'answer'")
        else:
            norm["answer"] = answer.strip()

    return (norm if not errors else None), errors


def validate_definition(doc) -> tuple[dict, list[str]]:
    """Validate a custom-benchmark definition. Returns (normalized_doc, errors).

    Never raises. Collects ALL problems (first-failure-per-field wins inside a
    sample, but every sample is checked). The normalized doc is only meaningful
    when ``errors`` is empty.
    """
    try:
        return _validate_definition_inner(doc)
    except Exception as e:  # never raise — surface as a validation error
        logger.warning("validate_definition crashed on user input", exc_info=True)
        return {}, [f"Definition could not be processed: {e}"]


def _validate_definition_inner(doc) -> tuple[dict, list[str]]:
    errors: list[str] = []
    if not isinstance(doc, dict):
        return {}, ["Definition must be a JSON object"]
    if doc.get("schema_version") != 1:
        errors.append("schema_version must be 1")

    name = doc.get("name")
    if not isinstance(name, str) or not name.strip():
        errors.append("'name' is required and must be a non-empty string")
        name = ""
    elif len(name.strip()) > MAX_NAME_LEN:
        errors.append(f"'name' must be at most {MAX_NAME_LEN} characters")
    name = name.strip() if isinstance(name, str) else ""

    slug = doc.get("slug")
    if slug in (None, ""):
        slug = _slugify(name)
    slug = str(slug) if slug is not None else ""
    if not SLUG_RE.fullmatch(slug):
        errors.append(
            f"'slug' {slug!r} is invalid — use lowercase letters, digits and dashes "
            f"(max 64 chars, must start alphanumeric)")
    elif name and _is_reserved(name, slug):
        errors.append(
            f"name '{name}' collides with a built-in benchmark name — pick a different name")

    description = doc.get("description")
    if description is not None and not isinstance(description, str):
        errors.append("'description' must be a string")
        description = ""
    category = doc.get("category")
    if category is not None and not isinstance(category, str):
        errors.append("'category' must be a string")
        category = ""

    samples = doc.get("samples")
    if not isinstance(samples, list) or not samples:
        errors.append("'samples' must be a non-empty list")
        samples = []
    elif len(samples) > MAX_SAMPLES:
        errors.append(f"'samples' has {len(samples)} entries — maximum is {MAX_SAMPLES:,}")

    norm_samples: list[dict] = []
    seen_task_ids: dict[str, int] = {}
    for i, s in enumerate(samples[:MAX_SAMPLES]):
        norm, sample_errors = _validate_sample(s, i)
        errors.extend(sample_errors)
        if norm is None:
            continue
        tid = norm.get("task_id")
        if tid:
            if tid in seen_task_ids:
                errors.append(f"sample {i}: duplicate task_id '{tid}'")
            else:
                seen_task_ids[tid] = i
        norm_samples.append(norm)
    # Auto-assign missing task_ids as <slug>/<index> (positional over normalized
    # samples), skipping any that would collide with an explicit id — a
    # duplicate would abort the whole run at the (run_id, task_id) UNIQUE index.
    used_ids = set(seen_task_ids)
    for i, norm in enumerate(norm_samples):
        if not norm.get("task_id"):
            n = i
            tid = f"{slug or 'custom'}/{n}"
            while tid in used_ids:
                n += 1
                tid = f"{slug or 'custom'}/{n}"
            norm["task_id"] = tid
            used_ids.add(tid)

    normalized: dict = {
        "schema_version": 1,
        "name": name,
        "slug": slug,
        "description": (description or "").strip(),
        "category": (category or "").strip() or "Custom",
        "samples": norm_samples,
    }

    if not errors:
        try:
            size = len(json.dumps(normalized, ensure_ascii=False).encode("utf-8"))
            if size > MAX_BYTES:
                errors.append(
                    f"serialized definition is {size:,} bytes — maximum is {MAX_BYTES:,}")
        except (TypeError, ValueError) as e:
            errors.append(f"Definition is not serializable JSON: {e}")

    return normalized, errors


def save_custom_benchmark(doc) -> dict:
    """Validate then atomically write a custom benchmark definition.

    Raises ValidationError (a ValueError subclass) when the document is
    invalid. Preserves created_at when overwriting an existing slug.
    """
    normalized, errors = validate_definition(doc)
    if errors:
        raise ValidationError(errors)
    with _lock:
        directory = custom_dir()
        path = directory / f"{normalized['slug']}.json"
        existing = None
        if path.exists():
            try:
                existing = json.loads(path.read_text(encoding="utf-8"))
            except Exception:
                existing = None
        now = _utcnow_iso()
        normalized["created_at"] = (existing or {}).get("created_at") or now
        normalized["updated_at"] = now
        blob = json.dumps(normalized, ensure_ascii=False, indent=2).encode("utf-8")
        if len(blob) > MAX_BYTES:
            raise ValidationError([f"serialized definition is {len(blob):,} bytes — maximum is {MAX_BYTES:,}"])
        tmp = path.with_name(f".{path.name}.{os.getpid()}.tmp")
        try:
            tmp.write_bytes(blob)
            os.replace(tmp, path)
        except BaseException:
            # A failed write/replace (disk full, permissions, interrupt) must
            # not leave a hidden .tmp file behind; on success os.replace has
            # already consumed it, so this cleanup only runs on failure.
            try:
                tmp.unlink()
            except OSError:
                pass
            raise
        _dir_cache["ts"] = 0.0  # force rescan so the save is visible immediately
    logger.info("Saved custom benchmark '%s' (%d samples)", normalized["name"], len(normalized["samples"]))
    return normalized


def _scan_dir() -> list[dict]:
    """List valid custom definitions (2s TTL cache). Corrupt files are skipped
    with a WARNING — one bad file must not break the Run tab."""
    now = time.time()
    with _lock:
        if _dir_cache["items"] and (now - _dir_cache["ts"]) < _DIR_CACHE_TTL:
            return _dir_cache["items"]
        items: list[dict] = []
        directory = custom_dir()
        for path in sorted(directory.glob("*.json")):
            try:
                doc = json.loads(path.read_text(encoding="utf-8"))
            except Exception:
                logger.warning("Skipping unreadable custom benchmark file %s", path.name, exc_info=True)
                continue
            normalized, errors = validate_definition(doc)
            if errors:
                logger.warning("Skipping invalid custom benchmark file %s: %s", path.name, "; ".join(errors[:3]))
                continue
            items.append(normalized)
        _dir_cache["items"] = items
        _dir_cache["ts"] = now
        return items


def list_custom_benchmarks() -> list[dict]:
    """Metadata for every valid custom benchmark, sorted by name."""
    metas = []
    for doc in _scan_dir():
        metas.append({
            "name": doc.get("name", ""),
            "slug": doc.get("slug", ""),
            "description": doc.get("description", ""),
            "category": doc.get("category") or "Custom",
            "samples": len(doc.get("samples") or []),
            "updated_at": doc.get("updated_at", ""),
        })
    metas.sort(key=lambda m: m["name"].lower())
    return metas


def custom_benchmark_names() -> dict[str, dict]:
    """``{name: meta}`` for the /api/benchmarks merge."""
    return {m["name"]: m for m in list_custom_benchmarks()}


def get_custom_benchmark(slug) -> dict | None:
    """Full document for one custom benchmark, or None when missing/invalid slug."""
    if not isinstance(slug, str) or not SLUG_RE.fullmatch(slug):
        return None
    path = custom_dir() / f"{slug}.json"
    if not path.exists():
        return None
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except Exception:
        logger.warning("Custom benchmark file %s is unreadable", path.name, exc_info=True)
        return None


def delete_custom_benchmark(slug) -> bool:
    """Delete one custom benchmark file. True when it existed."""
    if not isinstance(slug, str) or not SLUG_RE.fullmatch(slug):
        return False
    with _lock:
        path = custom_dir() / f"{slug}.json"
        if not path.exists():
            return False
        try:
            path.unlink()
        except OSError:
            logger.warning("Failed to delete custom benchmark file %s", path.name, exc_info=True)
            return False
        _dir_cache["ts"] = 0.0
    logger.info("Deleted custom benchmark '%s'", slug)
    return True


def slug_for_name(name) -> str | None:
    """Map a display name back to its slug (uses the 2s directory cache)."""
    if not isinstance(name, str) or not name.strip():
        return None
    items = _scan_dir()
    for meta in items:
        if meta.get("name") == name:
            return meta.get("slug")
    lowered = name.strip().lower()
    for meta in items:
        if str(meta.get("name", "")).lower() == lowered:
            return meta.get("slug")
    return None


def is_custom_benchmark(name) -> bool:
    """True when ``name`` resolves to a custom benchmark file on disk."""
    slug = slug_for_name(name) if isinstance(name, str) else None
    if not slug:
        return False
    return (custom_dir() / f"{slug}.json").exists()


def load_custom_samples(slug) -> list[dict]:
    """Load the samples array for one custom benchmark (task_ids auto-filled).

    Raises FileNotFoundError when the slug is unknown or the file is corrupt —
    the run loop marks the run FAILED with that message.
    """
    doc = get_custom_benchmark(slug)
    if doc is None:
        raise FileNotFoundError(
            f"Custom benchmark '{slug}' not found — records/custom_benchmarks/{slug}.json "
            f"is missing or unreadable (was it deleted?)")
    samples = doc.get("samples") or []
    for i, s in enumerate(samples):
        if isinstance(s, dict):
            s.setdefault("task_id", f"{slug}/{i}")
    return samples
