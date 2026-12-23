"""Frozen-build data path resolution for benchmark assets.

In a PyInstaller onefile build only the mini datasets are bundled into the
per-launch ``_MEIPASS`` folder; everything installed by the user lives in the
persistent ``ROOT/data`` folder (``%LOCALAPPDATA%\\BenchMax\\data``). These
tests simulate that layout (same monkeypatch pattern as
``test_storage_locations.py``) and pin that MMMU-Pro images, HumanEval+ full
rows, GAIA attachments and the long-context corpus are found there instead of
silently degrading or failing.
"""
import base64
import json
from unittest.mock import MagicMock

import pytest

import backend.paths as paths


@pytest.fixture
def frozen_install(tmp_path, monkeypatch):
    """Simulate a frozen install: bundled _MEIPASS data + persistent ROOT data."""
    root = tmp_path / "appdata"
    exe = tmp_path / "bin"
    meipass = tmp_path / "mei"
    for d in (root / "data", exe / "data", meipass / "data"):
        d.mkdir(parents=True)
    monkeypatch.setattr("sys.frozen", True, raising=False)
    monkeypatch.setattr("sys._MEIPASS", str(meipass), raising=False)
    monkeypatch.setattr("sys.executable", str(exe / "BenchMax.exe"))
    monkeypatch.setattr(paths, "ROOT", root)
    monkeypatch.setattr(paths, "EXE_DIR", exe)
    return meipass, root


# ── MMMU-Pro images ─────────────────────────────────────────────────────────

def test_mmmu_images_found_in_persistent_data(frozen_install):
    _meipass, root = frozen_install
    img = root / "data" / "mmmu_pro_images" / "frozen_img.png"
    img.parent.mkdir(parents=True)
    img.write_bytes(b"persistent-image")

    from backend.benchmarks.mmmu_pro import MMMUProBenchmark

    bench = MMMUProBenchmark(MagicMock(), MagicMock())
    b64s = bench._load_images({"image_paths": ["mmmu_pro_images/frozen_img.png"]})
    assert b64s == [base64.b64encode(b"persistent-image").decode("utf-8")]


def test_mmmu_images_still_found_in_bundled_data(frozen_install):
    meipass, _root = frozen_install
    img = meipass / "data" / "mmmu_pro_images" / "bundled_img.png"
    img.parent.mkdir(parents=True)
    img.write_bytes(b"bundled-image")

    from backend.benchmarks.mmmu_pro import MMMUProBenchmark

    bench = MMMUProBenchmark(MagicMock(), MagicMock())
    b64s = bench._load_images({"image_paths": ["mmmu_pro_images/bundled_img.png"]})
    assert b64s == [base64.b64encode(b"bundled-image").decode("utf-8")]


# ── OSWorld-G screenshots ───────────────────────────────────────────────────

def test_osworld_images_found_in_persistent_data(frozen_install):
    _meipass, root = frozen_install
    img = root / "data" / "osworld_g_images" / "frozen_img.png"
    img.parent.mkdir(parents=True)
    img.write_bytes(b"frozen-image")

    from backend.benchmarks.osworld_g import _find_image

    assert _find_image("osworld_g_images/frozen_img.png") == img


# ── HumanEval+ official dataset ─────────────────────────────────────────────

def test_humaneval_plus_full_dataset_found_in_persistent_data(frozen_install):
    meipass, root = frozen_install
    full = root / "data" / "humaneval_plus_full.json"
    full.write_text("[]", encoding="utf-8")
    mini = meipass / "data" / "humaneval_plus_mini.json"
    mini.write_text("[]", encoding="utf-8")

    from backend.benchmarks import humaneval_plus_grader as grader

    assert grader.dataset_path(quick_test=False) == full
    assert grader.dataset_path(quick_test=True) == mini


# ── GAIA attachments ───────────────────────────────────────────────────────

