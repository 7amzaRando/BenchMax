"""ZebraLogic (WildEval/ZebraLogic) — logic-grid constraint puzzles.

1,000 machine-verified puzzles (2×2 … 6×6 grids). The prompt and answer shape
follow upstream's ZeroEval harness: the model returns
``{"reasoning": ..., "solution": {"House 1": {...}, ...}}`` and grading compares
the predicted solution table cell by cell against the truth table. Everything
is local and exact — no Docker, no judge.

The official last-complete-JSON parser is the scoring path. BenchMax's
string-aware extraction runs afterwards only as a diagnostic fallback (it can
recover a solution from prose the official parser chokes on, but it never
changes the official score).
"""
import json
import logging
import re
from typing import Any, Dict, List, Optional, Tuple

from backend.benchmarks.base import BaseBenchmark
from backend.benchmarks.scoring import answer_text

logger = logging.getLogger(__name__)

_FENCED_JSON_RE = re.compile(r"```(?:json)?\s*(\{.*?\})\s*```", re.DOTALL)

# Verbatim from ZeroEval src/templates/ZEBRA_GRID.py (Apache-2.0). Braces are
# literal (the example answer is JSON), so it is filled with str.replace, never
# str.format.
_OFFICIAL_PROMPT_TEMPLATE = """
# Example Puzzle 

There are 3 houses, numbered 1 to 3 from left to right, as seen from across the street. Each house is occupied by a different person. Each house has a unique attribute for each of the following characteristics:
 - Each person has a unique name: `Peter`, `Eric`, `Arnold`.
 - Each person has a unique favorite drink: `tea`, `water`, `milk`

## Clues for the Example Puzzle

1. Peter is in the second house.
2. Arnold is directly left of the one who only drinks water.
3. The one who only drinks water is directly left of the person who likes milk.

## Answer to the Example Puzzle

{
    "reasoning": "Given Clue 1, we know Peter is in House 2. According to Clue 2, Arnold is directly left of the one who only drinks water. The person in House 3 cannot be on the left of anyone, so Arnold must be in House 1. Thus, Peter drinks water, and Eric lives in House 3. Then, according to Clue 3, Eric drinks milk. Therefore, Arnold drinks tea.",
    "solution": {
        "House 1": {
            "Name": "Arnold",
            "Drink": "tea"
        },
        "House 2": {
            "Name": "Peter",
            "Drink": "water"
        },
        "House 3": {
            "Name": "Eric",
            "Drink": "milk"
        }
    }
}

# Puzzle to Solve 

{puzzle}


# Instruction

Now please solve the above puzzle. Present your reasoning and solution in the following json format:

{json_template}

"""


def build_official_prompt(puzzle: str, solution: Dict[str, Any]) -> str:
    """Upstream's ZebraLogic prompt (example + puzzle + answer template)."""
    header = solution.get("header") or []
    rows = solution.get("rows") or []
    template: Dict[str, Any] = {"reasoning": "___", "solution": {}}
    for i in range(len(rows)):
        template["solution"][f"House {i+1}"] = {
            header[j]: "___" for j in range(1, len(header))
        }
    return (
        _OFFICIAL_PROMPT_TEMPLATE
        .replace("{puzzle}", puzzle)
        .replace("{json_template}", json.dumps(template, indent=4))
    )


# The prompt shipped in stored datasets before the official switch.
_LEGACY_INSTRUCTION = "Solve the puzzle. Output ONLY a JSON object with this exact shape:"
_OFFICIAL_PROMPT_MARKER = "# Example Puzzle"


def upgrade_prompt(stored_prompt: str, solution: Dict[str, Any]) -> str:
    """Return the official prompt for a stored sample.

    Older datasets baked BenchMax's own header/rows instruction into the
    prompt; strip it (and the header line fetch added) and rebuild the
    official prompt from the puzzle text. Already-official or unknown
    prompts are returned unchanged.
    """
    if not stored_prompt or stored_prompt.lstrip().startswith(_OFFICIAL_PROMPT_MARKER):
        return stored_prompt
    idx = stored_prompt.rfind(_LEGACY_INSTRUCTION)
    if idx < 0:
        return stored_prompt
    puzzle = stored_prompt[:idx]
    header_line = "\n\n" + str(solution.get("header"))
    if puzzle.endswith(header_line):
        puzzle = puzzle[:-len(header_line)]
    elif "\n\n" in puzzle:
        puzzle = puzzle.rsplit("\n\n", 1)[0]
    return build_official_prompt(puzzle, solution)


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


def _ordered_candidates(text: str) -> List[str]:
    """Fenced blocks and balanced spans merged in document order."""
    candidates: List[Tuple[int, str]] = []
    for m in _FENCED_JSON_RE.finditer(text):
        candidates.append((m.start(1), m.group(1)))
    for span in _json_candidates(text):
        pos = text.find(span)
        candidates.append((pos if pos >= 0 else 0, span))
    candidates.sort(key=lambda c: c[0])
    return [span for _, span in candidates]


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
        return None, f"Unparseable JSON: {e}"


def _official_extract_json(text: str) -> Any:
    """Upstream's parser: the last complete outermost {...} object.

    Ported verbatim from ZeroEval's ``extract_last_complete_json`` (including
    its non-string-aware brace counting and newline stripping) so the score is
    the official one.
    """
    stack: List[int] = []
    last_json_start: Optional[int] = None
    last_json_str: Optional[str] = None
    for i, ch in enumerate(text):
        if ch == "{":
            stack.append(i)
            if last_json_start is None:
                last_json_start = i
        elif ch == "}":
            if stack:
                stack.pop()
                if not stack:
                    last_json_str = text[last_json_start:i + 1]
                    last_json_start = None
    if last_json_str:
        try:
            return json.loads(last_json_str.replace("\n", ""))
        except json.JSONDecodeError:
            pass
    return None


