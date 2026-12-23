"""Trusted Docker result channel: envelope authentication and validation.

The candidate shares the writable /workspace mount, so the result file alone
must never be trusted. These tests pin the host-side acceptance rules.
"""
import base64
import hashlib
import hmac
import json

import pytest

from backend.sandbox.docker_executor import (
    _ENVELOPE_VERSION, new_result_nonce, trusted_result)


def _write(path, value):
    with open(path, "w", encoding="utf-8") as f:
        json.dump(value, f)
    return str(path)


def _envelope(nonce, result, func="humaneval", child_exit=0):
    payload = {"v": _ENVELOPE_VERSION, "func": func,
               "child_exit": child_exit, "result": result}
    body = json.dumps(payload, sort_keys=True, separators=(",", ":")).encode()
    return {
        "v": _ENVELOPE_VERSION,
        "body": base64.b64encode(body).decode("ascii"),
        "mac": hmac.new(nonce.encode(), body, hashlib.sha256).hexdigest(),
    }


def test_valid_envelope_accepted(tmp_path):
    nonce = new_result_nonce()
    path = _write(tmp_path / "_docker_result.json", _envelope(nonce, ["passed"]))
    assert trusted_result(path, nonce, "humaneval", 0) == ["passed"]


def test_plain_candidate_written_result_rejected(tmp_path):
    """The audit regression: a plain [\"passed\"] written by graded code."""
    path = _write(tmp_path / "_docker_result.json", ["passed"])
    with pytest.raises(ValueError, match="envelope"):
        trusted_result(path, new_result_nonce(), "humaneval", 0)


def test_tampered_body_rejected(tmp_path):
    nonce = new_result_nonce()
    env = _envelope(nonce, ["failed"])
    body = json.loads(base64.b64decode(env["body"]))
    body["result"] = ["passed"]
    env["body"] = base64.b64encode(json.dumps(body).encode()).decode()
    path = _write(tmp_path / "_docker_result.json", env)
    with pytest.raises(ValueError, match="signature"):
        trusted_result(path, nonce, "humaneval", 0)


def test_wrong_nonce_rejected(tmp_path):
    path = _write(tmp_path / "_docker_result.json",
                  _envelope(new_result_nonce(), ["passed"]))
    with pytest.raises(ValueError, match="signature"):
        trusted_result(path, new_result_nonce(), "humaneval", 0)


def test_wrong_func_rejected(tmp_path):
    nonce = new_result_nonce()
    path = _write(tmp_path / "_docker_result.json",
                  _envelope(nonce, ["passed"], func="bigcodebench"))
    with pytest.raises(ValueError, match="expected 'humaneval'"):
        trusted_result(path, nonce, "humaneval", 0)


def test_nonzero_exit_downgrades_pass(tmp_path):
    nonce = new_result_nonce()
    path = _write(tmp_path / "_docker_result.json", _envelope(nonce, ["passed"]))
    with pytest.raises(ValueError, match="non-zero"):
        trusted_result(path, nonce, "humaneval", 1)


def test_nonzero_exit_keeps_failure(tmp_path):
    nonce = new_result_nonce()
    path = _write(tmp_path / "_docker_result.json",
                  _envelope(nonce, ["failed: boom"]))
    assert trusted_result(path, nonce, "humaneval", 1) == ["failed: boom"]


def test_non_finite_signed_body_rejected(tmp_path):
    """Even a correctly signed body must not smuggle NaN into the DB."""
    nonce = new_result_nonce()
    body = (b'{"v":2,"func":"humaneval","child_exit":0,"result":["passed"],'
            b'"elapsed_s":NaN}')
    env = {"v": _ENVELOPE_VERSION,
           "body": base64.b64encode(body).decode(),
           "mac": hmac.new(nonce.encode(), body, hashlib.sha256).hexdigest()}
    path = _write(tmp_path / "_docker_result.json", env)
    with pytest.raises(ValueError, match="valid JSON"):
        trusted_result(path, nonce, "humaneval", 0)


def test_extra_envelope_keys_rejected(tmp_path):
    nonce = new_result_nonce()
    env = _envelope(nonce, ["passed"])
    env["extra"] = "nope"
    path = _write(tmp_path / "_docker_result.json", env)
    with pytest.raises(ValueError, match="envelope"):
        trusted_result(path, nonce, "humaneval", 0)
