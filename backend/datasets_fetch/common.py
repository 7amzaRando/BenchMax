"""Shared helpers for dataset fetchers (BM-AUD-020a).

Stdlib-only at import time: every optional dependency is imported lazily by
the helper that needs it, so the registry — and therefore the frozen app's
startup smoke check — never fails just because ``datasets`` is absent.
"""

from __future__ import annotations

import json
import os
import tempfile
import threading
import urllib.request
from pathlib import Path
from typing import Callable


class FetchCancelled(RuntimeError):
    """Raised by a fetcher when its cancel event is set."""


def check_cancel(cancel: threading.Event | None) -> None:
    if cancel is not None and cancel.is_set():
        raise FetchCancelled("dataset install cancelled")


def out(target_dir: Path, rel: str) -> Path:
    """Path of a declared output under the staging/root mirror."""
    return Path(target_dir) / rel


def atomic_write_bytes(path: Path, data: bytes) -> None:
    """Write ``data`` atomically (temp sibling + os.replace)."""
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp_name = tempfile.mkstemp(
        dir=str(path.parent), prefix=f".{path.name}.", suffix=".tmp")
    try:
        with os.fdopen(fd, "wb") as f:
            f.write(data)
            f.flush()
            os.fsync(f.fileno())
        os.replace(tmp_name, path)
    except BaseException:
        try:
            os.unlink(tmp_name)
        except OSError:
            pass
        raise


def write_json(path: Path, obj, **dump_kwargs) -> None:
    """Serialize to JSON (indent=2 default) and write atomically."""
    dump_kwargs.setdefault("indent", 2)
    text = json.dumps(obj, **dump_kwargs)
    atomic_write_bytes(Path(path), text.encode("utf-8"))


def write_text(path: Path, text: str) -> None:
    atomic_write_bytes(Path(path), text.encode("utf-8"))


def download_bytes(url: str, cancel: threading.Event | None = None,
                   timeout: float = 120, headers: dict | None = None,
                   progress: Callable[[str], None] | None = None,
                   progress_label: str = "") -> bytes:
    """GET ``url`` in chunks, polling ``cancel`` between chunks."""
    req = urllib.request.Request(
        url, headers={"User-Agent": "BenchMax/1.0", **(headers or {})})
    chunks: list[bytes] = []
    received = 0
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        while True:
            check_cancel(cancel)
            chunk = resp.read(1 << 16)
            if not chunk:
                break
            chunks.append(chunk)
            received += len(chunk)
            if progress is not None and received % (8 << 20) < (1 << 16):
                progress(f"Downloading {progress_label or url}... "
                         f"{received / 1e6:.1f} MB")
    return b"".join(chunks)


def download_text(url: str, cancel: threading.Event | None = None,
                  timeout: float = 120, headers: dict | None = None) -> str:
    return download_bytes(url, cancel=cancel, timeout=timeout,
                          headers=headers).decode("utf-8")


def load_dataset_hf(hf_token: str, *args, **kwargs):
    """``datasets.load_dataset`` with lazy import and token plumbing.

    Raises RuntimeError with the install hint when ``datasets`` is absent —
    the installer pre-checks ``Fetcher.requires`` and reports unsupported
    fetchers before ever calling this, so this is a belt-and-braces path.
    """
    try:
        from datasets import load_dataset
    except ImportError as e:
        raise RuntimeError(
            "the 'datasets' package is required for this fetch but is not "
            "installed in this environment (pip install datasets)") from e
    kwargs.setdefault("token", hf_token or None)
    return load_dataset(*args, **kwargs)
