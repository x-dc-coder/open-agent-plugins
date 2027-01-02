"""Declarative, guard-safe carrier baseline loading."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

MAX_BASELINE_BYTES = 256 * 1024
_ASSET = Path(__file__).resolve().parent.parent / "assets" / "harness-baselines.json"
_CACHE: dict[str, tuple[int, int, dict[str, Any]]] = {}


class BaselineError(ValueError):
    """Invalid or unreadable carrier baseline document."""


def validate_baselines(data: Any) -> None:
    if not isinstance(data, dict) or data.get("schema_version") != 1:
        raise BaselineError("载体基线 schema_version 必须为 1")
    carriers = data.get("carriers")
    if not isinstance(carriers, dict) or not carriers:
        raise BaselineError("载体基线 carriers 必须是非空对象")
    for name, baseline in carriers.items():
        if not isinstance(name, str) or not name or not isinstance(baseline, dict):
            raise BaselineError("载体基线条目无效")
        for key in ("binary", "tested_range", "aliases", "required_flags", "result_event_types"):
            if key not in baseline:
                raise BaselineError(f"载体基线 {name} 缺少 {key}")
        if not isinstance(baseline["required_flags"], list) or any(not isinstance(flag, str) for flag in baseline["required_flags"]):
            raise BaselineError(f"载体基线 {name}.required_flags 必须是字符串数组")


def load_baselines(path: str | Path | None = None) -> dict[str, Any]:
    source = Path(path).expanduser() if path is not None else _ASSET
    try:
        stat = source.stat()
        if stat.st_size > MAX_BASELINE_BYTES:
            raise BaselineError("载体基线超过 256KiB 限制")
        key = str(source.resolve())
        cached = _CACHE.get(key)
        if cached and cached[:2] == (stat.st_mtime_ns, stat.st_size):
            return cached[2]
        data = json.loads(source.read_text(encoding="utf-8"))
        validate_baselines(data)
    except BaselineError:
        raise
    except (OSError, UnicodeError, json.JSONDecodeError) as exc:
        raise BaselineError(f"无法读取载体基线 {source}: {exc}") from exc
    _CACHE[key] = (stat.st_mtime_ns, stat.st_size, data)
    return data


def carrier_ids(baselines: dict[str, Any] | None = None) -> list[str]:
    return sorted((baselines or load_baselines())["carriers"])


def baseline_for(baselines: dict[str, Any], carrier: str) -> dict[str, Any]:
    try:
        return baselines["carriers"][carrier]
    except KeyError as exc:
        raise BaselineError(f"未知载体基线: {carrier}") from exc
