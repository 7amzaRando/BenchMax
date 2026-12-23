import sys
import os
import traceback
import logging

# Set env so backend.logging_setup uses the requested level (default INFO,
# matching run.bat / logging_setup.py) for .exe builds.
os.environ.setdefault("BENCHMAX_LOG_LEVEL", "INFO")

# Same defaults as run.bat; operators may override either for LAN access.
HOST = (os.environ.get("BENCHMAX_HOST") or "127.0.0.1").strip() or "127.0.0.1"
_port_raw = (os.environ.get("BENCHMAX_PORT") or "8000").strip()
try:
    PORT = int(_port_raw)
except ValueError:
    logging.warning("Invalid BENCHMAX_PORT=%r; falling back to 8000", _port_raw)
    PORT = 8000
LOG_LEVEL = (os.environ.get("BENCHMAX_LOG_LEVEL") or "INFO").upper()

from backend.logging_setup import configure_logging
configure_logging()
# The mounted MCP tools call the REST API; let them find this server when it
# is not on the default host/port (before backend.main imports mcp_server).
os.environ.setdefault("BENCHMAX_HOST", HOST)
os.environ.setdefault("BENCHMAX_PORT", str(PORT))
logging.info("Starting BenchMax...")
logging.info(f"sys.executable: {sys.executable}")
logging.info(f"sys.argv: {sys.argv}")
logging.info(f"sys._MEIPASS: {getattr(sys, '_MEIPASS', 'N/A')}")
logging.info(f"Bind address: {HOST}:{PORT} (log level {LOG_LEVEL})")

try:
    sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
    webbrowser_ok = False
    try:
        import webbrowser
        # A wildcard bind address is not a usable browser destination.
        browser_host = "127.0.0.1" if HOST in ("0.0.0.0", "::", "") else HOST
        webbrowser.open(f"http://{browser_host}:{PORT}/")
        webbrowser_ok = True
    except Exception as e:
        logging.warning(f"Could not open browser: {e}")

    import uvicorn
    from backend.main import app
    logging.info("App imported successfully, starting uvicorn...")
    _uvicorn_level = LOG_LEVEL.lower()
    if _uvicorn_level not in ("critical", "error", "warning", "info", "debug", "trace"):
        logging.warning("Invalid log level %r; using info", LOG_LEVEL)
        _uvicorn_level = "info"
    uvicorn.run(app, host=HOST, port=PORT, log_level=_uvicorn_level)
except Exception:
    traceback.print_exc()
    logging.exception("Fatal startup error")
    print("\nPress Enter to exit...")
    input()
