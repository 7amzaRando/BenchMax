"""OS shell integration: launch external programs the platform way."""

import os
import subprocess
import sys


def open_folder(path) -> None:
    """Open *path* in the OS file manager (Explorer / Finder / xdg-open).

    Kept out of the API router so the handler only validates and maps errors.
    Raises OSError/RuntimeError when the platform cannot launch it; callers
    translate that into their own error surface.
    """
    target = str(path)
    if sys.platform == "win32":
        os.startfile(target)  # type: ignore[attr-defined]
    elif sys.platform == "darwin":
        subprocess.Popen(["open", target])
    else:
        subprocess.Popen(["xdg-open", target])
