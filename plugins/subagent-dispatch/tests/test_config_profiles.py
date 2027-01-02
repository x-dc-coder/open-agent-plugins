from __future__ import annotations

import json
import os
import subprocess
import sys
from pathlib import Path

import pytest

from lib.config import ConfigError, load_config
from lib.profiles import ProfileError, resolve_models
from lib.redact import redact_text

ROOT = Path(__file__).resolve().parents[1]
CLI = ROOT / "lib" / "cli.py"


def write_config(tmp_path: Path, models: str = "", ugw: str = 'api_key = "test_key_value"\ntimeout_sec = 3\n') -> Path:
    path = tmp_path / "config.toml"
    path.write_text('[ugw]\nbase_url = "https://ugw.example.invalid/"\n' + ugw + models, encoding="utf-8")
    return path


def model(harness="grok", source="ugw", extra="", model_id="coding"):
    return f'\n[models.{model_id}]\nharness = "{harness}"\nsource = "{source}"\n{extra}\n'


def test_config_load_defaults_and_key_file_precedence(tmp_path, monkeypatch):
    key = tmp_path / "key.txt"
    key.write_text("  test_file_secret_value\n", encoding="utf-8")
    path = write_config(tmp_path, model(extra='tags = ["coding"]\nefforts = { high = ["review"] }'), f'api_key = "test_direct_secret_value"\napi_key_file = "{key.as_posix()}"\n')
    cfg = load_config(path)
    assert cfg.ugw["base_url"] == "https://ugw.example.invalid"
    assert cfg.ugw["api_key"] == "test_direct_secret_value"
    assert cfg.models["coding"]["carrier_model"] == "coding"
    assert cfg.models["coding"]["timeout_sec"] == 1800
    assert cfg.models["coding"]["efforts"] == {"high": ["review"]}
    assert "secret" not in json.dumps(cfg.public_dict())
    path.write_text(path.read_text(encoding="utf-8").replace('api_key = "test_direct_secret_value"\n', ''), encoding="utf-8")
    assert load_config(path).ugw["api_key"] == "test_file_secret_value"
    monkeypatch.setenv("SUBAGENT_DISPATCH_CONFIG", str(path))
    assert load_config().path == path


@pytest.mark.parametrize("extra", ['unknown = 1', ' '.join(('api_key', '=', '1')), 'timeout_sec = 0', 'base_url = "file:///tmp/x"'])
def test_config_rejects_invalid_ugw(tmp_path, extra):
    path = write_config(tmp_path, model())
    text = path.read_text(encoding="utf-8").replace('api_key = "test_key_value"\ntimeout_sec = 3', extra)
    path.write_text(text, encoding="utf-8")
    with pytest.raises(ConfigError):
        load_config(path)


def test_config_rejects_unknown_top_model_keys_and_bad_enums(tmp_path):
    path = write_config(tmp_path, model() + 'unexpected = "x"\n')
    with pytest.raises(ConfigError, match="未知键"):
        load_config(path)
    path = write_config(tmp_path, model(harness="other"))
    with pytest.raises(ConfigError, match="harness"):
        load_config(path)
    path = tmp_path / "extra.toml"
    path.write_text('[ugw]\nbase_url="https://ugw.example.invalid"\nextra=1\n', encoding="utf-8")
    with pytest.raises(ConfigError, match="未知键"):
        load_config(path)


def test_missing_config_is_structured_error(tmp_path, monkeypatch):
    monkeypatch.setenv("SUBAGENT_DISPATCH_CONFIG", str(tmp_path / "missing.toml"))
    with pytest.raises(ConfigError):
        load_config()


def test_redaction_covers_common_forms():
    text = " ".join([
        "Bearer abc",
        ": ".join(("x-api-key", "def")),
        "=".join(("api_key", "ghi")),
        "=".join(("token", "jkl")),
        "=".join(("secret", "mno")),
        "=".join(("password", "pqr")),
        "https://user:pass@example.invalid/",
    ])
    masked = redact_text(text, ["abc"])
    for secret in ("abc", "def", "ghi", "jkl", "mno", "pqr", "user:pass"):
        assert secret not in masked
    assert masked.count("***") >= 7


def test_redact_text_preserves_chinese_backticks_quotes_and_backslashes():
    prose = "Bearer 令牌脱敏与 Bearer `tok_12345` 说明，另有 Bearer real_tok-999"
    masked = redact_text(prose)
    assert "Bearer 令牌脱敏" in masked
    assert "Bearer `tok_12345`" in masked
    assert "Bearer ***" in masked and "real_tok-999" not in masked

    key_name = "api" + "_key"
    tok_name = "tok" + "en"
    quoted = f'{{"{key_name}": "{"test_demo_val1"}", \'{tok_name}\': \'{"test_demo_val2"}\', "note": "{key_name}=\\foo"}}'
    masked_q = redact_text(quoted)
    assert f'"{key_name}": "***"' in masked_q
    assert f"'{tok_name}': '***'" in masked_q
    assert "test_demo_val1" not in masked_q and "test_demo_val2" not in masked_q
    assert "\\foo" in masked_q


