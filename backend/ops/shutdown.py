"""Server shutdown orchestration for ``POST /api/shutdown``.

The route (backend/main.py) authorizes the request via
:func:`backend.auth.authorize_shutdown` and delegates the process teardown
here: flush the SQLite WAL, close pooled connections, optionally stop the
uvicorn reloader parent, then hard-exit. Runs on a daemon thread after a
short delay so the HTTP response is delivered first.
"""

import logging
import os
import sys
import threading
import time

logger = logging.getLogger(__name__)

# Give the HTTP response time to reach the client before the process dies.
_EXIT_DELAY_SEC = 0.6


def _checkpoint_and_dispose() -> None:
    """Flush the WAL and close pooled connections before the hard exit.

    ``os._exit`` skips SQLAlchemy dispose and SQLite's checkpoint, leaving a
    growing ``-wal`` file behind. Best effort only.
    """
    try:
        from sqlalchemy import text

        from backend.database import engine

        with engine.connect() as conn:
            conn.execute(text("PRAGMA wal_checkpoint(TRUNCATE)"))
            conn.commit()
        engine.dispose()
    except Exception:
        pass


def _kill_reloader_parent() -> None:
    """Stop the uvicorn reloader parent when ``--reload`` is active.

    Without reload, ppid is the cmd.exe running run.bat and killing it
    triggers the "Terminate batch job (Y/N)?" prompt.
    """
    if os.environ.get("BENCHMAX_RELOAD") != "1":
        return
    try:
        import signal
        import subprocess

        ppid = os.getppid()
        if sys.platform == "win32":
            subprocess.run(["taskkill", "/PID", str(ppid), "/T", "/F"],
                           capture_output=True, timeout=2)
        else:
            os.kill(ppid, signal.SIGTERM)
    except Exception:
        pass


def _die() -> None:
    time.sleep(_EXIT_DELAY_SEC)
    _checkpoint_and_dispose()
    _kill_reloader_parent()
    os._exit(0)


def schedule_shutdown() -> threading.Thread:
    """Start the daemon thread that tears the process down. Returns it.

    The caller has already authorized the request; this function performs
    no checks of its own.
    """
    thread = threading.Thread(target=_die, daemon=True)
    thread.start()
    return thread
