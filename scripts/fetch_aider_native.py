"""Install the Aider-native harness checkouts (aider + polyglot-benchmark).

Wired into the app's dataset installer for the "Aider Polyglot (Native)"
benchmark, and runnable directly:

    python scripts/fetch_aider_native.py
    python scripts/aider_native.py build   # then build the Docker image

The checkouts live under .aider-bench/ (gitignored).
"""

import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


def main() -> int:
    rc = subprocess.call(
        [sys.executable, str(ROOT / "scripts" / "aider_native.py"), "setup"]
    )
    if rc == 0:
        print("Aider-native checkouts ready. "
              "Next: python scripts/aider_native.py build")
    return rc


if __name__ == "__main__":
    raise SystemExit(main())
