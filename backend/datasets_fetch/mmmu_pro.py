"""Download MMMU-Pro questions AND images from Hugging Face (streaming, timeout-aware).

Writes:
  data/mmmu_pro_full.json    — 1,200 samples, each with "image_paths" (relative paths)
  data/mmmu_pro_mini.json    — first 5 samples
  data/mmmu_pro_images/*.png — one PNG per image, referenced by image_paths

The benchmark (backend/benchmarks/mmmu_pro.py) resolves image_paths against the
data/ dir, so paths are stored relative to data/, e.g. "mmmu_pro_images/test_Art_1_image_1.png".
"""

from __future__ import annotations

import os
import threading
from io import BytesIO
from pathlib import Path
from typing import Callable

from backend.datasets_fetch import common

TOTAL_TARGET = 1200  # documented MMMU-Pro "standard (10 options)" size


def _extract_png_bytes(image) -> bytes:
    """Return PNG bytes from an HF image field (dict{bytes,path} | PIL.Image | bytes)."""
    if image is None:
        return None
    if isinstance(image, dict):
        b = image.get("bytes")
        if b is not None:
            return bytes(b)
        return None
    if isinstance(image, (bytes, bytearray)):
        return bytes(image)
    # PIL Image (or anything with a save() method)
    try:
        buf = BytesIO()
        image.save(buf, format="PNG")
        return buf.getvalue()
    except Exception:
        return None


def _answer_to_letter(answer) -> str:
    if isinstance(answer, (int, float)):
        return chr(65 + int(answer))
    if isinstance(answer, str) and answer.upper() in "ABCDEFGHIJ":
        return answer.upper()
    return str(answer) if answer else ""


def fetch(target_dir: Path, hf_token: str, progress: Callable[[str], None],
          cancel: threading.Event) -> None:
    progress("Downloading MMMU-Pro (standard 10 options, streaming)...")
    os.environ["HF_HUB_DOWNLOAD_TIMEOUT"] = "600"
    os.environ["HF_HUB_ETAG_TIMEOUT"] = "600"

    # target_dir/data/mmmu_pro_images/ IS the staging area (the installer
    # stages everything under target_dir), so PNGs are written directly here.
    image_dir = common.out(target_dir, "data/mmmu_pro_images")
    image_dir.mkdir(parents=True, exist_ok=True)

    samples = []
    processed = 0
    # Test split is the documented 1,200; validation is fetched as a bonus until the
    # total target is reached (matches the on-disk dataset which mixes test_/validation_ ids).
    for split in ["test", "validation"]:
        if len(samples) >= TOTAL_TARGET:
            break
        common.check_cancel(cancel)
        try:
            ds = common.load_dataset_hf(
                hf_token, "MMMU/MMMU_Pro", "standard (10 options)",
                split=split, streaming=True,
            )
        except common.FetchCancelled:
            raise
        except Exception as e:
            progress(f"  SKIP split {split}: {e}")
            continue

        for item in ds:
            common.check_cancel(cancel)
            processed += 1
            if len(samples) >= TOTAL_TARGET:
                break
            question = item.get("question", "")
            options_raw = item.get("options", [])
            options = [str(o) for o in options_raw]
            if not question.strip() and not options:
                continue

            item_id = str(item.get("id") or f"{split}_unknown_{len(samples)}")
            subject = item.get("subject", "unknown")

            # Save every image and record its relative path
            raw_images = item.get("image")
            image_list = raw_images if isinstance(raw_images, (list, tuple)) else [raw_images]
            image_paths = []
            for idx, img in enumerate(image_list, start=1):
                png = _extract_png_bytes(img)
                if png is None:
                    continue
                rel_name = f"mmmu_pro_images/{item_id}_image_{idx}.png"
                img_path = image_dir / f"{item_id}_image_{idx}.png"
                if not img_path.exists():  # do not clobber already-downloaded images
                    common.atomic_write_bytes(img_path, png)
                # Store POSIX-style relative paths on every OS: Path() accepts
                # forward slashes on Windows too, backslashes break Linux.
                image_paths.append(rel_name)

            samples.append({
                "task_id": f"mmmu_pro_{len(samples)}",
                "id": item_id,
                "question": question,
                "options": options,
                "answer": _answer_to_letter(item.get("answer", "")),
                "subject": subject,
                "image_paths": image_paths,
            })
            if len(samples) % 200 == 0:
                progress(f"  Processed {len(samples)} samples (from {processed} total)...")

    progress(f"Loaded {len(samples)} samples (processed {processed} total)")

    full_path = common.out(target_dir, "data/mmmu_pro_full.json")
    common.write_json(full_path, samples, indent=2, ensure_ascii=False)
    progress(f"Saved {len(samples)} samples to {full_path}")

    mini_path = common.out(target_dir, "data/mmmu_pro_mini.json")
    common.write_json(mini_path, samples[:5], indent=2, ensure_ascii=False)
    progress(f"Saved 5 samples to {mini_path}")

    png_count = len(list(image_dir.glob("*.png")))
    progress(f"Image dir has {png_count} PNGs in {image_dir}")
