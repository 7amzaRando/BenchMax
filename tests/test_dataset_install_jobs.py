"""Dataset install jobs (BM-AUD-020b): progress, cancel, serialization,
atomic replace guarantees, and the readiness gate while a job is active.

Uses fake in-process fetchers registered in backend.datasets_fetch.FETCHERS;
no network, no subprocess.
"""
import json
import time

import pytest

from backend.datasets_fetch import Fetcher, FETCHERS, ensure_loaded
from backend.datasets_fetch.common import check_cancel
from backend.ops import dataset_install as ds
from backend.ops.state import clear_install_jobs, install_job_get


def _wait_terminal(job_id, timeout=20):
    deadline = time.time() + timeout
    while time.time() < deadline:
        job = install_job_get(job_id)
        if job and job["status"] not in ("queued", "running"):
            return job
        time.sleep(0.05)
    raise AssertionError(f"job {job_id} did not finish: {install_job_get(job_id)}")


@pytest.fixture
def job_env(tmp_path, monkeypatch):
    ensure_loaded()
    clear_install_jobs()
    (tmp_path / "data").mkdir()

    def register(name, behavior, outputs=None):
        def fetch(target_dir, hf_token, progress, cancel):
            behavior(target_dir, progress, cancel)

        monkeypatch.setitem(FETCHERS, name, Fetcher(
            name=name, fetch=fetch, requires=(),
            outputs=outputs or (f"data/{name.lower()}_full.json",),
            script="scripts/fetch_fake.py"))
        monkeypatch.setitem(ds.DATASETS, name,
                            (f"data/{name.lower()}_full.json", "scripts/fetch_fake.py"))

    monkeypatch.setattr(ds, "_staging_root", lambda: tmp_path / ".staging")
    monkeypatch.setattr(ds, "_install_root", lambda: tmp_path)
    monkeypatch.setattr(ds, "HF_TOKEN_FILE", tmp_path / ".hf_token")
    yield tmp_path, register
    clear_install_jobs()


def _write(target_dir, name, rows):
    path = target_dir / "data" / f"{name.lower()}_full.json"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(rows), encoding="utf-8")


def test_job_completes_and_replaces(job_env):
    tmp_path, register = job_env
    final = tmp_path / "data" / "fakebench_full.json"
    final.write_text('[{"old": true}]', encoding="utf-8")

    def behavior(td, progress, cancel):
        progress("halfway there")
        _write(td, "FakeBench", [{"new": True}])

    register("FakeBench", behavior)
    job = ds.start_install_job("FakeBench")
    done = _wait_terminal(job["job_id"])

    assert done["status"] == "completed"
    assert done["items"] == [{"benchmark": "FakeBench", "status": "installed",
                              "message": "FakeBench installed successfully."}]
    assert json.loads(final.read_text(encoding="utf-8")) == [{"new": True}]
    status = ds.get_install_status()
    assert status["active"] is None
    assert status["jobs"][0]["job_id"] == job["job_id"]


def test_job_failure_keeps_old_dataset_and_reports_error(job_env):
    tmp_path, register = job_env
    final = tmp_path / "data" / "fakebench_full.json"
    final.write_text('[{"old": true}]', encoding="utf-8")

    def behavior(td, progress, cancel):
        _write(td, "FakeBench", [{"partial": True}])
        raise RuntimeError("boom mid-download")

    register("FakeBench", behavior)
    job = ds.start_install_job("FakeBench")
    done = _wait_terminal(job["job_id"])

    assert done["status"] == "failed"
    assert "boom" in done["items"][0]["message"]
    assert final.read_text(encoding="utf-8") == '[{"old": true}]'
    assert not list((tmp_path / ".staging").glob("*"))


def test_job_cancel_discards_staging_and_keeps_old(job_env):
    tmp_path, register = job_env
    final = tmp_path / "data" / "fakebench_full.json"
    final.write_text('[{"old": true}]', encoding="utf-8")

    def behavior(td, progress, cancel):
        _write(td, "FakeBench", [{"partial": True}])
        while True:
            check_cancel(cancel)
            cancel.wait(0.05)

    register("FakeBench", behavior)
    job = ds.start_install_job("FakeBench")
    time.sleep(0.3)
    ds.cancel_install_job(job["job_id"])
    done = _wait_terminal(job["job_id"])

    assert done["status"] == "cancelled"
    assert final.read_text(encoding="utf-8") == '[{"old": true}]'
    assert not list((tmp_path / ".staging").glob("*"))


def test_second_job_rejected_while_active(job_env):
    tmp_path, register = job_env

    def behavior(td, progress, cancel):
        while True:
            check_cancel(cancel)
            cancel.wait(0.05)

    register("FakeBench", behavior)
    register("OtherBench", behavior)
    job = ds.start_install_job("FakeBench")
    try:
        with pytest.raises(Exception) as excinfo:
            ds.start_install_job("OtherBench")
        assert "already in progress" in str(excinfo.value)
    finally:
        ds.cancel_install_job(job["job_id"])
        _wait_terminal(job["job_id"])


def test_install_all_skips_installed_and_runs_sequentially(job_env, monkeypatch):
    tmp_path, register = job_env
    order = []

    def make(name):
        def behavior(td, progress, cancel):
            order.append(name)
            _write(td, name, [{"ok": name}])
        return behavior

    register("FakeBench", make("FakeBench"))
    register("OtherBench", make("OtherBench"))
    register("PresentBench", make("PresentBench"))
    (tmp_path / "data" / "presentbench_full.json").write_text("[]", encoding="utf-8")
    # install-all iterates BENCH_NAMES; limit the world to our fakes + present
    monkeypatch.setattr(ds, "BENCH_NAMES",
                        ["FakeBench", "OtherBench", "PresentBench"])
    monkeypatch.setattr(ds, "_dataset_installed",
                        lambda n: n == "PresentBench")

    job = ds.start_install_all_job()
    done = _wait_terminal(job["job_id"])

    assert done["status"] == "completed"
    assert order == ["FakeBench", "OtherBench"]  # sequential, present skipped
    assert [i["benchmark"] for i in done["items"]] == ["FakeBench", "OtherBench"]


def test_readiness_reports_not_ready_while_installing(job_env):
    tmp_path, register = job_env
    started_evt = None

    def behavior(td, progress, cancel):
        while True:
            check_cancel(cancel)
            cancel.wait(0.05)

    register("FakeBench", behavior)
    job = ds.start_install_job("FakeBench")
    try:
        from backend.ops.datasets import check_benchmark_readiness
        issues = check_benchmark_readiness("FakeBench")
        assert any("in progress" in i["message"] for i in issues), issues
    finally:
        ds.cancel_install_job(job["job_id"])
        _wait_terminal(job["job_id"])


def test_cancel_unknown_job_raises(job_env):
    with pytest.raises(Exception) as excinfo:
        ds.cancel_install_job("nope123")
    assert "not found" in str(excinfo.value)


def test_sweep_stale_staging(job_env):
    tmp_path, _register = job_env
    stale = tmp_path / ".staging" / "leftover-job"
    stale.mkdir(parents=True)
    (stale / "x.json").write_text("[]", encoding="utf-8")
    assert ds.sweep_stale_staging() == 1
    assert not stale.exists()
