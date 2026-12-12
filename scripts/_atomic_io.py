"""Atomic file writes shared by the dataset fetch scripts.

A fetch script may be killed mid-write (installer timeout, Ctrl-C, disk full).
Writing straight to the final path then leaves a truncated JSON that the
benchmark later fails to load *and* that clobbered the previous good copy.
Writing to a sibling temp file and ``os.replace``-ing it into place means the
final path is always either the old file or the complete new one.

Imported as ``from _atomic_io import atomic_write_json``: the script's own
directory is ``sys.path[0]`` when a fetch script runs.
"""
import json
import os
import tempfile
from pathlib import Path


def atomic_write_bytes(path, data: bytes) -> None:
    """Write ``data`` to ``path`` atomically (temp file in the same dir + replace)."""
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp_name = tempfile.mkstemp(
        dir=str(path.parent), prefix=f".{path.name}.", suffix=".tmp"
    )
    try:
        with os.fdopen(fd, "wb") as f:
            f.write(data)
            f.flush()
            os.fsync(f.fileno())
        os.replace(tmp_name, path)
    except BaseException:
        # Never leave scratch files behind on a failed write.
        try:
            os.unlink(tmp_name)
        except OSError:
            pass
        raise


def atomic_write_json(path, obj, **dump_kwargs) -> None:
    """Serialize ``obj`` to JSON and write it atomically.

    ``dump_kwargs`` are forwarded to ``json.dumps`` (indent, ensure_ascii, ...).
    Serialization happens before any file is touched, so an unserializable
    object leaves the existing file untouched.
    """
    text = json.dumps(obj, **dump_kwargs)
    atomic_write_bytes(path, text.encode("utf-8"))
