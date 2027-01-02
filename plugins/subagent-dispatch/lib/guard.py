"""Millisecond-scale four-event policy core using only the standard library."""

from __future__ import annotations

import json
import os
import re
import sys
from pathlib import Path
from typing import Any

from lib.handoff import KINDS, HandoffError, load_handoff
from lib.monitor import ACTIVE_STATES, discover_names, snapshot

EVENTS = ("SessionStart", "PreToolUse", "PostToolUse", "Stop")
_HANDOFF_FILE = re.compile(r"(?:^|[\\/])\.work[\\/][^\\/]+\.json$", re.IGNORECASE)
_SHELL_WRITE = re.compile(
    r"(?:(?:^|[^>])\d*>>?[^;|&]*\.work[\\/][^;|&]*\.json\b"
    r"|\b(?:Set-Content|Add-Content|Out-File|Tee-Object|Copy-Item|Move-Item|cp|mv|install|tee)\b[^;|&]*\.work[\\/][^;|&]*\.json\b)",
    re.IGNORECASE,
)
_SHELL_DIR_ONLY = re.compile(r"\bNew-Item\b[^;|&<>]*-ItemType\s+Directory\b", re.IGNORECASE)
_STDERR_MERGE = re.compile(r"\b\d*>&\d+\b")


def decision(action: str, message: str = "", code: str = "") -> dict[str, Any]:
    result: dict[str, Any] = {"decision": action}
    if message:
        result["message"] = message
    if code:
        result["code"] = code
    return result


def _path_value(value: Any) -> str:
    return str(value) if isinstance(value, (str, os.PathLike)) else ""


def _request_paths(request: dict[str, Any]) -> list[str]:
    paths = [_path_value(request.get("file_path"))]
    args = request.get("tool_args") if isinstance(request.get("tool_args"), dict) else {}
    for key in ("file_path", "path", "TargetFile", "target_file", "target", "destination", "output"):
        paths.append(_path_value(args.get(key)))
    return [path for path in paths if path]


def _handoff_targets(request: dict[str, Any]) -> list[Path]:
    targets: list[Path] = []
    for value in _request_paths(request):
        if _HANDOFF_FILE.search(value.replace("\\", "/")):
            targets.append(Path(value))
    return targets


def _command(request: dict[str, Any]) -> str:
    args = request.get("tool_args") if isinstance(request.get("tool_args"), dict) else {}
    return " ".join(str(args.get(key, "")) for key in ("command", "CommandLine", "cmd", "script"))


def _pre_tool(request: dict[str, Any]) -> dict[str, Any]:
    tool = str(request.get("tool_name", ""))
    targets = _handoff_targets(request)
    command = _command(request) if tool in {"run_command", "bash", "shell"} else ""
    if command and ".work" in command.replace("\\", "/"):
        # Strip harmless fd merges (2>&1) and pure directory creation so unrelated commands are not blocked.
        sanitized = _STDERR_MERGE.sub(" ", _SHELL_DIR_ONLY.sub(" ", command))
        if _SHELL_WRITE.search(sanitized):
            return decision("deny", "受控 .work/ 交接 JSON 必须使用 validate-handoff --write-atomic，禁止 Shell 直接覆盖。", "ATOMIC_HANDOFF_REQUIRED")
    for target in targets:
        if target.exists():
            return decision("deny", f"受控交接文件已存在：{target.name}；请先修正源 JSON，再用 validate-handoff --write-atomic 原子替换。", "ATOMIC_HANDOFF_REQUIRED")
    return decision("allow")


def _post_tool(request: dict[str, Any]) -> dict[str, Any]:
    for target in _handoff_targets(request):
        try:
            data = json.loads(target.read_text(encoding="utf-8"))
        except (OSError, UnicodeError, json.JSONDecodeError):
            return decision("continue", f"交接文件 {target.name} 无法读取或不是合法 JSON；请用 validate-handoff --write-atomic 重写。", "HANDOFF_INVALID")
        kind = data.get("kind") if isinstance(data, dict) else None
        if kind not in KINDS:
            shape_kind = None
            if isinstance(data, dict):
                if "findings" in data:
                    shape_kind = "review_findings"
                elif "verdicts" in data:
                    shape_kind = "blue_verdict"
                elif "checks" in data:
                    shape_kind = "verifier_receipt"
                elif "verified_facts" in data:
                    shape_kind = "failure_handoff_brief"
            if shape_kind is None:
                return decision("continue", f"交接文件 {target.name} 缺少可识别的四类 kind；请按 handoff-schemas.md 修正。", "HANDOFF_INVALID")
            kind = shape_kind
        try:
            load_handoff(target, kind)
        except HandoffError as exc:
            return decision("continue", f"交接 Schema 复验失败：{exc}。请修正后使用 validate-handoff --write-atomic。", "HANDOFF_INVALID")
    return decision("allow")


