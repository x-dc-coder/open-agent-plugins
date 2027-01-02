"""Strict local configuration loading; credentials never enter serialized models."""

from __future__ import annotations

import os
import tomllib
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from lib.baselines import carrier_ids

MAX_KEY_FILE_BYTES = 64 * 1024
HARNESSES = set(carrier_ids())
MODEL_KEYS = {
    "harness", "carrier_model", "fallback_harness", "fallback_carrier_model",
    "source", "tags", "default_effort", "timeout_sec", "efforts", "auth_check", "notes",
}


class ConfigError(ValueError):
    """Invalid or missing configuration (CLI exit 2)."""


@dataclass(slots=True)
class Config:
    path: Path
    ugw: dict[str, Any]
    models: dict[str, dict[str, Any]]
    secrets: list[str] = field(default_factory=list, repr=False)
    warnings: list[str] = field(default_factory=list, repr=False)
    harnesses: dict[str, dict[str, Any]] = field(default_factory=dict)

    def __repr__(self) -> str:
        return f"Config(path={str(self.path)!r}, model_ids={sorted(self.models)!r})"

    def public_dict(self) -> dict[str, Any]:
        return {"path": str(self.path), "ugw": {"base_url": self.ugw["base_url"], "timeout_sec": self.ugw["timeout_sec"]}, "models": self.models, "harnesses": self.harnesses}


def config_path() -> Path:
    override = os.environ.get("SUBAGENT_DISPATCH_CONFIG")
    return Path(override).expanduser() if override else Path.home() / ".config" / "subagent-dispatch" / "config.toml"


def _strings(value: Any, label: str) -> list[str]:
    if not isinstance(value, list) or any(not isinstance(item, str) or not item.strip() for item in value):
        raise ConfigError(f"{label} 必须是非空字符串数组")
    return list(value)


def _unknown(data: dict[str, Any], allowed: set[str], label: str) -> None:
    unknown = set(data) - allowed
    if unknown:
        raise ConfigError(f"{label} 含未知键: {', '.join(sorted(unknown))}")


