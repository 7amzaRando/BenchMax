"""Install the Aider-native harness checkouts (aider + polyglot-benchmark).

Wired into the app's dataset installer for the "Aider Polyglot (Native)"
benchmark, and runnable directly:

    python scripts/fetch_aider_native.py
    python scripts/aider_native.py build   # then build the Docker image

The checkouts live under .aider-bench/ (gitignored).
"""

from __future__ import annotations

import shlex
import subprocess
import threading
from pathlib import Path
from typing import Callable

from backend.datasets_fetch import common

AIDER_REPO = "https://github.com/Aider-AI/aider.git"
POLYGLOT_REPO = "https://github.com/Aider-AI/polyglot-benchmark.git"
# Upstream commits pinned so the image content cannot drift with branch HEAD.
# To bump: `git ls-remote <repo> HEAD`, update the SHA, then re-run setup/build
# in a fresh .aider-bench/ checkout (existing clones are left untouched).
AIDER_COMMIT = "5dc9490bb35f9729ef2c95d00a19ccd30c26339c"
POLYGLOT_COMMIT = "7e0611e77b54e2dea774cdc0aa00cf9f7ed6144f"


def _run(cmd: list[str], progress: Callable[[str], None],
         cancel: threading.Event | None) -> int:
    progress("+ " + " ".join(shlex.quote(c) for c in cmd))
    common.check_cancel(cancel)
    proc = subprocess.Popen(cmd, stdout=subprocess.PIPE,
                            stderr=subprocess.STDOUT, text=True)
    while True:
        try:
            output, _ = proc.communicate(timeout=5)
            break
        except subprocess.TimeoutExpired:
            if cancel is not None and cancel.is_set():
                proc.terminate()
                try:
                    proc.wait(timeout=10)
                except subprocess.TimeoutExpired:
                    proc.kill()
                    proc.wait(timeout=10)
                raise common.FetchCancelled("dataset install cancelled")
    if output:
        for line in output.splitlines():
            progress(line)
    return proc.returncode


def _clone_pinned(repo: str, commit: str, dest: Path,
                  progress: Callable[[str], None],
                  cancel: threading.Event | None) -> int:
    """Shallow-clone ``repo`` into ``dest`` and check out the pinned ``commit``.

    An existing checkout is left untouched (same skip-if-present behaviour as
    before); delete the directory to re-clone at a different pin.
    """
    if dest.exists():
        progress(f"{dest} already exists; skipping clone")
        return 0
    dest.parent.mkdir(parents=True, exist_ok=True)
    rc = _run(["git", "clone", "--config", "core.autocrlf=false", "--depth", "1",
               "--single-branch", repo, str(dest)], progress, cancel)
    if rc != 0:
        return rc
    # The pin may be older than the shallow tip, so fetch exactly that commit.
    rc = _run(["git", "-C", str(dest), "fetch", "--depth", "1", "origin", commit],
              progress, cancel)
    if rc != 0:
        return rc
    return _run(["git", "-C", str(dest), "checkout", "--detach", commit],
                progress, cancel)


def fetch(target_dir: Path, hf_token: str, progress: Callable[[str], None],
          cancel: threading.Event) -> None:
    aider_dir = common.out(target_dir, ".aider-bench/aider")
    polyglot_dir = common.out(target_dir, ".aider-bench/polyglot-benchmark")
    runs_dir = common.out(target_dir, ".aider-bench/benchmarks")

    aider_dir.parent.mkdir(parents=True, exist_ok=True)
    rc = _clone_pinned(AIDER_REPO, AIDER_COMMIT, aider_dir, progress, cancel)
    if rc != 0:
        raise RuntimeError(
            f"Failed to clone pinned aider checkout ({AIDER_COMMIT}): git exited {rc}"
        )
    rc = _clone_pinned(POLYGLOT_REPO, POLYGLOT_COMMIT, polyglot_dir,
                       progress, cancel)
    if rc != 0:
        raise RuntimeError(
            f"Failed to clone pinned polyglot-benchmark checkout "
            f"({POLYGLOT_COMMIT}): git exited {rc}"
        )
    runs_dir.mkdir(parents=True, exist_ok=True)
    progress("Aider-native checkouts ready under "
             + str(common.out(target_dir, ".aider-bench")))
