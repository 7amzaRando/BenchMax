"""Rebuild the anti-loop regression fixtures with abort-region tails.

The original fixtures stored only the first 800 chars of each response
(``raw_response_head``). Repetition detection fires at the END of a stream, so
replaying a head can never reproduce a production rejection — the old tests
passed for the wrong reason. This script pulls each fixture row's full
``results.raw_response`` from the local database and stores the last
``TAIL_CHARS`` characters of the phase that was aborted (``abort_tail``).

Usage (from the repo root)::

    .venv\\Scripts\\python scripts\\build_anti_loop_fixtures.py

Requires ``records/benchmax.db`` — the local run database, which is not part of
git. Rows whose result_id is missing from the database are left untouched and
reported at the end.
"""
from __future__ import annotations

import json
import sqlite3
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from backend.lm_studio.client import LMStudioClient  # noqa: E402

TAIL_CHARS = 2000
FIXTURE_DIR = ROOT / "tests" / "fixtures" / "anti_loop"
FIXTURE_FILES = ("genuine_loops.json", "false_positives.json", "clean_control.json")


def phase_text(client: LMStudioClient, raw: str, phase: str) -> str:
    """Return the text the detector actually buffered for ``phase``."""
    thinking, answer = client._parse_reasoning_and_answer(raw or "")
    if phase == "reasoning":
        return thinking or answer or (raw or "")
    return answer or thinking or (raw or "")


def main() -> int:
    db_path = ROOT / "records" / "benchmax.db"
    if not db_path.exists():
        print(f"missing database: {db_path}")
        return 1
    con = sqlite3.connect(f"file:{db_path.as_posix()}?mode=ro", uri=True)
    client = LMStudioClient(base_url="http://127.0.0.1:1234/v1")
    missing: list[tuple[str, int]] = []
    for name in FIXTURE_FILES:
        path = FIXTURE_DIR / name
        rows = json.loads(path.read_text(encoding="utf-8"))
        for row in rows:
            rid = int(row["result_id"])
            got = con.execute(
                "select raw_response from results where id = ?", (rid,)
            ).fetchone()
            if not got:
                missing.append((name, rid))
                continue
            phase = row.get("phase")
            if phase not in ("reasoning", "content"):
                phase = "content"
            text = phase_text(client, got[0], phase)
            row["abort_tail"] = text[-TAIL_CHARS:]
            row["phase_chars"] = len(text)
        path.write_text(
            json.dumps(rows, ensure_ascii=False, indent=2) + "\n", encoding="utf-8"
        )
        print(f"{name}: {len(rows)} rows updated")
    con.close()
    if missing:
        print("rows missing from the database (left as-is):")
        for name, rid in missing:
            print(f"  {name}: result_id={rid}")
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
