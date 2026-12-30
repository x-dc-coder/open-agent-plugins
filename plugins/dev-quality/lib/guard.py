"""Millisecond-scale observation-only four-event Hook policy."""

from __future__ import annotations

import os
from pathlib import Path
from typing import Any

from lib.audit import MAX_BYTES, audit_file, is_test_file

EVENTS = ("SessionStart", "PreToolUse", "PostToolUse", "Stop")


def _decision(action: str, message: str = "", code: str = "") -> dict[str, Any]:
    result: dict[str, Any] = {"decision": action}
    if message:
        result["message"] = message
    if code:
        result["code"] = code
    return result


def _paths(request: dict[str, Any]) -> list[Path]:
    values = [request.get("file_path")]
    args = request.get("tool_args") if isinstance(request.get("tool_args"), dict) else {}
    for key in ("file_path", "path", "TargetFile", "target_file", "target", "output"):
        values.append(args.get(key))
    return [Path(value) for value in values if isinstance(value, (str, os.PathLike)) and value]


def _post_tool(request: dict[str, Any]) -> dict[str, Any]:
    for path in _paths(request):
        try:
            if not is_test_file(path) or not path.is_file() or path.stat().st_size > MAX_BYTES:
                continue
            errors = [row for row in audit_file(path)["findings"] if row["severity"] == "error"]
            if errors:
                codes = ", ".join(dict.fromkeys(row["code"] for row in errors[:3]))
                message = f"测试质量提醒：发现 {len(errors)} 项 P0 测试违例（{codes}）。请拆分嵌套套件或隔离测试环境。"
                return _decision("continue", message[:500], "TEST_QUALITY_WARNING")
        except (OSError, ValueError):
            continue
    return _decision("allow")


def evaluate(request: Any) -> dict[str, Any]:
    if not isinstance(request, dict):
        return _decision("continue", "Hook diagnostic: invalid normalized request.", "HOOK_FAIL_OPEN")
    event = request.get("event")
    if event not in EVENTS:
        return _decision("allow")
    try:
        if event in {"SessionStart", "PreToolUse"}:
            return _decision("allow")
        if event == "PostToolUse":
            return _post_tool(request)
        if os.environ.get("DEV_QUALITY_VERIFY_REMINDER") == "1" or request.get("verify_reminder") is True:
            return _decision("continue", "完成前请运行真实测试与只读检查，并以命令回执核对结果。", "VERIFY_BEFORE_COMPLETION_REMINDER")
        return _decision("allow")
    except Exception:
        return _decision("continue", "Hook diagnostic: test-quality policy evaluation failed.", "HOOK_FAIL_OPEN")