def test_gaia_attachment_found_in_persistent_data(frozen_install):
    _meipass, root = frozen_install
    rel = "2023/validation/frozen_attachment.png"
    att = root / "data" / "gaia_attachments" / rel
    att.parent.mkdir(parents=True)
    att.write_bytes(b"attachment")

    from backend.benchmarks.gaia import _attachment_for

    found = _attachment_for({"file_name": "frozen_attachment.png", "file_path": rel})
    assert found is not None
    assert found["path"] == str(att)


def test_gaia_attachment_tolerates_layout_drift(frozen_install):
    _meipass, root = frozen_install
    att = root / "data" / "gaia_attachments" / "drifted_attachment.txt"
    att.parent.mkdir(parents=True)
    att.write_text("hello", encoding="utf-8")

    from backend.benchmarks.gaia import _attachment_for

    found = _attachment_for({"file_name": "drifted_attachment.txt",
                             "file_path": "some/other/layout.txt"})
    assert found is not None
    assert found["path"] == str(att)


# ── Long-context corpus (NIAHS + RULER) ────────────────────────────────────

def _write_corpus(path, text):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps({"corpus": text}), encoding="utf-8")


def test_niahs_corpus_prefers_refetched_persistent_copy(frozen_install):
    meipass, root = frozen_install
    _write_corpus(meipass / "data" / "niahs_corpus.json", "bundled")
    _write_corpus(root / "data" / "niahs_corpus.json", "refetched")

    from backend.benchmarks.niahs import NIAHSBenchmark

    NIAHSBenchmark._corpus = None
    try:
        corpus = NIAHSBenchmark(MagicMock(), MagicMock())._load_corpus()
    finally:
        NIAHSBenchmark._corpus = None
    assert corpus == "refetched"


def test_niahs_corpus_falls_back_to_bundled_copy(frozen_install):
    meipass, _root = frozen_install
    _write_corpus(meipass / "data" / "niahs_corpus.json", "bundled")

    from backend.benchmarks.niahs import NIAHSBenchmark

    NIAHSBenchmark._corpus = None
    try:
        corpus = NIAHSBenchmark(MagicMock(), MagicMock())._load_corpus()
    finally:
        NIAHSBenchmark._corpus = None
    assert corpus == "bundled"


def test_ruler_corpus_prefers_refetched_persistent_copy(frozen_install):
    meipass, root = frozen_install
    _write_corpus(meipass / "data" / "niahs_corpus.json", "bundled")
    _write_corpus(root / "data" / "niahs_corpus.json", "refetched")

    from backend.benchmarks import ruler_tasks

    ruler_tasks._CORPUS_CACHE = None
    try:
        corpus = ruler_tasks._load_corpus()
    finally:
        ruler_tasks._CORPUS_CACHE = None
    assert corpus == "refetched"


def test_ruler_corpus_falls_back_to_bundled_copy(frozen_install):
    meipass, _root = frozen_install
    _write_corpus(meipass / "data" / "niahs_corpus.json", "bundled")

    from backend.benchmarks import ruler_tasks

    ruler_tasks._CORPUS_CACHE = None
    try:
        corpus = ruler_tasks._load_corpus()
    finally:
        ruler_tasks._CORPUS_CACHE = None
    assert corpus == "bundled"


def test_corpus_source_checkout_uses_root_data(tmp_path, monkeypatch):
    """Non-frozen behaviour stays the same: ROOT/data is the only data folder."""
    root = tmp_path / "repo"
    _write_corpus(root / "data" / "niahs_corpus.json", "source")
    monkeypatch.delattr("sys.frozen", raising=False)
    monkeypatch.setattr(paths, "ROOT", root)
    monkeypatch.setattr(paths, "EXE_DIR", None)

    from backend.benchmarks.niahs import NIAHSBenchmark

    NIAHSBenchmark._corpus = None
    try:
        corpus = NIAHSBenchmark(MagicMock(), MagicMock())._load_corpus()
    finally:
        NIAHSBenchmark._corpus = None
    assert corpus == "source"
