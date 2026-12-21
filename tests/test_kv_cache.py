"""KV-cache quantization detection from LM Studio's saved load configs."""

from __future__ import annotations

import json

from backend.lm_studio import kv_cache
from backend.observability import model_meta


class _Client:
    _repetition_detected = False
    _rep_trigger = {}


def _write_config(root, rel, fields):
    path = root / rel
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps({"load": {"fields": fields}}), encoding="utf-8")
    return path


def _field(key, value):
    return {"key": f"llm.load.llama.{key}", "value": value}


def _kv(k, v):
    return [_field("kCacheQuantizationType", {"checked": True, "value": k}),
            _field("vCacheQuantizationType", {"checked": True, "value": v})]


def test_detects_hub_model_config(tmp_path):
    root = tmp_path / "cfg"
    _write_config(root, "google/gemma-4-12b-qat.json", _kv("q8_0", "q4_0"))
    out = kv_cache.detect_kv_cache_quant("google/gemma-4-12b-qat", root=root)
    assert out == {"k_cache_quant": "q8_0", "v_cache_quant": "q4_0"}


def test_publisher_disambiguates_same_model_key(tmp_path):
    root = tmp_path / "cfg"
    _write_config(root, "unsloth/Qwen3.5-0.8B-GGUF/Qwen3.5-0.8B-UD-Q5_K_XL.gguf.json",
                  _kv("q8_0", "q8_0"))
    _write_config(root, "bartowski/Qwen_Qwen3.5-0.8B-GGUF/Qwen_Qwen3.5-0.8B-Q8_0.gguf.json",
                  _kv("f16", "f16"))
    out = kv_cache.detect_kv_cache_quant("qwen3.5-0.8b", publisher="bartowski", root=root)
    assert out == {"k_cache_quant": "f16", "v_cache_quant": "f16"}


def test_known_publisher_never_borrows_another_config(tmp_path):
    root = tmp_path / "cfg"
    _write_config(root, "other/Qwen3.5-0.8B-GGUF/Qwen3.5-0.8B-Q5_K_M.gguf.json",
                  _kv("q8_0", "q8_0"))
    out = kv_cache.detect_kv_cache_quant("qwen3.5-0.8b", publisher="bartowski", root=root)
    assert out == {"k_cache_quant": None, "v_cache_quant": None}


def test_unchecked_toggle_is_not_reported(tmp_path):
    root = tmp_path / "cfg"
    _write_config(root, "pub/Model-GGUF/Model-Q4_K_M.gguf.json",
                  [_field("kCacheQuantizationType", {"checked": False, "value": "q8_0"}),
                   _field("vCacheQuantizationType", {"checked": True, "value": "q8_0"})])
    out = kv_cache.detect_kv_cache_quant("model", publisher="pub", root=root)
    assert out == {"k_cache_quant": None, "v_cache_quant": "q8_0"}


def test_plain_string_values_are_accepted(tmp_path):
    root = tmp_path / "cfg"
    _write_config(root, "pub/Model-GGUF/Model-Q4_K_M.gguf.json",
                  [_field("kCacheQuantizationType", "q8_0"),
                   _field("vCacheQuantizationType", "q8_0")])
    out = kv_cache.detect_kv_cache_quant("model", publisher="pub", root=root)
    assert out == {"k_cache_quant": "q8_0", "v_cache_quant": "q8_0"}


def test_missing_or_malformed_config_never_raises(tmp_path):
    assert kv_cache.detect_kv_cache_quant("m", root=tmp_path / "nope") == {
        "k_cache_quant": None, "v_cache_quant": None}
    root = tmp_path / "cfg"
    path = root / "pub" / "Model-Q4_K_M.gguf.json"
    path.parent.mkdir(parents=True)
    path.write_text("{not json", encoding="utf-8")
    assert kv_cache.detect_kv_cache_quant("model", publisher="pub", root=root) == {
        "k_cache_quant": None, "v_cache_quant": None}
    assert kv_cache.detect_kv_cache_quant("", root=root) == {
        "k_cache_quant": None, "v_cache_quant": None}


def test_one_malformed_candidate_does_not_abort_detection(tmp_path):
    root = tmp_path / "cfg"
    # Best-ranked candidate (shorter path sorts first on a score tie) is broken.
    broken = root / "pub" / "Model-GGUF" / "Model-Q4_K_M.gguf.json"
    broken.parent.mkdir(parents=True)
    broken.write_text("{not json", encoding="utf-8")
    _write_config(root, "pub/Model-GGUF/secondary/Model-Q8_0.json", _kv("q8_0", "q4_0"))
    out = kv_cache.detect_kv_cache_quant("model", publisher="pub", root=root)
    assert out == {"k_cache_quant": "q8_0", "v_cache_quant": "q4_0"}


def test_model_meta_includes_kv_cache_quant(tmp_path, monkeypatch):
    root = tmp_path / ".internal" / "user-concrete-model-default-config"
    _write_config(root, "pub/Model-GGUF/Model-Q4_K_M.gguf.json", _kv("q8_0", "q4_0"))
    monkeypatch.setenv("LMSTUDIO_HOME", str(tmp_path))
    out = model_meta(_Client(), "model",
                     metadata={"model": {"publisher": "pub", "quantization": "Q4_K_M"}})
    assert out["kv_cache_k_quant"] == "q8_0"
    assert out["kv_cache_v_quant"] == "q4_0"
