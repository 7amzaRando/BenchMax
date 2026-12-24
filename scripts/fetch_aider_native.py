"""Fetch the Aider Polyglot (Native) dataset — thin CLI wrapper (BM-AUD-020a).

All fetch logic lives in ``backend/datasets_fetch/aider_native.py`` so the
in-process installer (source and frozen builds) and this script share one
implementation. Running this script writes outputs under the repo root,
exactly as the original standalone fetch script did.
"""

import os
import sys
import threading
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
sys.path.insert(0, str(Path(__file__).resolve().parent))

try:
    from _hf_token import ensure_hf_token

    ensure_hf_token()
except Exception:
    pass

from backend.config import ROOT  # noqa: E402
from backend.datasets_fetch import ensure_loaded  # noqa: E402


def main():
    fetcher = ensure_loaded()['Aider Polyglot (Native)']
    try:
        fetcher.fetch(
            ROOT,
            os.environ.get("HF_TOKEN", ""),
            lambda msg: print(msg, flush=True),
            threading.Event(),
        )
    except Exception as e:
        print(f"ERROR: {e}", file=sys.stderr, flush=True)
        raise SystemExit(1) from e


if __name__ == "__main__":
    main()
