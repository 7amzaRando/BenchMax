"""ZebraLogic (WildEval/ZebraLogic) — logic-grid constraint puzzles.

1,000 machine-verified puzzles (2×2 … 6×6 grids). The model returns the solved
grid as JSON; grading is exact, structural and local — no Docker, no judge.
"""
import json
import logging
import re
from typing import Dict, Any, List, Optional, Tuple

from backend.benchmarks.base import BaseBenchmark
from backend.benchmarks.scoring import answer_text

logger = logging.getLogger(__name__)

_FENCED_JSON_RE = re.compile(r"```(?:json)?\s*(\{.*?\})\s*```", re.DOTALL)


def _json_candidates(text: str) -> List[str]:
    """Return every balanced {...} span (inner and outer), string-aware.

    Prose can contain an unbalanced '{' that would otherwise swallow the
    real grid into one unparseable span; emitting every matched pair lets
    the caller fall back to the grid itself.
    """
    spans: List[str] = []
    stack: List[int] = []
    in_str = False
    escape = False
    for i, ch in enumerate(text):
        if in_str:
            if escape:
                escape = False
            elif ch == "\\":
                escape = True
            elif ch == '"':
                in_str = False
            continue
        if ch == '"':
            in_str = True
        elif ch == "{":
            stack.append(i)
        elif ch == "}":
            if stack:
                s = stack.pop()
                spans.append(text[s:i + 1])
    return spans


def _last_balanced_json(text: str) -> Optional[str]:
    """Return the last balanced {...} substring, ignoring braces inside strings."""
    spans = _json_candidates(text)
    return spans[-1] if spans else None


def _extract_json(text: str) -> Tuple[Optional[str], Optional[str]]:
    """Extract the candidate JSON object text from a model response.

    Fenced blocks and balanced spans are merged in document order and scanned
    newest-first: a grid-shaped object (header+rows) wins over a later scratch
    object, and a later real grid wins over an earlier fenced example. Garbage
    fences and poisoned outer spans no longer hide a valid bare grid.
    Fail-closed: None + reason otherwise.
    """
    candidates: List[Tuple[int, str]] = []
    for m in _FENCED_JSON_RE.finditer(text):
        candidates.append((m.start(1), m.group(1)))
    for span in _json_candidates(text):
        pos = text.find(span)
        candidates.append((pos if pos >= 0 else 0, span))
    candidates.sort(key=lambda c: c[0])

    def _is_grid(span: str) -> bool:
        parsed, _ = _parse_json(span)
        return isinstance(parsed, dict) and "header" in parsed and "rows" in parsed

    for _, span in reversed(candidates):
        if _is_grid(span):
            return span, None
    for _, span in reversed(candidates):
        parsed, _ = _parse_json(span)
        if parsed is not None:
            return span, None
    if not candidates:
        return None, "No JSON object found in response"
    return None, "Unparseable JSON grid"


def _parse_json(candidate: str) -> Tuple[Optional[dict], Optional[str]]:
    try:
        obj = json.loads(candidate)
        return (obj if isinstance(obj, dict) else None), None
    except json.JSONDecodeError as e:
        # Retry with single→double quote replacement only when the error looks
        # like a quote problem — never over-normalize.
        quote_error = any(tok in (e.msg or "").lower() for tok in ("expecting value", "double quotes", "property name"))
        if quote_error and "'" in candidate:
            try:
                obj = json.loads(candidate.replace("'", '"'))
                return (obj if isinstance(obj, dict) else None), None
            except json.JSONDecodeError:
                pass
        return None, f"Unparseable JSON grid: {e}"


def _normalize_cell(cell: Any) -> str:
    s = re.sub(r"\s+", " ", str(cell).strip().lower())
    return s.rstrip(".")


