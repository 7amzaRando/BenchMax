#!/usr/bin/env python3
"""Launch BenchMax from the repo root (serves frontend/dist on :8000)."""
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
WIN = sys.platform.startswith("win")
UVICORN = ROOT / ".venv" / ("Scripts" if WIN else "bin") / ("uvicorn.exe" if WIN else "uvicorn")

print("=" * 50)
print("  BenchMax — Local LLM Benchmarking Suite")
print("  http://localhost:8000")
print("=" * 50)
print()

if not UVICORN.exists():
    print(f"ERROR: {UVICORN} not found — create the venv and install backend/requirements.txt first.", file=sys.stderr)
    sys.exit(1)

cmd = [str(UVICORN), "backend.main:app", "--host", "127.0.0.1", "--port", "8000"]
subprocess.run(cmd, cwd=str(ROOT))
