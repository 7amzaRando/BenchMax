"""RunOptions: one carrier for the run-option block (internal refactor).

Pins the mapping rules the call chain relies on: API field names are copied
verbatim, legacy spellings from stored parameters / queue rows are normalised,
unknown request fields are ignored, and the legacy-keyword resolver keeps the
historical temperature default.
"""
import pytest

from backend.ops.run_options import RunOptions, resolve_run_options


class TestRunOptionsMapping:
    def test_defaults_mirror_the_api_request_model(self):
        opts = RunOptions()
        assert opts.api_url == "" and opts.api_key == ""
        assert opts.temperature is None
        assert opts.max_tokens == 2048
        assert opts.system_prompt == ""
        assert opts.quick_test is False
        assert opts.disable_repetition_detection is False
        assert opts.context_length is None
        assert opts.stream_timeout is None and opts.stream_retries is None

    def test_request_dump_maps_fields_and_ignores_non_option_keys(self):
        opts = RunOptions.from_mapping({
            "model": "m", "benchmark": "MMLU-Pro",
            "api_url": "http://x/v1", "api_key": "k", "temperature": 0.5,
            "max_tokens": 99, "system_prompt": "sp", "quick_test": True,
            "disable_repetition_detection": True, "context_length": 4096,
            "stream_timeout": 30, "stream_retries": 2,
        })
        assert opts.api_url == "http://x/v1" and opts.api_key == "k"
        assert opts.temperature == 0.5 and opts.max_tokens == 99
        assert opts.system_prompt == "sp" and opts.quick_test is True
        assert opts.disable_repetition_detection is True
        assert opts.context_length == 4096
        assert (opts.stream_timeout, opts.stream_retries) == (30, 2)

    def test_legacy_spellings_are_normalised(self):
        # Persisted queue entries / stored run params use the old names.
        opts = RunOptions.from_mapping({
            "temp": 0.25, "sys_prompt": "sp", "disable_rep_detection": True,
            "max_completion_tokens": 123,
        })
        assert opts.temperature == 0.25
        assert opts.system_prompt == "sp"
        assert opts.disable_repetition_detection is True
        assert opts.max_tokens == 123

    def test_overrides_win_over_the_source_mapping(self):
        opts = RunOptions.from_mapping({"api_url": "raw"}, api_url="validated")
        assert opts.api_url == "validated"

    def test_strict_mode_rejects_unknown_keys(self):
        with pytest.raises(TypeError):
            RunOptions.from_mapping({"bogus": 1}, ignore_unknown=False)


class TestResolveRunOptions:
    def test_explicit_options_pass_through_untouched(self):
        opts = RunOptions(temperature=None)
        # The API path always supplies options: an explicit None temperature
        # keeps meaning "omit the parameter", never the call-site default.
        assert resolve_run_options(opts, temperature_default=0.0) is opts

    def test_legacy_keywords_keep_the_historical_temperature_default(self):
        opts = resolve_run_options(None, {"api_url": "u"}, temperature_default=0.0)
        assert opts.temperature == 0.0 and opts.api_url == "u"
        # An explicit legacy temp still wins over the default.
        opts = resolve_run_options(None, {"temp": 0.7}, temperature_default=0.0)
        assert opts.temperature == 0.7

    def test_no_arguments_uses_plain_defaults(self):
        assert resolve_run_options() == RunOptions()

    def test_options_and_legacy_keywords_are_mutually_exclusive(self):
        with pytest.raises(TypeError):
            resolve_run_options(RunOptions(), {"api_url": "u"})