def compare_grid(parsed: dict, solution: dict) -> Tuple[int, int, int, int]:
    """Compare a parsed model grid against the expected solution.

    Returns (matched_cells, total_cells, rows_fully_correct, total_rows).
    Raises ValueError with a "Missing columns: ..." message when an expected
    column is absent from the model header.
    """
    expected_header = solution.get("header", [])
    expected_rows = solution.get("rows", [])
    total_cells = sum(len(row) for row in expected_rows)
    total_rows = len(expected_rows)

    model_header = parsed.get("header")
    if not isinstance(model_header, list):
        raise ValueError("Model grid is missing a 'header' list")
    model_rows = parsed.get("rows")
    if not isinstance(model_rows, list):
        raise ValueError("Model grid is missing a 'rows' list")
    for i, model_row in enumerate(model_rows):
        if not isinstance(model_row, list):
            raise ValueError(f"Model row {i + 1} is not a list (got {type(model_row).__name__})")
    if len(model_rows) > len(expected_rows):
        raise ValueError(
            f"Model grid has {len(model_rows) - len(expected_rows)} extra row(s) "
            f"(expected {len(expected_rows)} rows) — grid is not structurally exact")

    col_index = {}
    for idx, name in enumerate(model_header):
        key = str(name).strip().lower()
        if key and key not in col_index:
            col_index[key] = idx

    missing = [h for h in expected_header if str(h).strip().lower() not in col_index]
    if missing:
        raise ValueError(f"Missing columns: {', '.join(str(m) for m in missing)}")

    matched = 0
    rows_ok = 0
    for r_idx, expected_row in enumerate(expected_rows):
        model_row = model_rows[r_idx] if r_idx < len(model_rows) else []
        row_ok = True
        for c_idx, expected_cell in enumerate(expected_row):
            exp_col = str(expected_header[c_idx]).strip().lower()
            m_idx = col_index[exp_col]
            model_cell = model_row[m_idx] if m_idx < len(model_row) else None
            if _normalize_cell(model_cell) == _normalize_cell(expected_cell):
                matched += 1
            else:
                row_ok = False
        if row_ok:
            rows_ok += 1
    return matched, total_cells, rows_ok, total_rows


class ZebraLogicBenchmark(BaseBenchmark):
    def __init__(self, db, client, quick_test=False):
        super().__init__(db, client, quick_test)

    def load_dataset(self) -> List[Dict[str, Any]]:
        path = self._resolve_dataset(
            "zebralogic_full.json",
            fetch_hint="Run 'scripts/fetch_zebralogic.py' to download it.",
        )
        data = [dict(item) for item in self._load_json_cached(path)]
        for item in data:
            item["task_id"] = str(item.get("task_id", f"zebralogic/{item.get('puzzle_id', 'unknown')}"))
        return data

    def _parse_grid(self, answer: str) -> Tuple[Optional[dict], Optional[str]]:
        candidate, err = _extract_json(answer)
        if candidate is None:
            return None, err
        return _parse_json(candidate)

    def _compare(self, parsed: dict, solution: dict):
        return compare_grid(parsed, solution)

    async def evaluate_sample(self, sample: Dict[str, Any], params: Dict[str, Any], model_name: str) -> Dict[str, Any]:
        prompt = sample.get("prompt", "")
        gen = await self._generate(prompt, params, model_name)
        answer, _no_answer = answer_text(gen)

        solution = sample.get("solution", {})
        size = sample.get("size", "")
        category = size.replace("*", "x") if size else "zebralogic"

        if not answer.strip():
            return self._result(
                prompt, gen,
                extracted_code="",
                correct=False,
                error_message="Empty response",
                scoring_details={
                    "category": category,
                    "size": size,
                    "puzzle_id": sample.get("puzzle_id"),
                    "cell_accuracy": 0.0,
                    "row_accuracy": 0.0,
                },
            )

        parsed, err = self._parse_grid(answer)

        if parsed is None:
            return self._result(
                prompt, gen,
                extracted_code=answer[:4000],
                correct=False,
                error_message=err or "Unparseable JSON grid",
                scoring_details={
                    "category": category,
                    "size": size,
                    "puzzle_id": sample.get("puzzle_id"),
                    "cell_accuracy": 0.0,
                    "row_accuracy": 0.0,
                },
            )

        try:
            matched, total, rows_ok, expected_rows = self._compare(parsed, solution)
        except ValueError as e:
            return self._result(
                prompt, gen,
                extracted_code=answer[:4000],
                correct=False,
                error_message=str(e),
                scoring_details={
                    "category": category,
                    "size": size,
                    "puzzle_id": sample.get("puzzle_id"),
                    "cell_accuracy": 0.0,
                    "row_accuracy": 0.0,
                },
            )

        correct = matched == total and total > 0
        cell_accuracy = matched / total if total else 0.0
        row_accuracy = rows_ok / expected_rows if expected_rows else 0.0

        return self._result(
            prompt, gen,
            extracted_code=answer[:4000],
            correct=correct,
            error_message=None if correct else f"Grid mismatch ({matched}/{total} cells)",
            scoring_details={
                "category": category,
                "size": size,
                "puzzle_id": sample.get("puzzle_id"),
                "cell_accuracy": round(cell_accuracy, 4),
                "row_accuracy": round(row_accuracy, 4),
            },
        )
