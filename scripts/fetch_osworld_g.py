"""Download OSWorld-G GUI grounding data from Hugging Face (MMInstruction/OSWorld-G).

Writes data/osworld_g_full.json (510 samples), data/osworld_g_mini.json
(5 samples, one per primary GUI type when possible) and one PNG per unique
screenshot under data/osworld_g_images/<sha256-16>.png. Rows that share a
screenshot share the file; stale PNGs from older runs are removed.

The public mirror has 510 of the official 564 samples: the 54 "refusal"
samples are excluded upstream, so only positive grounding samples are kept.
For box_type "bbox", box_coordinates is [x, y, w, h] while mimo_bbox is the
same region as [x1, y1, x2, y2]; observed "polygon" rows are a flat
[x1, y1, x2, y2] already equal to mimo_bbox.
"""
import hashlib
import io
import json
import sys
from pathlib import Path

REPO_ROOT = Path(__file__).parents[1]
DATA_DIR = REPO_ROOT / "data"
IMAGE_DIR = DATA_DIR / "osworld_g_images"

SOURCE = "MMInstruction/OSWorld-G"
EXPECTED = 510
MINI_COUNT = 5

try:
    from datasets import load_dataset
except ImportError:
    # Never install packages into the running interpreter: that mutates the
    # user's venv mid-run and can break the rest of the app. Tell them instead.
    raise SystemExit(
        "ERROR: the 'datasets' package is required for this fetch script.\n"
        "Install it in the BenchMax venv, then re-run:\n"
        "  .venv\\Scripts\\python -m pip install datasets"
    )

sys.path.insert(0, str(Path(__file__).parent))
from _atomic_io import atomic_write_bytes, atomic_write_json  # noqa: E402


def _encode_png(image) -> bytes:
    buf = io.BytesIO()
    image.save(buf, format="PNG")
    return buf.getvalue()


def _check_bbox(box, image_size, label: str) -> None:
    """Require a [x1, y1, x2, y2] box with positive area inside the image."""
    width, height = image_size
    if not isinstance(box, list) or len(box) != 4:
        raise SystemExit(f"{label}: expected 4 box numbers, got {box!r}")
    x1, y1, x2, y2 = (float(v) for v in box)
    if not (0 <= x1 < x2 <= width and 0 <= y1 < y2 <= height):
        raise SystemExit(f"{label}: box {box!r} is not inside {width}x{height}")


def _pick_mini(samples: list) -> list:
    """Greedily take the first sample of each distinct primary GUI type."""
    mini, seen = [], set()
    for sample in samples:
        primary = sample["gui_types"][0]
        if primary in seen:
            continue
        seen.add(primary)
        mini.append(sample)
        if len(mini) == MINI_COUNT:
            return mini
    # Fewer distinct primary types than wanted: fill with the next samples.
    picked = {s["task_id"] for s in mini}
    for sample in samples:
        if len(mini) == MINI_COUNT:
            break
        if sample["task_id"] not in picked:
            mini.append(sample)
    return mini


def _validate(samples: list, image_dir: Path) -> None:
    from PIL import Image

    if len(samples) != EXPECTED:
        raise SystemExit(f"Unexpected sample count: {len(samples)} (expected {EXPECTED})")
    seen_ids = set()
    for sample in samples:
        label = sample["task_id"]
        if sample["id"] in seen_ids:
            raise SystemExit(f"{label}: duplicate id")
        seen_ids.add(sample["id"])
        if not sample["instruction"].strip():
            raise SystemExit(f"{label}: empty instruction")
        if not sample["gui_types"]:
            raise SystemExit(f"{label}: empty gui_types")
        _check_bbox(sample["mimo_bbox"], sample["image_size"], label)
        image_file = image_dir / Path(sample["image_path"]).name
        with Image.open(image_file) as image:
            if list(image.size) != sample["image_size"]:
                raise SystemExit(
                    f"{label}: saved image is {image.size}, expected {sample['image_size']}"
                )


def download_osworld_g():
    print(f"Downloading OSWorld-G from {SOURCE}...")
    dataset = load_dataset(SOURCE, split="test")
    if len(dataset) != EXPECTED:
        raise SystemExit(f"Unexpected row count: {len(dataset)} (expected {EXPECTED})")

    IMAGE_DIR.mkdir(parents=True, exist_ok=True)
    samples, image_names = [], {}  # hash16 filename -> full sha256
    for index, row in enumerate(dataset):
        sample_id = str(row["id"])

        png = _encode_png(row["image"])
        digest = hashlib.sha256(png).hexdigest()
        image_name = f"{digest[:16]}.png"
        known = image_names.get(image_name)
        if known is None:
            image_names[image_name] = digest
            atomic_write_bytes(IMAGE_DIR / image_name, png)
        elif known != digest:
            raise SystemExit(f"SHA-256 prefix collision for {image_name}: {known} vs {digest}")

        image_size = [int(v) for v in row["image_size"]]

        if not str(row["instruction"]).strip():
            raise SystemExit(f"osworld-g/{sample_id}: empty instruction")
        gui_types = [str(t) for t in row["GUI_types"]]
        if not gui_types:
            raise SystemExit(f"osworld-g/{sample_id}: empty GUI_types")

        samples.append({
            "task_id": f"osworld-g/{sample_id}",
            "id": sample_id,
            "instruction": row["instruction"],
            "image_path": f"osworld_g_images/{image_name}",
            "image_size": image_size,
            "box_type": row["box_type"],
            "box_coordinates": [float(v) for v in row["box_coordinates"]],
            "mimo_bbox": [float(v) for v in row["mimo_bbox"]],
            "gui_types": gui_types,
        })
        if (index + 1) % 50 == 0:
            print(f"  saved {index + 1}/{len(dataset)} rows ({len(image_names)} unique images)")

    # Drop PNGs from earlier runs that no longer correspond to a screenshot.
    for path in IMAGE_DIR.glob("*.png"):
        if path.name not in image_names:
            path.unlink()
    print(f"  {len(image_names)} unique images kept in {IMAGE_DIR}")

    _validate(samples, IMAGE_DIR)

    full_path = DATA_DIR / "osworld_g_full.json"
    atomic_write_json(full_path, samples, indent=2, ensure_ascii=False)
    print(f"Saved {len(samples)} samples to {full_path}")

    mini = _pick_mini(samples)
    mini_path = DATA_DIR / "osworld_g_mini.json"
    atomic_write_json(mini_path, mini, indent=2, ensure_ascii=False)
    print(f"Updated {mini_path} with {len(mini)} samples")


if __name__ == "__main__":
    download_osworld_g()
    count = len(json.loads((DATA_DIR / "osworld_g_full.json").read_text(encoding="utf-8")))
    print(f"Done. Dataset has {count} samples.")
