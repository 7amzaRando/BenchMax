"""Download the LiveCodeBench v6 slice (test6.jsonl) from HuggingFace.

test6.jsonl holds only the 175 problems added in LiveCodeBench v6 (contest
dates 2025-01-04 to 2025-04-06). It is NOT the cumulative release_v6 set of
1,055 problems published between May 2023 and Apr 2025.

Security: the upstream file historically stores test cases as base64(zlib(
pickle(json-bytes))). Unpickling attacker-controlled bytes is RCE, so this
script pins BOTH the dataset revision and the file SHA-256 before decoding and
uses a restricted unpickler that refuses to resolve any global/extension
object. Plain JSON and base64(zlib(JSON)) payloads are preferred and need no
pickle at all.
"""
import base64
import hashlib
import io
import json
import pickle
import sys
import zlib
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent.parent))
sys.path.insert(0, str(Path(__file__).parent))

from _atomic_io import atomic_write_json  # noqa: E402

try:
    import httpx
except ImportError:
    httpx = None

DATA_DIR = Path(__file__).parent.parent / "data"
# Pinned to the HF commit that published test6 (LFS oid == SHA-256 of content).
REVISION = "0fe84c3912ea0c4d4a78037083943e8f0c4dd505"
EXPECTED_SHA256 = "bb4c364f71921c4495a6ad15abe1a927350b720009f4933e2e71f8af0f6fd1f5"
URL = (
    "https://huggingface.co/datasets/livecodebench/code_generation_lite/resolve/"
    f"{REVISION}/test6.jsonl"
)


class _JSONOnlyUnpickler(pickle.Unpickler):
    """Refuse every opcode that resolves a class/function/extension.

    A legacy payload may contain only primitive containers and bytes/str/int/
    etc. carrying a JSON string. Any GLOBAL/STACK_GLOBAL/EXT* lookup raises,
    so a malicious pickle cannot execute code even if the hash ever changes.
    """

    def find_class(self, module, name):
        raise pickle.UnpicklingError(
            "Refusing to unpickle a global object from a dataset payload"
        )


def decode_test_cases(raw):
    """Decode one test-case field without executing arbitrary code."""
    if isinstance(raw, (list, dict)):
        return raw  # already-decoded on-disk data
    try:
        return json.loads(raw)
    except (json.JSONDecodeError, TypeError):
        pass
    try:
        decoded = base64.b64decode(raw.encode("utf-8"), validate=True)
        decompressed = zlib.decompress(decoded)
    except Exception as e:
        raise ValueError(f"Unrecognized test-case encoding: {e}") from e
    try:
        return json.loads(decompressed.decode("utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError):
        pass
    # Legacy path: pickled JSON bytes. Verified by the pinned SHA-256 above and
    # restricted to primitive types by _JSONOnlyUnpickler.
    try:
        stream = io.BytesIO(decompressed)
        obj = _JSONOnlyUnpickler(stream).load()
        if stream.tell() != len(decompressed):
            raise ValueError("trailing bytes after legacy test-case payload")
        if not isinstance(obj, (bytes, bytearray, str)):
            raise ValueError("legacy test-case payload is not a JSON string")
        return json.loads(obj)
    except Exception as e:
        raise ValueError(
            "Unsafe/unsupported legacy test-case payload — regenerate the "
            "dataset with JSON-encoded test cases before retrying "
            f"({e})"
        ) from e


def _download_pinned() -> str:
    """Fetch the pinned file while hashing every byte; reject hash mismatch."""
    digest = hashlib.sha256()
    chunks = bytearray()
    if httpx:
        with httpx.Client(timeout=300.0, follow_redirects=True) as client:
            with client.stream("GET", URL) as resp:
                resp.raise_for_status()
                for chunk in resp.iter_bytes(chunk_size=1 << 20):
                    digest.update(chunk)
                    chunks.extend(chunk)
    else:
        import urllib.request
        with urllib.request.urlopen(URL, timeout=300) as resp:
            while True:
                chunk = resp.read(1 << 20)
                if not chunk:
                    break
                digest.update(chunk)
                chunks.extend(chunk)
    actual = digest.hexdigest()
    if actual != EXPECTED_SHA256:
        raise RuntimeError(
            f"LiveCodeBench dataset SHA-256 mismatch: expected {EXPECTED_SHA256}, "
            f"got {actual}. Refusing to decode unverified data."
        )
    return chunks.decode("utf-8")


def main():
    print("Downloading pinned LiveCodeBench v6 slice (test6.jsonl)...")
    text = _download_pinned()

    problems = []
    for line in text.strip().splitlines():
        if line.strip():
            raw = json.loads(line)
            raw["public_test_cases"] = decode_test_cases(raw.get("public_test_cases", "[]"))
            raw["private_test_cases"] = decode_test_cases(raw.get("private_test_cases", "[]"))
            all_tests = raw["public_test_cases"] + raw["private_test_cases"]
            metadata = {}
            if raw.get("metadata"):
                try:
                    metadata = json.loads(raw["metadata"]) if isinstance(raw["metadata"], str) else raw["metadata"]
                except json.JSONDecodeError:
                    metadata = {}
            raw["input_output"] = json.dumps({
                "inputs": [t["input"] for t in all_tests],
                "outputs": [t["output"] for t in all_tests],
                "fn_name": metadata.get("func_name", None),
            })
            raw["metadata"] = metadata
            problems.append(raw)

    output_path = DATA_DIR / "livecodebench_full.json"
    # Atomic: a killed download must never clobber an existing good dataset.
    atomic_write_json(output_path, problems, indent=2)
    print(f"Wrote {len(problems)} problems to {output_path}")


if __name__ == "__main__":
    main()