def load_config(path: str | Path | None = None) -> Config:
    source = Path(path).expanduser() if path is not None else config_path()
    try:
        raw = source.read_bytes()
    except OSError as exc:
        raise ConfigError(f"无法读取配置文件 {source}: {exc.strerror or 'I/O 错误'}") from exc
    try:
        data = tomllib.loads(raw.decode("utf-8"))
    except (UnicodeError, tomllib.TOMLDecodeError) as exc:
        raise ConfigError(f"配置文件不是合法 UTF-8 TOML: {source}") from exc
    _unknown(data, {"ugw", "models", "harnesses"}, "$")
    ugw = data.get("ugw")
    if not isinstance(ugw, dict):
        raise ConfigError("$.[ugw] 必须是表")
    _unknown(ugw, {"base_url", "api_key", "api_key_file", "timeout_sec"}, "$.ugw")
    base_url = ugw.get("base_url")
    if not isinstance(base_url, str) or not base_url.startswith(("http://", "https://")) or not base_url.removeprefix("https://").removeprefix("http://"):
        raise ConfigError("$.ugw.base_url 必须是 http:// 或 https:// URL")
    timeout = ugw.get("timeout_sec", 10)
    if isinstance(timeout, bool) or not isinstance(timeout, (int, float)) or timeout <= 0:
        raise ConfigError("$.ugw.timeout_sec 必须是正数")
    secrets: list[str] = []
    api_key = ugw.get("api_key")
    if api_key is not None and not isinstance(api_key, str):
        raise ConfigError("$.ugw.api_key 必须是字符串")
    warnings: list[str] = []
    if "api_key_file" in ugw:
        if not isinstance(ugw["api_key_file"], str) or not ugw["api_key_file"]:
            raise ConfigError("$.ugw.api_key_file 必须是非空路径字符串")
        if api_key:
            warnings.append("api_key 非空，已跳过 api_key_file 读取；api_key 优先")
        else:
            key_path = Path(ugw["api_key_file"]).expanduser()
            try:
                with key_path.open("rb") as handle:
                    content = handle.read(MAX_KEY_FILE_BYTES + 1)
            except OSError as exc:
                raise ConfigError(f"无法读取 $.ugw.api_key_file: {key_path}") from exc
            if len(content) > MAX_KEY_FILE_BYTES:
                raise ConfigError("$.ugw.api_key_file 超过 64KB 限制")
            try:
                file_key = content.decode("utf-8").strip()
            except UnicodeError as exc:
                raise ConfigError("$.ugw.api_key_file 必须是 UTF-8") from exc
            if file_key:
                api_key = file_key
    if api_key:
        secrets.append(api_key)
    models = data.get("models", {})
    if not isinstance(models, dict):
        raise ConfigError("$.models 必须是表")
    normalized: dict[str, dict[str, Any]] = {}
    for model_id, value in models.items():
        label = f"$.models.{model_id}"
        if not isinstance(value, dict):
            raise ConfigError(f"{label} 必须是表")
        _unknown(value, MODEL_KEYS, label)
        harness = value.get("harness")
        if harness not in HARNESSES:
            raise ConfigError(f"{label}.harness 必须是 {'/'.join(sorted(HARNESSES))}")
        source_kind = value.get("source", "ugw")
        if source_kind not in {"ugw", "direct"}:
            raise ConfigError(f"{label}.source 必须是 ugw/direct")
        model_timeout = value.get("timeout_sec", 1800)
        if isinstance(model_timeout, bool) or not isinstance(model_timeout, int) or model_timeout <= 0:
            raise ConfigError(f"{label}.timeout_sec 必须是正整数")
        item = {
            "harness": harness,
            "carrier_model": value.get("carrier_model", model_id),
            "source": source_kind,
            "tags": _strings(value.get("tags", []), f"{label}.tags"),
            "timeout_sec": model_timeout,
            "auth_check": _strings(value["auth_check"], f"{label}.auth_check") if "auth_check" in value else [],
        }
        if not isinstance(item["carrier_model"], str) or not item["carrier_model"]:
            raise ConfigError(f"{label}.carrier_model 必须是非空字符串")
        if "fallback_harness" in value:
            fallback_harness = value["fallback_harness"]
            if fallback_harness not in HARNESSES:
                raise ConfigError(f"{label}.fallback_harness 必须是 {'/'.join(sorted(HARNESSES))}")
            if "fallback_carrier_model" in value:
                fallback_carrier_model = value["fallback_carrier_model"]
                if not isinstance(fallback_carrier_model, str) or not fallback_carrier_model.strip():
                    raise ConfigError(f"{label}.fallback_carrier_model 必须是非空字符串")
            else:
                fallback_carrier_model = item["carrier_model"]
            item["fallback_harness"] = fallback_harness
            item["fallback_carrier_model"] = fallback_carrier_model
        elif "fallback_carrier_model" in value:
            raise ConfigError(f"{label}.fallback_carrier_model 必须配合 fallback_harness 一起配置")
        for key in ("default_effort", "notes"):
            if key in value and not isinstance(value[key], str):
                raise ConfigError(f"{label}.{key} 必须是字符串")
            if key in value:
                item[key] = value[key]
        efforts = value.get("efforts", {})
        if not isinstance(efforts, dict):
            raise ConfigError(f"{label}.efforts 必须是表")
        item["efforts"] = {str(key): _strings(tags, f"{label}.efforts.{key}") for key, tags in efforts.items()}
        normalized[model_id] = item
    raw_harnesses = data.get("harnesses", {})
    if not isinstance(raw_harnesses, dict):
        raise ConfigError("$.harnesses 必须是表")
    harnesses_cfg: dict[str, dict[str, Any]] = {}
    for h_name, h_val in raw_harnesses.items():
        if h_name not in HARNESSES:
            raise ConfigError(f"$.harnesses 含未知载体: {h_name}")
        if not isinstance(h_val, dict):
            raise ConfigError(f"$.harnesses.{h_name} 必须是表")
        _unknown(h_val, {"env", "version_policy"}, f"$.harnesses.{h_name}")
        env_raw = h_val.get("env", {})
        if not isinstance(env_raw, dict) or any(not isinstance(k, str) or not isinstance(v, str) for k, v in env_raw.items()):
            raise ConfigError(f"$.harnesses.{h_name}.env 必须是字符串键值表")
        policy = h_val.get("version_policy", {})
        if not isinstance(policy, dict):
            raise ConfigError(f"$.harnesses.{h_name}.version_policy 必须是表")
        _unknown(policy, {"mode"}, f"$.harnesses.{h_name}.version_policy")
        mode = policy.get("mode", "warn")
        if mode not in {"warn", "strict", "off"}:
            raise ConfigError(f"$.harnesses.{h_name}.version_policy.mode 必须是 warn/strict/off")
        harnesses_cfg[h_name] = {"env": dict(env_raw), "version_policy": {"mode": mode}}
    return Config(source, {"base_url": base_url.rstrip("/"), "api_key": api_key or "", "timeout_sec": timeout}, normalized, secrets, warnings, harnesses_cfg)


def resolve_model_harness(model_id: str, model_cfg: dict[str, Any], harness_override: str = "") -> tuple[str, str]:
    """Resolve effective (harness, carrier_model) for a configured model and optional --harness override."""
    primary = model_cfg["harness"]
    primary_model = model_cfg["carrier_model"]
    if not harness_override or harness_override == primary:
        return primary, primary_model
    fallback = model_cfg.get("fallback_harness")
    if fallback and harness_override == fallback:
        return fallback, model_cfg.get("fallback_carrier_model") or primary_model
    if fallback:
        raise ConfigError(f"模型 {model_id} 不支持载体 {harness_override!r}；仅支持主载体 {primary!r} 或兜底载体 {fallback!r}")
    raise ConfigError(f"模型 {model_id} 不支持载体 {harness_override!r}；仅支持主载体 {primary!r}（未配置 fallback_harness）")
