"""Install the official EvalPlus HumanEval+ v0.1.10 dataset (164 problems).

Source: github.com/evalplus/humanevalplus_release release tag v0.1.10 — the
exact dataset version hard-coded by the EvalPlus grader (HUMANEVAL_PLUS_VERSION
in evalplus/data/humaneval.py). The previous HF snapshot (commit 03b5016) had
125,033 inputs, patched tasks 1/28/32 and precomputed inline results; it is
NOT comparable to official leaderboards and is no longer accepted.

Writes:
  data/humaneval_plus_full.json  — all 164 official rows (124,253 inputs)
  data/humaneval_plus_mini.json  — official mini rows for tasks 0..4 (quick test)
"""
import gzip
import io
import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent.parent))

try:
    import httpx
except ImportError:
    httpx = None

DATA_DIR = Path(__file__).parent.parent / "data"
RELEASE_TAG = "v0.1.10"
BASE_URL = (
    "https://github.com/evalplus/humanevalplus_release/releases/download/"
    f"{RELEASE_TAG}"
)
SOURCES = {
    "full": f"{BASE_URL}/HumanEvalPlus.jsonl.gz",
    "mini": f"{BASE_URL}/HumanEvalPlus-Mini.jsonl.gz",
}
EXPECTED_COUNT = 164
EXPECTED_TOTAL_INPUTS = 124_253
MINI_IDS = (0, 1, 2, 3, 4)
REQUIRED = {
    "task_id", "prompt", "canonical_solution", "entry_point",
    "base_input", "plus_input", "atol",
}


def _download(url: str) -> bytes:
    if httpx is not None:
        with httpx.Client(timeout=180.0, follow_redirects=True) as client:
            resp = client.get(url)
            resp.raise_for_status()
            return resp.content
    import urllib.request
    with urllib.request.urlopen(url, timeout=180) as resp:
        return resp.read()


def _parse(raw: bytes) -> list[dict]:
    rows = [
        json.loads(line)
        for line in gzip.GzipFile(fileobj=io.BytesIO(raw)).read().decode("utf-8").splitlines()
        if line.strip()
    ]
    if len(rows) != EXPECTED_COUNT:
        raise ValueError(f"expected {EXPECTED_COUNT} rows, got {len(rows)}")
    for row in rows:
        missing = REQUIRED - set(row)
        if missing:
            raise ValueError(f"row {row.get('task_id')} is missing official fields: {sorted(missing)}")
    expected_ids = {f"HumanEval/{i}" for i in range(EXPECTED_COUNT)}
    if {r["task_id"] for r in rows} != expected_ids:
        raise ValueError("dataset task ids do not match HumanEval/0..163")
    return rows


def _verify(rows: list[dict]) -> None:
    total = sum(len(r["base_input"]) + len(r["plus_input"]) for r in rows)
    if total != EXPECTED_TOTAL_INPUTS:
        raise ValueError(f"official v0.1.10 has {EXPECTED_TOTAL_INPUTS} inputs, got {total}")
    t32 = next(r for r in rows if r["task_id"] == "HumanEval/32")
    if t32["atol"] != 1e-4 or len(t32["base_input"]) + len(t32["plus_input"]) != 888:
        raise ValueError("HumanEval/32 does not match the official v0.1.10 oracle")


def main() -> None:
    full = _parse(_download(SOURCES["full"]))
    _verify(full)
    mini_all = _parse(_download(SOURCES["mini"]))
    mini = [r for r in mini_all if int(r["task_id"].split("/")[-1]) in MINI_IDS]
    if len(mini) != len(MINI_IDS):
        raise ValueError("official mini file is missing one of tasks 0..4")

    full_path = DATA_DIR / "humaneval_plus_full.json"
    mini_path = DATA_DIR / "humaneval_plus_mini.json"
    full_path.write_text(json.dumps(full, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    mini_path.write_text(json.dumps(mini, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")

    print(f"Wrote {len(full)} official HumanEval+ v0.1.10 problems to {full_path}")
    print(f"  inputs: {sum(len(r['base_input']) + len(r['plus_input']) for r in full)}")
    print(f"Wrote {len(mini)} mini problems to {mini_path} (tasks {', '.join(map(str, MINI_IDS))})")


if __name__ == "__main__":
    main()
