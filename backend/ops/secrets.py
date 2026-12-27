"""App-owned secret storage helpers: Windows DPAPI wrapping + file hardening.

Extracted from ``backend/ops/datasets.py`` so webhook/provider/token storage
can share them without importing the dataset-install module. Stdlib only.

On Windows, chmod(0o600) is largely ineffective on NTFS, so secrets are wrapped
with DPAPI (CryptProtectData) — the ciphertext is tied to the current
user/machine. Where crypt32 is unavailable (or fails) we fall back to plaintext
and emit a clear WARNING; we never claim protection we don't have. The on-disk
format is backward compatible: a wrapped value carries a magic prefix, any
other value is treated as legacy plaintext. Secret values are never logged —
only exception type names.
"""

import base64
import ctypes
import getpass
import logging
import os
import subprocess
import tempfile
from pathlib import Path

logger = logging.getLogger(__name__)

_DPAPI_PREFIX = "BMDPAPI1:"
_CRYPTPROTECT_UI_FORBIDDEN = 0x1


class _DATA_BLOB(ctypes.Structure):
    _fields_ = [("cbData", ctypes.c_ulong),
                ("pbData", ctypes.POINTER(ctypes.c_char))]


def _crypt32():
    """Return crypt32 on Windows, else None. Guarded; stdlib only."""
    if os.name != "nt":
        return None
    try:
        return ctypes.WinDLL("crypt32", use_last_error=True)
    except Exception:
        return None


def _local_free(ptr) -> None:
    """Free a DPAPI output buffer (LocalFree lives in kernel32, not crypt32)."""
    try:
        ctypes.WinDLL("kernel32", use_last_error=True).LocalFree(ptr)
    except Exception:
        pass


def _dpapi_protect(text: str) -> str | None:
    """Return a DPAPI-wrapped base64 value, or None when unavailable/failed."""
    dll = _crypt32()
    if dll is None:
        return None
    try:
        data = text.encode("utf-8")
        buf = ctypes.create_string_buffer(data)
        src = _DATA_BLOB(len(data), ctypes.cast(buf, ctypes.POINTER(ctypes.c_char)))
        dst = _DATA_BLOB()
        ok = dll.CryptProtectData(ctypes.byref(src), None, None, None, None,
                                  _CRYPTPROTECT_UI_FORBIDDEN, ctypes.byref(dst))
        if not ok:
            raise ctypes.WinError(ctypes.get_last_error())
        try:
            raw = ctypes.string_at(dst.pbData, dst.cbData)
        finally:
            _local_free(dst.pbData)
        return _DPAPI_PREFIX + base64.b64encode(raw).decode("ascii")
    except Exception as e:
        logger.warning("DPAPI protection unavailable (%s); falling back to plaintext at rest",
                       type(e).__name__)
        return None


def _dpapi_unprotect(stored: str) -> str:
    """Unwrap a DPAPI value; '' on failure. Only called for prefixed values."""
    dll = _crypt32()
    if dll is None:
        return ""
    try:
        raw = base64.b64decode(stored[len(_DPAPI_PREFIX):])
        buf = ctypes.create_string_buffer(raw)
        src = _DATA_BLOB(len(raw), ctypes.cast(buf, ctypes.POINTER(ctypes.c_char)))
        dst = _DATA_BLOB()
        ok = dll.CryptUnprotectData(ctypes.byref(src), None, None, None, None,
                                   _CRYPTPROTECT_UI_FORBIDDEN, ctypes.byref(dst))
        if not ok:
            raise ctypes.WinError(ctypes.get_last_error())
        try:
            return ctypes.string_at(dst.pbData, dst.cbData).decode("utf-8")
        finally:
            _local_free(dst.pbData)
    except Exception as e:
        logger.warning("Could not decrypt DPAPI-wrapped secret (%s); value unavailable",
                       type(e).__name__)
        return ""


def _protect_secret(value: str) -> tuple[str, bool]:
    """Return (stored_value, protected). Falls back to plaintext with a WARNING."""
    if not value:
        return value, False
    wrapped = _dpapi_protect(value)
    if wrapped is not None:
        return wrapped, True
    logger.warning(
        "Secret cannot be DPAPI-protected on this platform — writing PLAINTEXT "
        "to an app-owned records/ file; secure the directory manually"
    )
    return value, False