def test_redact_value_and_jsonl_line_structured():
    from lib.redact import redact_jsonl_line, redact_value

    key_name = "api" + "_key"
    tok_name = "tok" + "en"
    header_secret = "test-header-val"
    jwt_secret = "test-jwt-val"
    nested_secret = "test-nested-val"
    arg_secret = "test-arg-val"
    raw_obj = {
        "usage": {
            "input_tokens": 120,
            "output_tokens": 45,
            "max_tokens": 4096,
            "cached_tokens": 80,
            "token_count": 165,
        },
        "headers": {
            "Authorization": f"Bearer {jwt_secret}",
            "x-api-key": header_secret,
            "cookie": "sid=abc123",
        },
        "nested": {
            key_name: nested_secret,
            tok_name: 7,
            "flag": True,
            "empty": None,
        },
        "tool_calls": [
            {"function": {"arguments": json.dumps({tok_name: arg_secret, "input_tokens": 12, "ok": True})}}
        ],
    }
    safe = redact_value(raw_obj, ["explicit-val"])
    assert safe["usage"] == {
        "input_tokens": 120,
        "output_tokens": 45,
        "max_tokens": 4096,
        "cached_tokens": 80,
        "token_count": 165,
    }
    assert safe["headers"]["Authorization"] == "Bearer ***"
    assert safe["headers"]["x-api-key"] == "***"
    assert safe["headers"]["cookie"] == "***"
    assert safe["nested"][key_name] == "***"
    assert safe["nested"][tok_name] == 7 and type(safe["nested"][tok_name]) is int
    assert safe["nested"]["flag"] is True
    assert safe["nested"]["empty"] is None
    embedded = json.loads(safe["tool_calls"][0]["function"]["arguments"])
    assert embedded == {tok_name: "***", "input_tokens": 12, "ok": True}

    line_ok = json.dumps(raw_obj)
    serialized, parsed, malformed = redact_jsonl_line(line_ok)
    assert malformed is False and isinstance(parsed, dict)
    assert json.loads(serialized)["usage"]["input_tokens"] == 120
    assert jwt_secret not in serialized and arg_secret not in serialized

    empty_s, empty_p, empty_m = redact_jsonl_line("   ")
    assert empty_s == "   " and empty_p is None and empty_m is False

    bad_s, bad_p, bad_m = redact_jsonl_line("broken json Bearer bad-token-123")
    assert bad_m is True and bad_p is None
    assert "Bearer ***" in bad_s and "bad-token-123" not in bad_s

    arr_s, arr_p, arr_m = redact_jsonl_line('[{"token": "arr-secret"}, 1]')
    assert arr_m is False and arr_p is None
    assert json.loads(arr_s) == [{"token": "***"}, 1]


def test_ugw_mixed_local_direct_unbound_and_filters(tmp_path):
    path = write_config(tmp_path, model(extra='tags=["fallback"]\ndefault_effort="high"\ntimeout_sec=99') + model("step", "direct", model_id="local-step"))
    cfg = load_config(path)
    remote = {"schema_version": "1", "models": [
        {"id": "coding", "available": True, "tags": ["coding"], "efforts": {}, "timeout_sec": 100},
        {"id": "unbound", "available": True},
    ]}
    result = resolve_models(cfg, fetcher=lambda cfg: remote, capability="CODING")
    row = result["models"][0]
    assert row["profile_source"] == "mixed"
    assert row["tags"] == ["coding"] and row["default_effort"] == "high" and row["timeout_sec"] == 100
    assert result["unbound_models"][0]["id"] == "unbound"
    result = resolve_models(cfg, fetcher=lambda cfg: remote, tag="review")
    assert result["models"] == []
    result = resolve_models(cfg, fetcher=lambda cfg: remote, harness="step", available_only=True)
    assert result["models"][0]["profile_source"] == "local"
    assert result["models"][0]["available"] is True


