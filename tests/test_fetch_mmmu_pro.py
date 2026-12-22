"""MMMU-Pro fetch script: staged images + atomic JSON publication.

The script stages images in a temp dir and publishes them only after both
JSON files are safely written. These tests import it with the HuggingFace
dependency stubbed, so the wiring is exercised without network or a token.
"""
import importlib
import json
import sys
import types
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))


@pytest.fixture
def mmmu(tmp_path, monkeypatch):
    """Import scripts/fetch_mmmu_pro.py against a temp data dir, deps stubbed."""
    items = [{
        "id": "test_1", "question": "Q?", "options": ["a", "b"],
        "answer": 0, "subject": "Art",
        "image": {"bytes": b"\x89PNG-fake"},
    }]
    calls = {"n": 0}

    def fake_load_dataset(*args, **kwargs):
        calls["n"] += 1
        return iter(items) if calls["n"] == 1 else iter(())

    fake_datasets = types.ModuleType("datasets")
    fake_datasets.load_dataset = fake_load_dataset
    monkeypatch.setitem(sys.modules, "datasets", fake_datasets)
    fake_hf = types.ModuleType("_hf_token")
    fake_hf.ensure_hf_token = lambda: None
    monkeypatch.setitem(sys.modules, "_hf_token", fake_hf)
    monkeypatch.delitem(sys.modules, "fetch_mmmu_pro", raising=False)

    module = importlib.import_module("fetch_mmmu_pro")
    try:
        data_dir = tmp_path / "data"
        data_dir.mkdir()
        monkeypatch.setattr(module, "DATA_DIR", data_dir)
        monkeypatch.setattr(module, "IMAGE_DIR", data_dir / "mmmu_pro_images")
        monkeypatch.setenv("HF_HUB_DOWNLOAD_TIMEOUT", "600")
        monkeypatch.setenv("HF_HUB_ETAG_TIMEOUT", "600")
        yield module, data_dir, items
    finally:
        sys.modules.pop("fetch_mmmu_pro", None)


def test_publishes_staged_images_after_json(mmmu):
    module, data_dir, items = mmmu
    image_dir = data_dir / "mmmu_pro_images"
    image_dir.mkdir()
    # An image the old JSON references must survive the no-clobber publish.
    (image_dir / "test_1_image_1.png").write_bytes(b"old")
    (data_dir / "mmmu_pro_full.json").write_text('[{"old": true}]', encoding="utf-8")

    count = module.download_mmmu_pro()

    assert count == 1
    full = json.loads((data_dir / "mmmu_pro_full.json").read_text(encoding="utf-8"))
    assert full[0]["task_id"] == "mmmu_pro_0"
    # Stored paths are POSIX-style on every OS (Path() reads them fine on Windows).
    assert full[0]["image_paths"] == ["mmmu_pro_images/test_1_image_1.png"]
    assert json.loads((data_dir / "mmmu_pro_mini.json").read_text(encoding="utf-8")) == full[:1]
    assert (image_dir / "test_1_image_1.png").read_bytes() == b"old"
    assert not list(data_dir.glob(".mmmu_pro_images_*"))  # staging cleaned up


def test_mid_write_failure_keeps_old_json_and_cleans_staging(mmmu, monkeypatch):
    module, data_dir, items = mmmu
    image_dir = data_dir / "mmmu_pro_images"
    image_dir.mkdir()
    (image_dir / "old.png").write_bytes(b"old")
    old_full = data_dir / "mmmu_pro_full.json"
    old_full.write_text('[{"old": true}]', encoding="utf-8")

    real_write = module.atomic_write_json
    calls = {"n": 0}

    def flaky_write(path, data, **kwargs):
        calls["n"] += 1
        if calls["n"] == 1:
            raise OSError("disk full")
        return real_write(path, data, **kwargs)

    monkeypatch.setattr(module, "atomic_write_json", flaky_write)

    with pytest.raises(OSError, match="disk full"):
        module.download_mmmu_pro()

    # Previous JSON and images intact; nothing half-published; no staging left.
    assert old_full.read_text(encoding="utf-8") == '[{"old": true}]'
    assert not (data_dir / "mmmu_pro_mini.json").exists()
    assert sorted(p.name for p in image_dir.iterdir()) == ["old.png"]
    assert not list(data_dir.glob(".mmmu_pro_images_*"))


def test_extract_png_bytes_and_answer_letter(mmmu):
    module, _data_dir, _items = mmmu

    assert module._extract_png_bytes(None) is None
    assert module._extract_png_bytes({"bytes": b"abc"}) == b"abc"
    assert module._extract_png_bytes({"path": "no-bytes"}) is None
    assert module._answer_to_letter(0) == "A"
    assert module._answer_to_letter("c") == "C"
