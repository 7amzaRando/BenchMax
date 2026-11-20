"""Fetch GAIA validation attachments (38 files) into data/gaia_attachments/.

GAIA is license-gated: your HuggingFace account must have accepted the terms
at hf.co/datasets/gaia-benchmark/GAIA before the download works. The token is
read from records/.hf_token (set via POST /api/hf-token or the Settings tab) or
the HF_TOKEN env var. Attachments are NOT redistributable — the target
directory is git-ignored; never commit them.
"""
import json
import logging
import sys
from pathlib import Path

from huggingface_hub import hf_hub_download
import httpx  # noqa: F401  (kept for parity with other fetch scripts)

REPO_ROOT = Path(__file__).parents[1]
sys.path.insert(0, str(REPO_ROOT))

from backend.ops.datasets import _load_hf_token  # noqa: E402

logger = logging.getLogger("fetch_gaia_attachments")


def main() -> int:
    token = _load_hf_token()
    if not token:
        print("No HF token found (records/.hf_token or HF_TOKEN env). "
              "Set it via Settings -> Datasets or the /api/hf-token endpoint.")
        return 1

    meta = json.loads((REPO_ROOT / "data" / "gaia_full.json").read_text(encoding="utf-8"))
    wanted = [(s["file_path"], s["file_name"]) for s in meta
              if s.get("file_path") and s.get("file_name")]
    print(f"{len(wanted)} attachments to fetch into data/gaia_attachments/")

    ok, failed = 0, []
    for file_path, file_name in wanted:
        try:
            hf_hub_download(
                repo_id="gaia-benchmark/GAIA",
                repo_type="dataset",
                filename=file_path,
                token=token,
                local_dir=str(REPO_ROOT / "data" / "gaia_attachments"),
            )
            ok += 1
            print(f"  ok  {file_path}")
        except Exception as e:
            msg = str(e).splitlines()[0][:200]
            failed.append((file_path, msg))
            print(f"  FAIL {file_path}: {msg}")

    print(f"\n{ok} fetched, {len(failed)} failed.")
    if failed:
        print("If you see 401/403 errors, accept the GAIA dataset terms with this "
              "account at https://huggingface.co/datasets/gaia-benchmark/GAIA")
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