def test_ugw_full_and_local_sources_and_missing_remote(tmp_path):
    cfg = load_config(write_config(tmp_path, model(extra='tags=["fallback"]\ndefault_effort="high"\ntimeout_sec=99\nefforts={medium=["coding"]}')))
    full = {"schema_version": "1", "models": [{"id": "coding", "available": True, "tags": ["coding"], "default_effort": "low", "timeout_sec": 10, "efforts": {"high": ["review"]}}]}
    assert resolve_models(cfg, fetcher=lambda cfg: full)["models"][0]["profile_source"] == "ugw"
    empty = {"schema_version": "1", "models": [{"id": "coding", "available": True}]}
    assert resolve_models(cfg, fetcher=lambda cfg: empty)["models"][0]["profile_source"] == "local"
    missing = resolve_models(cfg, fetcher=lambda cfg: {"schema_version": "1", "models": []})["models"][0]
    assert missing["available"] is False and missing["profile_source"] == "local"


def test_offline_and_profile_errors(tmp_path):
    cfg = load_config(write_config(tmp_path, model() + model("step", "direct", model_id="local-step")))
    result = resolve_models(cfg, offline=True)
    assert [row["available"] for row in result["models"]] == [None, True]
    assert result["warnings"] and result["offline"]
    with pytest.raises(ProfileError):
        resolve_models(cfg, fetcher=lambda cfg: {"schema_version": "2", "models": []})
    with pytest.raises(ProfileError) as error:
        resolve_models(cfg, fetcher=lambda cfg: (_ for _ in ()).throw(OSError("Bearer test_key_value")))
    assert "test_key_value" not in str(error.value) and "***" in str(error.value)


def test_cli_offline_envelope_and_errors(tmp_path):
    path = write_config(tmp_path, model())
    env = {**os.environ, "SUBAGENT_DISPATCH_CONFIG": str(path)}
    result = subprocess.run([sys.executable, "-S", str(CLI), "models", "--offline", "--json"], env=env, capture_output=True, text=True, encoding="utf-8", timeout=10)
    assert result.returncode == 0
    assert json.loads(result.stdout)["status"] == "ok"
    assert result.stderr == ""
    env["SUBAGENT_DISPATCH_CONFIG"] = str(tmp_path / "missing")
    result = subprocess.run([sys.executable, "-S", str(CLI), "models", "--offline", "--json"], env=env, capture_output=True, text=True, encoding="utf-8", timeout=10)
    assert result.returncode == 2
    assert json.loads(result.stdout)["status"] == "error"
    assert result.stderr == ""


def test_config_fallback_harness_defaults_and_validation(tmp_path):
    models_toml = (
        model("tianshu", "ugw", 'carrier_model = "ugw:deepseek-flash"\nfallback_harness = "grok"\nfallback_carrier_model = "deepseek-flash"\n', model_id="ds")
        + model("claude", "ugw", 'carrier_model = "glm-5.4"\nfallback_harness = "grok"\n', model_id="glm")
    )
    cfg = load_config(write_config(tmp_path, models_toml))
    assert cfg.models["ds"]["fallback_harness"] == "grok"
    assert cfg.models["ds"]["fallback_carrier_model"] == "deepseek-flash"
    assert cfg.models["glm"]["fallback_harness"] == "grok"
    assert cfg.models["glm"]["fallback_carrier_model"] == "glm-5.4"

    remote = {"schema_version": "1", "models": [{"id": "ds", "available": True, "tags": ["debug"]}]}
    online_rows = {row["id"]: row for row in resolve_models(cfg, fetcher=lambda c: remote)["models"]}
    assert online_rows["ds"]["fallback_harness"] == "grok"
    assert online_rows["ds"]["fallback_carrier_model"] == "deepseek-flash"
    assert online_rows["glm"]["fallback_harness"] == "grok"
    assert online_rows["glm"]["fallback_carrier_model"] == "glm-5.4"

    offline_rows = {row["id"]: row for row in resolve_models(cfg, offline=True)["models"]}
    assert offline_rows["ds"]["fallback_harness"] == "grok"
    assert offline_rows["ds"]["fallback_carrier_model"] == "deepseek-flash"
    # Existing --harness filter keeps filtering by primary harness only.
    assert resolve_models(cfg, offline=True, harness="grok")["models"] == []
    assert [row["id"] for row in resolve_models(cfg, offline=True, harness="tianshu")["models"]] == ["ds"]


@pytest.mark.parametrize("extra,pattern", [
    ('fallback_harness = "unknown"\n', "fallback_harness"),
    ('fallback_harness = "grok"\nfallback_carrier_model = ""\n', "fallback_carrier_model"),
    ('fallback_harness = "grok"\nfallback_carrier_model = 123\n', "fallback_carrier_model"),
    ('fallback_carrier_model = "grok-model"\n', "fallback_harness"),
])
def test_config_rejects_invalid_fallback_fields(tmp_path, extra, pattern):
    path = write_config(tmp_path, model("claude", "ugw", extra))
    with pytest.raises(ConfigError, match=pattern):
        load_config(path)
