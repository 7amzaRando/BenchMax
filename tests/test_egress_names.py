"""Egress sidecar/network names must stay unique when shortened.

The Aider-native prefix buries its per-run token past the 40-char cut, so
head-only truncation made every sample and run reuse one sidecar name.
"""
from backend.sandbox.docker_executor import _egress_name


def test_short_prefix_is_kept_verbatim():
    assert _egress_name("aider_cli_1234") == "aider_cli_1234"


def test_long_prefixes_sharing_a_head_stay_distinct():
    a = _egress_name("aider_benchmax_aider_native_bm_aider_native_aaaaaaaa_x")
    b = _egress_name("aider_benchmax_aider_native_bm_aider_native_bbbbbbbb_x")
    assert a != b
    assert len(a) <= 40
    assert len(b) <= 40


def test_unsafe_characters_are_replaced():
    name = _egress_name("a b/c:d")
    assert " " not in name and "/" not in name and ":" not in name