def solution_table(solution: Dict[str, Any]) -> Dict[str, Dict[str, str]]:
    """Truth table keyed by house: {"House 1": {"Name": ..., ...}, ...}."""
    header = solution.get("header") or []
    rows = solution.get("rows") or []
    if not header or header[0] != "House":
        return {}
    table: Dict[str, Dict[str, str]] = {}
    for i, row in enumerate(rows):
        table[f"House {i+1}"] = {
            header[j]: row[j] for j in range(1, len(header)) if j < len(row)
        }
    return table


def compare_solution(
    predicted: Dict[str, Any], solution: Dict[str, Any],
) -> Tuple[int, int, int, int]:
    """Official cell comparison.

    Returns (matched_cells, total_cells, rows_fully_correct, total_rows).
    Missing houses/columns and empty cells simply do not count as matches;
    a list-valued cell is compared by its first element (upstream behavior).
    """
    truth = solution_table(solution)
    total_cells = sum(len(v) for v in truth.values())
    matched = rows_ok = 0
    for house, expected in truth.items():
        row_ok = True
        got = predicted.get(house) if isinstance(predicted, dict) else None
        if not isinstance(got, dict):
            got = {}
        for column, truth_cell in expected.items():
            value = got.get(column)
            if value is None or (isinstance(value, (str, list)) and len(value) == 0):
                row_ok = False
                continue
            if isinstance(value, list):
                value = value[0] if value else None
            if isinstance(value, str) and str(truth_cell).lower().strip() == value.lower().strip():
                matched += 1
            else:
                row_ok = False
        if row_ok:
            rows_ok += 1
    return matched, total_cells, rows_ok, len(truth)


def _parse_official(answer: str) -> Tuple[Optional[Dict[str, Any]], Optional[str]]:
    obj = _official_extract_json(answer)
    if obj is None:
        return None, "No complete JSON object found in response"
    if not isinstance(obj, dict) or "solution" not in obj:
        return None, "No 'solution' object in response"
    solution = obj.get("solution")
    if not isinstance(solution, dict):
        return None, "Malformed 'solution' object in response"
    return solution, None


def _parse_fallback(answer: str) -> Tuple[Optional[Dict[str, Any]], Optional[str]]:
    """Diagnostic parse: official object recovered from prose, or legacy grid."""
    candidates = _ordered_candidates(answer)
    for span in reversed(candidates):
        obj, _ = _parse_json(span)
        if isinstance(obj, dict) and isinstance(obj.get("solution"), dict):
            return obj["solution"], "fallback_solution"
    for span in reversed(candidates):
        obj, _ = _parse_json(span)
        if not isinstance(obj, dict):
            continue
        header, rows = obj.get("header"), obj.get("rows")
        if not isinstance(header, list) or not isinstance(rows, list):
            continue
        h_idx = next(
            (i for i, h in enumerate(header) if str(h).strip().lower() == "house"), 0)
        table: Dict[str, Dict[str, Any]] = {}
        for i, row in enumerate(rows):
            if not isinstance(row, list):
                continue
            key = f"House {row[h_idx]}" if h_idx < len(row) else f"House {i+1}"
            table[key] = {
                header[j]: row[j] for j in range(len(header))
                if j != h_idx and j < len(row)
            }
        return table, "fallback_grid"
    return None, None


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
            item["prompt"] = upgrade_prompt(item.get("prompt", ""), item.get("solution", {}))
        return data

    async def evaluate_sample(self, sample: Dict[str, Any], params: Dict[str, Any], model_name: str) -> Dict[str, Any]:
        prompt = sample.get("prompt", "")
        gen = await self._generate(prompt, params, model_name)
        answer, _no_answer = answer_text(gen)

        solution = sample.get("solution", {})
        size = sample.get("size", "")
        category = size.replace("*", "x") if size else "zebralogic"
        base_details = {
            "category": category,
            "size": size,
            "puzzle_id": sample.get("puzzle_id"),
            "cell_accuracy": 0.0,
            "row_accuracy": 0.0,
        }

        if not answer.strip():
            return self._result(
                prompt, gen,
                extracted_code="",
                correct=False,
                error_message="Empty response",
                scoring_details=base_details,
            )

        predicted, err = _parse_official(answer)
        if predicted is None:
            # Diagnostic only: never changes the official score.
            fallback, fallback_kind = _parse_fallback(answer)
            details = dict(base_details, parser="none")
            if fallback is not None:
                f_matched, f_total, _, _ = compare_solution(fallback, solution)
                details["fallback_parser"] = fallback_kind
                details["fallback_cell_accuracy"] = round(f_matched / f_total, 4) if f_total else 0.0
            return self._result(
                prompt, gen,
                extracted_code=answer[:4000],
                correct=False,
                error_message=err or "No 'solution' object in response",
                scoring_details=details,
            )

        matched, total, rows_ok, total_rows = compare_solution(predicted, solution)
        correct = matched == total and total > 0
        return self._result(
            prompt, gen,
            extracted_code=answer[:4000],
            correct=correct,
            error_message=None if correct else f"Grid mismatch ({matched}/{total} cells)",
            scoring_details=dict(
                base_details,
                parser="official",
                cell_accuracy=round(matched / total, 4) if total else 0.0,
                row_accuracy=round(rows_ok / total_rows, 4) if total_rows else 0.0,
            ),
        )
