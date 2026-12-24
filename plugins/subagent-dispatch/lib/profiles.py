"""UGW profile retrieval and local/remote capability merging."""

from __future__ import annotations

import json
import urllib.error
import urllib.request
from typing import Any, Callable

from lib.config import Config
from lib.redact import redact_text

MAX_PROFILE_BYTES = 2 * 1024 * 1024
CAPABILITY_FIELDS = ("tags", "default_effort", "timeout_sec", "efforts")


class ProfileError(RuntimeError):
    """UGW is unreachable or violated the profile protocol (CLI exit 5)."""


def fetch_profiles(cfg: Config, fetcher: Callable[[Config], dict[str, Any]] | None = None) -> dict[str, Any]:
    try:
        if fetcher is not None:
            payload = fetcher(cfg)
        else:
            request = urllib.request.Request(
                cfg.ugw["base_url"] + "/v1/models/profiles",
                headers={"Authorization": "Bearer " + cfg.ugw["api_key"], "Accept": "application/json"},
            )
            with urllib.request.urlopen(request, timeout=cfg.ugw["timeout_sec"]) as response:
                body = response.read(MAX_PROFILE_BYTES + 1)
            if len(body) > MAX_PROFILE_BYTES:
                raise ProfileError("UGW profiles 响应超过 2MiB 限制")
            payload = json.loads(body.decode("utf-8"))
    except ProfileError:
        raise
    except (OSError, ValueError, urllib.error.URLError) as exc:
        raise ProfileError(redact_text(f"UGW profiles 请求失败: {exc}", cfg.secrets)) from exc
    if not isinstance(payload, dict) or payload.get("schema_version") != "1" or not isinstance(payload.get("models"), list):
        raise ProfileError("UGW profiles 协议非法：需要 schema_version='1' 与 models 数组")
    seen: set[str] = set()
    for index, model in enumerate(payload["models"]):
        label = f"models[{index}]"
        if not isinstance(model, dict):
            raise ProfileError(f"UGW profiles {label} 必须是对象")
        model_id = model.get("id")
        if not isinstance(model_id, str) or not model_id.strip():
            raise ProfileError(f"UGW profiles {label}.id 必须是非空字符串")
        if model_id in seen:
            raise ProfileError(f"UGW profiles 存在重复模型 ID: {model_id}")
        seen.add(model_id)
        if type(model.get("available")) is not bool:
            raise ProfileError(f"UGW profiles {label}.available 必须是布尔值")
        if "tags" in model and (not isinstance(model["tags"], list) or any(not isinstance(tag, str) for tag in model["tags"])):
            raise ProfileError(f"UGW profiles {label}.tags 必须是字符串数组")
        if "default_effort" in model and not isinstance(model["default_effort"], str):
            raise ProfileError(f"UGW profiles {label}.default_effort 必须是字符串")
        if "timeout_sec" in model and (type(model["timeout_sec"]) is not int or model["timeout_sec"] <= 0):
            raise ProfileError(f"UGW profiles {label}.timeout_sec 必须是正整数")
        if "efforts" in model:
            efforts = model["efforts"]
            if not isinstance(efforts, dict) or any(not isinstance(key, str) or not isinstance(tags, list) or any(not isinstance(tag, str) for tag in tags) for key, tags in efforts.items()):
                raise ProfileError(f"UGW profiles {label}.efforts 必须是字符串到字符串数组的映射")
    return payload


def _merge_capabilities(local: dict[str, Any], remote: dict[str, Any]) -> tuple[dict[str, Any], bool]:
    merged: dict[str, Any] = {}
    used_local = False
    for key in CAPABILITY_FIELDS:
        value = remote.get(key)
        if value is None or value == "" or value == [] or value == {}:
            value = local.get(key, [] if key in {"tags", "efforts"} else None)
            used_local = True
        merged[key] = value
    return merged, used_local


def resolve_models(cfg: Config, *, offline: bool = False, fetcher=None, capability: str = "", tag: str = "", harness: str = "", available_only: bool = False) -> dict[str, Any]:
    warnings = ["离线模式：未请求 UGW；ugw 模型可用性未知"] if offline else []
    remote_models: dict[str, dict[str, Any]] = {}
    if not offline:
        payload = fetch_profiles(cfg, fetcher)
        for remote in payload["models"]:
            if isinstance(remote, dict) and isinstance(remote.get("id"), str):
                remote_models[remote["id"]] = remote
    rows: list[dict[str, Any]] = []
    for model_id, local in cfg.models.items():
        remote = remote_models.get(model_id)
        if local["source"] == "direct":
            available: bool | None = True
            source = "local"
            capabilities = {key: local.get(key) for key in CAPABILITY_FIELDS}
        elif offline:
            available = None
            source = "local"
            capabilities = {key: local.get(key) for key in CAPABILITY_FIELDS}
        elif remote is None:
            available = False
            source = "local"
            capabilities = {key: local.get(key) for key in CAPABILITY_FIELDS}
        else:
            available = bool(remote.get("available"))
            capabilities, used_local = _merge_capabilities(local, remote)
            present = [key for key in CAPABILITY_FIELDS if remote.get(key) not in (None, "", [], {})]
            source = ("ugw" if not used_local else "mixed" if present else "local")
        rows.append({
            "id": model_id, **local, **capabilities, "available": available,
            "profile_source": source, "remote_present": remote is not None,
        })
    unbound = [
        {"id": key, "available": bool(value.get("available")), "tags": value.get("tags", []), "efforts": value.get("efforts", {})}
        for key, value in remote_models.items() if key not in cfg.models
    ]
    needle = (tag or capability).casefold()
    if needle:
        rows = [row for row in rows if any(needle == str(value).casefold() for value in [*row.get("tags", []), *(item for values in row.get("efforts", {}).values() for item in values)])]
    if harness:
        rows = [row for row in rows if row["harness"] == harness]
    if available_only:
        rows = [row for row in rows if row["available"] is True]
    return {"models": rows, "unbound_models": unbound, "warnings": warnings, "offline": offline}