def _read_secret(stored: str) -> str:
    """Read a value written by _protect_secret; legacy plaintext stays readable."""
    if not stored:
        return ""
    if not stored.startswith(_DPAPI_PREFIX):
        return stored
    return _dpapi_unprotect(stored)


def harden_file_acl(path) -> None:
    """Best-effort owner-only file permissions for an app-owned secret file.

    `chmod(0o600)` is largely ineffective on NTFS, so on Windows this also runs
    an icacls grant to the current user only (guarded subprocess, no shell, no
    secret values in args/logs). Never raises: a failure is logged and the file
    is left as-is. Public so auth token/password files can reuse the same ACL
    hardening without going through the secret-storage helpers.
    """
    try:
        os.chmod(path, 0o600)
    except Exception:
        pass
    if os.name == "nt":
        try:
            user = os.environ.get("USERDOMAIN", "") + "\\" + os.environ.get("USERNAME", "")
            if not user.strip("\\"):
                user = getpass.getuser()
            # One argv element, no embedded quotes: icacls parses
            # `DOMAIN\user:(R,W)` itself; `"user":(R,W)` becomes a literal
            # quoted principal that icacls rejects.
            proc = subprocess.run(
                ["icacls", str(path), "/inheritance:r", "/grant:r", f"{user}:(R,W)"],
                capture_output=True, timeout=10, check=False,
            )
            if proc.returncode != 0:
                logger.warning(
                    "icacls could not restrict ACL on %s (exit %s); secure the "
                    "records/ directory manually", path, proc.returncode,
                )
        except Exception:
            logger.warning(
                "Could not restrict Windows ACL on %s; secure the records/ "
                "directory manually", path,
            )


def _harden_secret_file(path, *, protected: bool = True) -> None:
    """Best-effort file-permission restriction on an app-owned secret file.

    Reuses :func:`harden_file_acl` (chmod + Windows icacls). `protected=True`
    means the value itself was wrapped with DPAPI, so plaintext exposure is
    already mitigated and no WARNING is needed. When DPAPI was unavailable the
    caller passes False and we emit a clear WARNING — we never claim protection
    we don't have.
    """
    harden_file_acl(path)
    if not protected:
        logger.warning(
            "Secret file %s stores credentials in PLAINTEXT (DPAPI unavailable "
            "and chmod is ineffective on NTFS — best-effort ACL only; do not "
            "share this directory)", path,
        )


def write_secret_text(path, text: str) -> None:
    """Atomically write an app-owned secret file (sibling .part + fsync + replace).

    A crash or power loss mid-write must never truncate the existing secret to
    zero bytes; readers keep seeing the previous content until the rename.
    """
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    # Unique O_EXCL temp (mkstemp): a fixed ".part" name let a pre-planted
    # symlink redirect the write and made concurrent writers clobber each
    # other. Harden before the rename so the secret never sits at inherited
    # ACLs, even if the caller hardens only after replace.
    fd, tmp_name = tempfile.mkstemp(dir=str(path.parent), prefix=path.name + ".", suffix=".part")
    tmp = Path(tmp_name)
    try:
        with os.fdopen(fd, "w", encoding="utf-8", newline="") as fh:
            fh.write(text)
            fh.flush()
            os.fsync(fh.fileno())
        harden_file_acl(tmp)
        os.replace(tmp, path)
    except BaseException:
        try:
            tmp.unlink(missing_ok=True)
        except OSError:
            pass
        raise


def _migrate_legacy_secret(path, stored: str) -> None:
    """Re-protect a legacy plaintext secret in place on first read.

    Older builds wrote these files unwrapped; wrapping only on the next save
    leaves the plaintext on disk indefinitely. Best effort only: if DPAPI is
    unavailable (or the rewrite fails) we keep the readable plaintext and
    never raise into the caller.
    """
    if not stored or stored.startswith(_DPAPI_PREFIX):
        return
    try:
        wrapped = _dpapi_protect(stored)
        if wrapped is None:
            return
        write_secret_text(path, wrapped)
        _harden_secret_file(path, protected=True)
    except Exception:
        logger.warning("Could not migrate legacy plaintext secret at %s", path,
                       exc_info=True)
