"""Dataset installer timeout/validation, atomic fetch writes, secret migration.

Covers the storage audit fixes: the fetch-script timeout is generous and
configurable, a fetch script's exit 0 is validated before "installed
successfully", fetch writes are atomic, legacy plaintext secrets are
re-protected on first read, and the Windows ACL grant is passed correctly.
No network: subprocess and the HF/DPAPI boundaries are stubbed.
"""
import asyncio
import json
import subprocess
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))

import _atomic_io  # noqa: E402
from backend.ops import dataset_install as ds  # noqa: E402
from backend.ops import secrets as secret_store  # noqa: E402
from backend.ops import webhooks as wh  # noqa: E402


# ── atomic writes ────────────────────────────────────────────────────────────

def test_atomic_write_json_replaces_existing(tmp_path):
    target = tmp_path / "data.json"
    target.write_text('{"old": true}', encoding="utf-8")

    _atomic_io.atomic_write_json(target, [1, 2, 3], indent=2)

    assert json.loads(target.read_text(encoding="utf-8")) == [1, 2, 3]
    assert not list(tmp_path.glob("*.tmp"))  # no scratch file left behind


def test_atomic_write_failure_keeps_original_and_cleans_up(tmp_path):
    target = tmp_path / "data.json"
    target.write_text('{"old": true}', encoding="utf-8")

    with pytest.raises(TypeError):
        _atomic_io.atomic_write_json(target, {"bad": object()})

    assert json.loads(target.read_text(encoding="utf-8")) == {"old": True}
    assert not list(tmp_path.glob("*.tmp"))


# ── install_dataset: staging + atomic replace (BM-AUD-020b) ─────────────────
#
# The installer no longer shells out to fetch scripts: it runs the registered
# in-process fetcher into a staging tree, validates the staged outputs, then
# atomically replaces the final files. These tests pin that a failed,
# invalid, missing or timed-out install leaves the previous dataset
# byte-identical.

from backend.datasets_fetch.common import check_cancel  # noqa: E402


class _FakeFetcher:
    def __init__(self, behavior):
        self.behavior = behavior
        self.outputs = ("data/fake_full.json", "data/fake_mini.json")

    def fetch(self, target_dir, hf_token, progress, cancel):
        self.behavior(target_dir, progress, cancel)


@pytest.fixture
def install_env(tmp_path, monkeypatch):
    """Point the installer at a temp tree with a fake registered fetcher."""
    data_file = tmp_path / "data" / "fake_full.json"
    mini_file = tmp_path / "data" / "fake_mini.json"
    data_file.parent.mkdir()
    data_file.write_text('[{"previous": true}]', encoding="utf-8")
    mini_file.write_text('[{"previous_mini": true}]', encoding="utf-8")

    monkeypatch.setattr(ds, "HF_TOKEN_FILE", tmp_path / ".hf_token")
    monkeypatch.setattr(ds, "_staging_root", lambda: tmp_path / ".staging")
    monkeypatch.setattr(ds, "_install_root", lambda: tmp_path)
    monkeypatch.setattr(
        ds, "DATASETS",
        {"FakeBench": ("data/fake_full.json", "scripts/fetch_fake.py")},
    )
    monkeypatch.setattr(ds, "_dataset_scan_cache", None)
    return data_file


def _use_fetcher(monkeypatch, behavior):
    monkeypatch.setattr(ds, "_fetcher_for",
                        lambda name: _FakeFetcher(behavior))


def _write_outputs(target_dir, full='[{"new": true}]', mini='[{"m": 1}]'):
    (target_dir / "data").mkdir(parents=True, exist_ok=True)
    if full is not None:
        (target_dir / "data" / "fake_full.json").write_text(full, encoding="utf-8")
    if mini is not None:
        (target_dir / "data" / "fake_mini.json").write_text(mini, encoding="utf-8")


def test_install_success_replaces_atomically(install_env, monkeypatch):
    monkeypatch.setenv("BENCHMAX_DATASET_FETCH_TIMEOUT", "4321")
    _use_fetcher(monkeypatch, lambda td, p, c: _write_outputs(td))

    msg = asyncio.run(ds.install_dataset("FakeBench"))

    assert "installed successfully" in msg
    assert json.loads(install_env.read_text(encoding="utf-8")) == [{"new": True}]
    assert json.loads((install_env.parent / "fake_mini.json").read_text(encoding="utf-8")) == [{"m": 1}]
    assert not list((install_env.parents[1] / ".staging").glob("*"))


def test_install_timeout_reports_interruption_and_keeps_old(install_env, monkeypatch):
    monkeypatch.setenv("BENCHMAX_DATASET_FETCH_TIMEOUT", "1")

    def slow(target_dir, progress, cancel):
        # cooperative fetcher: polls cancel between chunks, like the real ones
        for _ in range(100):
            check_cancel(cancel)
            cancel.wait(0.1)

    _use_fetcher(monkeypatch, slow)

    msg = asyncio.run(ds.install_dataset("FakeBench"))

    assert "timed out" in msg
    assert install_env.read_text(encoding="utf-8") == '[{"previous": true}]'


