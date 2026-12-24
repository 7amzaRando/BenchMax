"""MMMU-Pro fetcher (backend.datasets_fetch.mmmu_pro, formerly the
scripts/fetch_mmmu_pro.py script): image handling + JSON publication.

The fetcher writes into the installer's staging tree (target_dir), so a
mid-write failure leaves the previously installed dataset untouched — that
staging/atomic-replace contract is what these tests pin, with the
HuggingFace dependency stubbed (no network or token).
"""
import importlib
import json
import sys
import threading
import types
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))


@pytest.fixture
def mmmu(tmp_path, monkeypatch):
    """Import the fetcher with datasets stubbed; target mirrors repo ROOT."""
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

    module = importlib.import_module("backend.datasets_fetch.mmmu_pro")
    data_dir = tmp_path / "data"
    data_dir.mkdir()
    monkeypatch.setenv("HF_HUB_DOWNLOAD_TIMEOUT", "600")
    monkeypatch.setenv("HF_HUB_ETAG_TIMEOUT", "600")
    yield module, tmp_path, data_dir, items


def _run(module, target_dir):
    module.fetch(target_dir, "", lambda msg: None, threading.Event())


def test_publishes_images_and_json(mmmu):
    module, target_dir, data_dir, items = mmmu
    image_dir = data_dir / "mmmu_pro_images"
    image_dir.mkdir()
    # An image already present in the target tree must survive (no-clobber).
    (image_dir / "test_1_image_1.png").write_bytes(b"old")

    _run(module, target_dir)

    full = json.loads((data_dir / "mmmu_pro_full.json").read_text(encoding="utf-8"))
    assert full[0]["task_id"] == "mmmu_pro_0"
    # Stored paths are POSIX-style on every OS (Path() reads them fine on Windows).
    assert full[0]["image_paths"] == ["mmmu_pro_images/test_1_image_1.png"]
    assert json.loads((data_dir / "mmmu_pro_mini.json").read_text(encoding="utf-8")) == full[:1]
    assert (image_dir / "test_1_image_1.png").read_bytes() == b"old"
    assert not list(data_dir.glob(".mmmu_pro_images_*"))  # no stray staging dirs


def test_mid_write_failure_leaves_installed_dataset_untouched(mmmu, monkeypatch, tmp_path):
    module, _target_dir, data_dir, _items = mmmu
    image_dir = data_dir / "mmmu_pro_images"
    image_dir.mkdir()
    (image_dir / "old.png").write_bytes(b"old")
    old_full = data_dir / "mmmu_pro_full.json"
    old_full.write_text('[{"old": true}]', encoding="utf-8")

    # The installer points the fetcher at a staging tree; a failure there
    # must never reach the installed dataset.
    staging = tmp_path / "staging"
    staging.mkdir()

    real_write = module.common.write_json
    calls = {"n": 0}

    def flaky_write(path, data, **kwargs):
        calls["n"] += 1
        if calls["n"] == 1:
            raise OSError("disk full")
        return real_write(path, data, **kwargs)

    monkeypatch.setattr(module.common, "write_json", flaky_write)

    with pytest.raises(OSError, match="disk full"):
        _run(module, staging)

    # Previous JSON and images intact; nothing half-published.
    assert old_full.read_text(encoding="utf-8") == '[{"old": true}]'
    assert not (data_dir / "mmmu_pro_mini.json").exists()
    assert sorted(p.name for p in image_dir.iterdir()) == ["old.png"]
    assert not list(data_dir.glob(".mmmu_pro_images_*"))


def test_extract_png_bytes_and_answer_letter(mmmu):
    module, _target_dir, _data_dir, _items = mmmu

    assert module._extract_png_bytes(None) is None
    assert module._extract_png_bytes({"bytes": b"abc"}) == b"abc"
    assert module._extract_png_bytes({"path": "no-bytes"}) is None
    assert module._answer_to_letter(0) == "A"
    assert module._answer_to_letter("c") == "C"
