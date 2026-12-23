"""Direct unit tests for backend/logging_setup.py formatters and configuration."""
import json
import logging
import logging.handlers

from backend import logging_setup as ls


def _record(msg="hello", level=logging.INFO, extra=None, exc=None):
    record = logging.LogRecord(
        name="test.logger", level=level, pathname=__file__, lineno=1,
        msg=msg, args=(), exc_info=exc,
    )
    for key, value in (extra or {}).items():
        setattr(record, key, value)
    return record


def _exc_info():
    try:
        raise ValueError("kaboom")
    except ValueError:
        import sys
        return sys.exc_info()


class TestJsonFormatter:
    def test_base_fields(self):
        entry = json.loads(ls._JsonFormatter().format(_record()))
        assert entry["level"] == "INFO"
        assert entry["logger"] == "test.logger"
        assert entry["msg"] == "hello"
        assert "ts" in entry

    def test_extras_merge(self):
        entry = json.loads(ls._JsonFormatter().format(_record(extra={
            "run_id": 42, "benchmark": "MMLU-Pro", "model": "m", "task_id": "m/0",
        })))
        assert entry["run_id"] == 42
        assert entry["benchmark"] == "MMLU-Pro"
        assert entry["model"] == "m"
        assert entry["task_id"] == "m/0"

    def test_none_extras_omitted(self):
        entry = json.loads(ls._JsonFormatter().format(_record(extra={"run_id": None})))
        assert "run_id" not in entry

    def test_exception_serialized(self):
        entry = json.loads(ls._JsonFormatter().format(_record(exc=_exc_info())))
        assert "ValueError: kaboom" in entry["exception"]


class TestHumanFormatter:
    def test_context_prefixes(self):
        out = ls._HumanFormatter().format(_record(extra={
            "run_id": 7, "benchmark": "Aider Polyglot", "model": "m", "task_id": "t/1",
        }))
        assert "[run_id=7 benchmark=Aider Polyglot model=m task_id=t/1]" in out
        assert "test.logger: hello" in out

    def test_exception_appended(self):
        out = ls._HumanFormatter().format(_record(exc=_exc_info()))
        assert "ValueError: kaboom" in out


class TestConfigureLogging:
    def test_env_level_json_and_rotating_handler(self, tmp_path, monkeypatch):
        root = logging.getLogger()
        saved_handlers, saved_level = root.handlers[:], root.level
        log_file = tmp_path / "benchmax.log"
        try:
            monkeypatch.setenv("BENCHMAX_LOG_LEVEL", "DEBUG")
            monkeypatch.setenv("BENCHMAX_JSON_LOGS", "true")
            monkeypatch.setenv("BENCHMAX_LOG_FILE", str(log_file))
            ls.configure_logging()
            assert root.level == logging.DEBUG
            handlers = root.handlers
            assert any(isinstance(h, logging.StreamHandler) and
                       not isinstance(h, logging.handlers.RotatingFileHandler)
                       for h in handlers)
            rotating = [h for h in handlers if isinstance(h, logging.handlers.RotatingFileHandler)]
            assert len(rotating) == 1
            assert rotating[0].maxBytes == 5 * 1024 * 1024
            assert rotating[0].backupCount == 3
            assert isinstance(rotating[0].formatter, ls._JsonFormatter)
            console = [h for h in handlers if not isinstance(h, logging.handlers.RotatingFileHandler)][0]
            assert isinstance(console.formatter, ls._JsonFormatter)
            for noisy in ("httpx", "httpcore", "uvicorn.access"):
                assert logging.getLogger(noisy).level == logging.WARNING
        finally:
            for h in root.handlers[:]:
                h.close()
            root.handlers = saved_handlers
            root.setLevel(saved_level)

    def test_creates_missing_nested_log_dir(self, tmp_path, monkeypatch):
        """Frozen first launch: %LOCALAPPDATA%\\BenchMax may not exist yet."""
        root = logging.getLogger()
        saved_handlers, saved_level = root.handlers[:], root.level
        nested_root = tmp_path / "missing_parent" / "BenchMax"
        monkeypatch.setattr(ls, "ROOT", nested_root)
        monkeypatch.delenv("BENCHMAX_LOG_FILE", raising=False)
        monkeypatch.delenv("BENCHMAX_JSON_LOGS", raising=False)
        try:
            assert not nested_root.exists()
            ls.configure_logging()
            assert (nested_root / "records").is_dir()
            assert (nested_root / "records" / "benchmax.log").is_file()
        finally:
            for h in root.handlers[:]:
                h.close()
            root.handlers = saved_handlers
            root.setLevel(saved_level)

    def test_invalid_level_falls_back_to_info(self, tmp_path, monkeypatch):
        root = logging.getLogger()
        saved_handlers, saved_level = root.handlers[:], root.level
        monkeypatch.setenv("BENCHMAX_LOG_LEVEL", "NOT_A_LEVEL")
        monkeypatch.setenv("BENCHMAX_LOG_FILE", str(tmp_path / "benchmax.log"))
        monkeypatch.delenv("BENCHMAX_JSON_LOGS", raising=False)
        try:
            ls.configure_logging()
            assert root.level == logging.INFO
            human = [h for h in root.handlers
                     if not isinstance(h, logging.handlers.RotatingFileHandler)]
            assert human and isinstance(human[0].formatter, ls._HumanFormatter)
        finally:
            for h in root.handlers[:]:
                h.close()
            root.handlers = saved_handlers
            root.setLevel(saved_level)