def test_install_rejects_invalid_json_and_keeps_old(install_env, monkeypatch):
    _use_fetcher(monkeypatch,
                 lambda td, p, c: _write_outputs(td, full='[{"truncated": '))

    msg = asyncio.run(ds.install_dataset("FakeBench"))

    assert "invalid" in msg
    assert "installed successfully" not in msg
    assert install_env.read_text(encoding="utf-8") == '[{"previous": true}]'


def test_install_reports_missing_expected_file_and_keeps_old(install_env, monkeypatch):
    _use_fetcher(monkeypatch, lambda td, p, c: _write_outputs(td, full=None))

    msg = asyncio.run(ds.install_dataset("FakeBench"))

    assert "not written" in msg
    assert "installed successfully" not in msg
    assert install_env.read_text(encoding="utf-8") == '[{"previous": true}]'


def test_install_fetch_failure_keeps_old(install_env, monkeypatch):
    def boom(target_dir, progress, cancel):
        _write_outputs(target_dir)
        raise RuntimeError("network exploded")

    _use_fetcher(monkeypatch, boom)

    msg = asyncio.run(ds.install_dataset("FakeBench"))

    assert "failed" in msg.lower() or "exploded" in msg
    assert install_env.read_text(encoding="utf-8") == '[{"previous": true}]'


# ── legacy plaintext secrets migrate on read ────────────────────────────────

def _dpapi_available() -> bool:
    from backend.ops.secrets import _dpapi_protect
    return _dpapi_protect("probe") is not None


def test_legacy_hf_token_migrated_on_read(tmp_path, monkeypatch):
    f = tmp_path / ".hf_token"
    f.write_text("legacy_token_abc", encoding="utf-8")
    monkeypatch.setattr(ds, "HF_TOKEN_FILE", f)
    monkeypatch.setattr(ds, "_harden_secret_file", lambda *a, **k: None)

    assert ds._load_hf_token() == "legacy_token_abc"

    if _dpapi_available():
        from backend.ops.secrets import _DPAPI_PREFIX
        stored = f.read_text(encoding="utf-8")
        assert stored.startswith(_DPAPI_PREFIX)
        assert "legacy_token_abc" not in stored


def test_legacy_webhook_urls_migrated_on_read(tmp_path, monkeypatch):
    f = tmp_path / ".webhooks.json"
    wh._reset_for_tests(f)
    monkeypatch.setattr(wh, "_harden_secret_file", lambda *a, **k: None)
    try:
        url = "https://agent.example.com/hook?token=abc"
        f.write_text(json.dumps([{"id": "x", "url": url, "created_at": 1}]),
                     encoding="utf-8")

        assert wh._load()[0]["url"] == url

        if _dpapi_available():
            from backend.ops.secrets import _DPAPI_PREFIX
            stored = json.loads(f.read_text(encoding="utf-8"))
            assert stored[0]["url"].startswith(_DPAPI_PREFIX)
            assert url not in f.read_text(encoding="utf-8")
    finally:
        wh._reset_for_tests(None)


# ── Windows ACL grant argument ──────────────────────────────────────────────

class _Proc:
    returncode = 0


@pytest.mark.parametrize("module", [secret_store])
def test_icacls_grant_is_unquoted(module, tmp_path, monkeypatch):
    if module.os.name != "nt":
        pytest.skip("icacls is Windows-only")
    seen = {}

    def fake_run(args, **kwargs):
        seen["args"] = args
        return _Proc()

    monkeypatch.setattr(module.subprocess, "run", fake_run)
    secret = tmp_path / "secret"
    secret.write_text("x", encoding="utf-8")

    module._harden_secret_file(secret, protected=True)

    grant = seen["args"][seen["args"].index("/grant:r") + 1]
    assert not grant.startswith('"')
    assert grant.endswith(":(R,W)")


def test_write_secret_text_atomic_on_failure(tmp_path, monkeypatch):
    import os

    target = tmp_path / "token.txt"
    target.write_text("original_secret", encoding="utf-8")

    # Simulate a crash mid-write: the .part is cleaned up and the original kept.
    import backend.ops.secrets as secrets

    def _fake_replace(src, dst):
        raise OSError("boom")

    monkeypatch.setattr(os, "replace", _fake_replace)
    with pytest.raises(OSError, match="boom"):
        secrets.write_secret_text(target, "new_secret")
    assert target.read_text(encoding="utf-8") == "original_secret"
    assert not (tmp_path / "token.txt.part").exists()


def test_write_secret_text_publishes_successfully(tmp_path):
    target = tmp_path / "token.txt"
    target.write_text("old", encoding="utf-8")
    import backend.ops.secrets as secrets
    secrets.write_secret_text(target, "new_secret")
    assert target.read_text(encoding="utf-8") == "new_secret"