def _watch_roots(request: dict[str, Any]) -> list[Path]:
    configured = os.environ.get("SUBAGENT_DISPATCH_WATCH_DIR")
    if configured:
        return [Path(configured)]
    cwd = Path(_path_value(request.get("workspace_root") or request.get("cwd")) or Path.cwd())
    candidates = [cwd / ".work", cwd / "skills-output" / "subagent-dispatch"]
    roots: list[Path] = []
    for candidate in candidates:
        if candidate.is_dir():
            roots.append(candidate)
            if candidate.name == "subagent-dispatch":
                for child in candidate.iterdir():
                    if child.is_dir():
                        roots.append(child)
                        roots.extend(path for path in child.iterdir() if path.is_dir())
    return roots


def audit_stop(request: dict[str, Any] | None = None) -> dict[str, Any]:
    request = request or {}
    findings: list[dict[str, Any]] = []
    audited = False
    for root in _watch_roots(request):
        names = discover_names(root)
        if not names:
            continue
        audited = True
        for row in snapshot(root, names):
            if row["state"] in ACTIVE_STATES:
                findings.append({"name": row["name"], "state": row["state"], "idle_seconds": row["idle_seconds"], "status_path": row["status_path"]})
    return {"audited": audited, "active_tasks": findings}


def _stop(request: dict[str, Any]) -> dict[str, Any]:
    audit = audit_stop(request)
    if audit["active_tasks"]:
        summary = ", ".join(f"{row['name']}={row['state']}" for row in audit["active_tasks"][:10])
        return decision("continue", f"subagent-dispatch 终态审计：仍有 {len(audit['active_tasks'])} 个活跃任务未确认（{summary}）。请运行 wait 或核验回执后再收尾。", "ACTIVE_TASKS_REMAIN")
    return decision("allow")


def _session_start() -> dict[str, Any]:
    if os.environ.get("SUBAGENT_DISPATCH_SKIP_DRIFT_CHECK") == "1":
        return decision("allow")
    try:
        from lib.baselines import load_baselines
        from lib.versions import detect_snapshot_drift, read_snapshot, snapshot_path
        try:
            snapshot = read_snapshot(snapshot_path())
        except (OSError, ValueError):
            return decision("allow")
        findings = detect_snapshot_drift(snapshot, load_baselines())
        if not findings:
            return decision("allow")
        summary = ", ".join(f"{item['carrier']}={item['reason']}" for item in findings[:8])
        return decision("continue", f"检测到载体版本漂移: {summary}；请运行 doctor --check-drift 复核", "HARNESS_VERSION_DRIFT")
    except Exception:
        return decision("allow")


def evaluate(request: Any) -> dict[str, Any]:
    if not isinstance(request, dict):
        return decision("continue", "Hook diagnostic: invalid normalized request.", "HOOK_FAIL_OPEN")
    event = request.get("event")
    if event not in EVENTS:
        return decision("allow")
    try:
        if event == "SessionStart":
            return _session_start()
        if event == "PreToolUse":
            return _pre_tool(request)
        if event == "PostToolUse":
            return _post_tool(request)
        return _stop(request)
    except Exception:
        # Policy failures stay visible while avoiding secret-bearing exception text.
        return decision("continue", "Hook diagnostic: subagent-dispatch policy evaluation failed.", "HOOK_FAIL_OPEN")


def main(argv: list[str] | None = None) -> int:
    try:
        raw = sys.stdin.read()
        request = json.loads(raw)
    except (OSError, UnicodeError, json.JSONDecodeError):
        print(json.dumps(decision("continue", "Hook diagnostic: invalid JSON input.", "HOOK_FAIL_OPEN"), ensure_ascii=False))
        return 0
    print(json.dumps(evaluate(request), ensure_ascii=False, separators=(",", ":")))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
