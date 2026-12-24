"""Standard-library-only policy core for the four universal hook events."""

from __future__ import annotations

import json
import re
import shutil
import sys
from pathlib import Path
from typing import Any

REQUIRED_BINS = ("uv", "mmdc")
GUARDED_TOOLS = {"write_file", "edit_file", "run_command"}
WRITE_EDIT_TOOLS = {"write_file", "edit_file"}
DIAGRAM_EXTENSIONS = {".mmd", ".puml", ".d2", ".plantuml", ".drawio"}
IMAGE_EXTENSIONS = {".png", ".svg", ".pdf", ".jpg", ".jpeg"}
UNIVERSAL_EVENTS = {"SessionStart", "PreToolUse", "PostToolUse", "Stop"}

PATH_ARG_KEYS = (
    "path", "file_path", "filePath", "FilePath", "TargetFile", "AbsolutePath",
    "target_file", "Path", "file", "target", "notebook_path",
)
INLINE_CONTENT_KEYS = (
    "content", "Content", "CodeContent", "code_content", "contents", "text",
    "new_string", "newString", "ReplacementContent", "file_content", "fileContent", "body",
)
COMMAND_ARG_KEYS = ("CommandLine", "command", "cmd", "Command", "command_line")
EXPLICIT_OUTPUT_KEYS = (
    "safe_path", "safePath", "SafePath", "output", "output_path", "outputPath",
    "output_dir", "outputDir", "out", "OutFile", "OutDir",
)

# Construct path fragments so this public source contains no personal path literal.
HOME_SEGMENT = "/".join(["", "home", ""])
MACOS_USERS_SEGMENT = "/".join(["", "users", ""])
ROOT_PATH_SEGMENT = "/".join(["", "root", ""])
WSL_UNC_SEGMENT = "/".join(["", "", "wsl.localhost", ""])
WSL_UNC_WINDOWS_SEGMENT = "\\".join(["", "", "wsl.localhost", ""])
WINDOWS_USERS_PATTERN = re.compile(r"[a-z]:[\\/]+users[\\/]", re.IGNORECASE)
TILDE_PATH_PATTERN = re.compile(r"(?:^|[\s\"'])[~][\\/]")

SECRET_PATTERNS = tuple(
    re.compile(pattern, re.IGNORECASE)
    for pattern in (
        r"-----BEGIN [A-Z0-9 ]*PRIVATE KEY-----",
        r"\bAKIA[0-9A-Z]{16}\b",
        r"\bgh[pousr]_[A-Za-z0-9]{20,}\b",
        r"\bgithub_pat_[A-Za-z0-9_]{20,}\b",
        r"\bsk-[A-Za-z0-9_-]{16,}\b",
        r"\bxox[abprs]-[A-Za-z0-9-]{10,}\b",
        r"\bBearer\s+[A-Za-z0-9._~+/-]{20,}\b",
    )
)
ASSIGNMENT_SECRET_PATTERN = re.compile(
    r"\b(?:api[_-]?key|secret|password|passwd|token|access[_-]?key|auth[_-]?token|client[_-]?secret)\b"
    r"\s*[:=]\s*(?:\"([^\"]{8,})\"|'([^']{8,})'|([^\s\"'#,;]{12,}))",
    re.IGNORECASE,
)
COMMAND_OUTPUT_VALUE = r"(?:\"([^\"]+)\"|'([^']+)'|([^\s\"'|;&]+))"
COMMAND_REDIRECT_PATTERN = re.compile(r"(?:^|\s)\d?>>?\s*" + COMMAND_OUTPUT_VALUE)
COMMAND_OUTPUT_PATTERNS = (
    re.compile(
        r"(?:^|\s)(?:--output-dir|--output|--out-dir|--out|-o)(?:=|\s+)" + COMMAND_OUTPUT_VALUE,
        re.IGNORECASE,
    ),
)
EXPLICIT_COMMAND_OUTPUT_PATTERN = re.compile(
    r"(?:^|\s)(?:--output-dir|--output|--out-dir|--out|-o)(?:=|\s+)", re.IGNORECASE
)


def _decision(
    decision: str,
    message: str = "",
    code: str = "POLICY_ALLOW",
    context: list[Any] | None = None,
) -> dict[str, Any]:
    return {
        "schema_version": 1,
        "decision": decision,
        "message": message,
        "context": context or [],
        "code": code,
    }


def _allow(code: str = "POLICY_ALLOW") -> dict[str, Any]:
    return _decision("allow", code=code)


def _deny(message: str, code: str) -> dict[str, Any]:
    return _decision("deny", message, code)


def _continue(message: str, code: str, context: list[Any] | None = None) -> dict[str, Any]:
    return _decision("continue", message, code, context)


def _first_string(mapping: dict[str, Any], keys: tuple[str, ...]) -> str:
    if not isinstance(mapping, dict):
        return ""
    for key in keys:
        value = mapping.get(key)
        if isinstance(value, str) and value.strip():
            return value.strip()
    return ""


def _collect_strings(value: Any, depth: int = 0) -> list[str]:
    if depth > 6:
        return []
    if isinstance(value, str):
        return [value]
    if isinstance(value, list):
        result: list[str] = []
        for item in value[:200]:
            result.extend(_collect_strings(item, depth + 1))
        return result[:400]
    if isinstance(value, dict):
        result = []
        for item in list(value.values())[:200]:
            result.extend(_collect_strings(item, depth + 1))
        return result[:400]
    return []


def _looks_like_secret_value(value: str) -> bool:
    trimmed = value.strip()
    if len(trimmed) < 8 or re.match(r"^[$<{[]", trimmed):
        return False
    if re.match(r"^(?:process\.env|import\.meta\.env|os\.environ|env\.)", trimmed, re.IGNORECASE):
        return False
    if re.match(r"^(?:your|example|placeholder|changeme|change_me|redacted|none|null|todo)", trimmed, re.IGNORECASE):
        return False
    if re.fullmatch(r"[*xX._-]+", trimmed) or re.fullmatch(r"[A-Z0-9_]*ENV[A-Z0-9_]*", trimmed):
        return False
    return True


def _contains_secret(values: list[str]) -> bool:
    for value in values:
        if any(pattern.search(value) for pattern in SECRET_PATTERNS):
            return True
        for match in ASSIGNMENT_SECRET_PATTERN.finditer(value):
            candidate = next((group for group in match.groups() if group), "")
            if _looks_like_secret_value(candidate):
                return True
    return False


def _contains_personal_path(values: list[str]) -> bool:
    for value in values:
        lower = value.lower()
        if (
            HOME_SEGMENT in lower
            or MACOS_USERS_SEGMENT in lower
            or ROOT_PATH_SEGMENT in lower
            or WSL_UNC_SEGMENT in lower
            or WSL_UNC_WINDOWS_SEGMENT in lower
            or WINDOWS_USERS_PATTERN.search(value)
            or TILDE_PATH_PATTERN.search(value)
        ):
            return True
    return False


def _contains_wsl_unc(value: str) -> bool:
    lower = value.lower()
    return WSL_UNC_SEGMENT in lower or WSL_UNC_WINDOWS_SEGMENT in lower


def _collect_content_strings(value: Any, depth: int = 0) -> list[str]:
    """Collect inline content and commands without host-supplied target metadata."""
    if depth > 6:
        return []
    if isinstance(value, str):
        return [value]
    if isinstance(value, list):
        result: list[str] = []
        for item in value[:200]:
            result.extend(_collect_content_strings(item, depth + 1))
        return result[:400]
    if isinstance(value, dict):
        result = []
        for key, item in list(value.items())[:200]:
            if key not in PATH_ARG_KEYS and key not in EXPLICIT_OUTPUT_KEYS:
                result.extend(_collect_content_strings(item, depth + 1))
        return result[:400]
    return []


def _path_parts(value: str) -> tuple[str, ...]:
    return tuple(part for part in value.replace("\\", "/").split("/") if part)


def _resolve_path(value: str, workspace_root: str) -> Path:
    candidate = Path(value).expanduser()
    if not candidate.is_absolute() and workspace_root:
        candidate = Path(workspace_root) / candidate
    return candidate.resolve()


def _is_within(path: Path, root: Path) -> bool:
    try:
        path.relative_to(root)
        return True
    except ValueError:
        return False


def _is_safe_output(value: str, workspace_root: str) -> bool:
    if not value.strip():
        return False
    root = Path(workspace_root).resolve() if workspace_root else Path.cwd().resolve()
    target = _resolve_path(value, workspace_root)
    return _is_within(target, root / "skills-output" / "drawing")


def _is_plugin_path(value: str, workspace_root: str) -> bool:
    if _contains_wsl_unc(value):
        return False
    parts = tuple(part.lower() for part in _path_parts(value))
    if "diagram-drawing" in parts and any(
        part in {"plugins", "lib", "skills", "hooks", "harnesses"} for part in parts
    ):
        return True
    if not Path(value).is_absolute() or not workspace_root:
        return False
    plugin_root = Path(__file__).resolve().parent.parent
    workspace = Path(workspace_root).resolve()
    candidates = [plugin_root]
    if _is_within(plugin_root, workspace):
        candidates.append(plugin_root)
    else:
        candidates.append(workspace / "plugins" / "diagram-drawing")
    return any(_is_within(_resolve_path(value, workspace_root), candidate) for candidate in candidates)


def _is_plugin_artifact_target(value: str, diagram_context: bool) -> bool:
    parts = {part.lower() for part in _path_parts(value)}
    if parts & {".work", ".state", "skills-output"}:
        return True
    return _is_diagram_target(value, diagram_context)


def _has_explicit_output(tool_args: dict[str, Any]) -> bool:
    return any(
        isinstance(tool_args.get(key), str) and tool_args[key].strip()
        for key in EXPLICIT_OUTPUT_KEYS
    )


def _diagram_context(tool_args: dict[str, Any], command: str = "") -> bool:
    if re.search(r"\b(?:mmdc|diagram-(?:er|module|sequence|usecase))\b", command, re.IGNORECASE):
        return True
    content = _first_string(tool_args, INLINE_CONTENT_KEYS)
    return bool(re.search(
        r"\b(?:sequenceDiagram|flowchart|graph\s+(?:TD|TB|BT|RL|LR)|erDiagram|@startuml)\b",
        content,
        re.IGNORECASE,
    ))


def _is_diagram_target(value: str, diagram_context: bool) -> bool:
    extension = Path(value).suffix.lower()
    if extension in DIAGRAM_EXTENSIONS:
        return True
    if extension in IMAGE_EXTENSIONS:
        return diagram_context or "diagram" in Path(value).stem.lower()
    return False


def _session_start(_: dict[str, Any]) -> dict[str, Any]:
    missing = [command for command in REQUIRED_BINS if shutil.which(command) is None]
    if not missing:
        return _allow("ENV_OK")
    message = (
        "SessionStart: 图表运行环境缺少命令 "
        + ", ".join(missing)
        + "。请安装 uv 与 Mermaid CLI（npm install -g @mermaid-js/mermaid-cli）后重试。"
    )
    return _continue(message, "ENV_MISSING", [message])


def _pre_tool_use(request: dict[str, Any]) -> dict[str, Any]:
    tool_name = request.get("tool_name", "")
    if tool_name not in GUARDED_TOOLS:
        return _allow("TOOL_NOT_GUARDED")
    tool_args = request.get("tool_args") if isinstance(request.get("tool_args"), dict) else {}
    workspace_root = str(request.get("workspace_root") or "")
    content_values = _collect_content_strings(tool_args)
    if _contains_secret(content_values):
        return _deny("PreToolUse: 已阻断工具参数中的明文密钥或 Token。", "SECRET_DETECTED")

    explicit_output = _has_explicit_output(tool_args)
    if tool_name in WRITE_EDIT_TOOLS:
        target = str(request.get("file_path") or _first_string(tool_args, PATH_ARG_KEYS))
        if not target:
            return _allow("NO_WRITE_TARGET")
        is_diagram_ctx = _diagram_context(tool_args)
        if _contains_wsl_unc(target):
            return _deny("PreToolUse: 已阻断 WSL UNC 宿主专属路径。", "PERSONAL_PATH_DETECTED")
        is_plugin_target = _is_plugin_path(target, workspace_root)
        is_diagram_target = _is_diagram_target(target, is_diagram_ctx)
        if is_plugin_target or is_diagram_target:
            # Host-resolved absolute targets may legitimately live under the user's home.
            if _contains_personal_path(content_values):
                return _deny("PreToolUse: 已阻断个人路径字面量。", "PERSONAL_PATH_DETECTED")
        if is_plugin_target and _is_plugin_artifact_target(target, is_diagram_ctx):
            return _deny("PreToolUse: 禁止向插件目录写入图表或运行产物。", "PLUGIN_OUTPUT_FORBIDDEN")
        if (
            is_diagram_target
            and not explicit_output
            and not _is_safe_output(target, workspace_root)
        ):
            return _deny(
                "PreToolUse: 图表文件必须写入 skills-output/drawing/，或通过 --output/--out 显式指定。",
                "DIAGRAM_OUTPUT_UNSAFE",
            )
        return _allow("WRITE_TARGET_ALLOWED")

    command = _first_string(tool_args, COMMAND_ARG_KEYS)
    if not command:
        return _allow("EMPTY_COMMAND")
    diagram_context = _diagram_context(tool_args, command)
    if diagram_context:
        if _contains_personal_path([command]):
            return _deny("PreToolUse: 已阻断图表命令中的个人路径字面量。", "PERSONAL_PATH_DETECTED")
        if _contains_wsl_unc(command):
            return _deny("PreToolUse: 已阻断 WSL UNC 宿主专属路径。", "PERSONAL_PATH_DETECTED")
    command_has_output = bool(EXPLICIT_COMMAND_OUTPUT_PATTERN.search(command))
    command_outputs = [(pattern, True) for pattern in COMMAND_OUTPUT_PATTERNS]
    command_outputs.append((COMMAND_REDIRECT_PATTERN, False))
    for pattern, is_explicit_output in command_outputs:
        for match in pattern.finditer(command):
            target = next((group for group in match.groups() if group), "").strip()
            if not target or re.match(r"^[&0-9-]", target):
                continue
            if _is_plugin_path(target, workspace_root):
                if _contains_personal_path([command]):
                    return _deny("PreToolUse: 已阻断插件写入命令中的个人路径字面量。", "PERSONAL_PATH_DETECTED")
                if _is_plugin_artifact_target(target, diagram_context):
                    return _deny("PreToolUse: 禁止向插件目录写入图表或运行产物。", "PLUGIN_OUTPUT_FORBIDDEN")
            if (
                _is_diagram_target(target, diagram_context)
                and is_explicit_output
                and (explicit_output or command_has_output)
            ):
                continue
            if _is_diagram_target(target, diagram_context) and not _is_safe_output(target, workspace_root):
                return _deny(
                    "PreToolUse: 图表文件必须写入 skills-output/drawing/，或通过 --output/--out 显式指定。",
                    "DIAGRAM_OUTPUT_UNSAFE",
                )
    return _allow("COMMAND_ALLOWED")


def _validate_mermaid(text: str) -> tuple[bool, str]:
    lines = text.splitlines()
    index = 0
    while index < len(lines):
        line = lines[index].strip()
        if not line or line.startswith("%%"):
            index += 1
            continue
        if line == "---":
            index += 1
            while index < len(lines) and lines[index].strip() != "---":
                index += 1
            if index >= len(lines):
                return False, "Mermaid frontmatter is not closed"
            index += 1
            continue
        break
    if index >= len(lines):
        return False, "missing Mermaid diagram header"
    first = lines[index].strip()
    generic = re.match(r"^(?:graph|flowchart)(?:\s+(?:TB|TD|BT|RL|LR))?\b", first, re.IGNORECASE)
    known = re.match(
        r"^(?:sequenceDiagram|classDiagram(?:-v2)?|stateDiagram(?:-v2)?|erDiagram|journey|gantt|pie|"
        r"gitGraph|mindmap|timeline|quadrantChart|requirementDiagram|C4Context|C4Container|C4Component|"
        r"C4Dynamic|C4Deployment|sankey-beta|xychart-beta|block-beta|packet-beta|architecture-beta|zenuml)\b",
        first,
    )
    return (True, "") if generic or known else (False, "first line is not a valid Mermaid diagram header")


def _validate_plantuml(text: str) -> tuple[bool, str]:
    trimmed = text.strip()
    if not re.match(r"^@startuml\b", trimmed, re.IGNORECASE):
        return False, "missing @startuml marker"
    if not re.search(r"@enduml\b", trimmed, re.IGNORECASE):
        return False, "missing @enduml marker"
    if not re.search(r"@enduml\s*$", trimmed, re.IGNORECASE):
        return False, "@enduml must be the closing marker"
    return True, ""


def _validate_d2(text: str) -> tuple[bool, str]:
    meaningful = [line.strip() for line in text.splitlines() if line.strip() and not line.strip().startswith("#")]
    if not meaningful:
        return False, "D2 content is empty"
    if meaningful[0].startswith("```"):
        return False, "D2 content contains a Markdown code fence"
    depth = 0
    for character in text:
        if character == "{":
            depth += 1
        elif character == "}":
            depth -= 1
            if depth < 0:
                return False, "D2 braces are unbalanced"
    return (True, "") if depth == 0 else (False, "D2 braces are not closed")


def _post_tool_use(request: dict[str, Any]) -> dict[str, Any]:
    tool_args = request.get("tool_args") if isinstance(request.get("tool_args"), dict) else {}
    file_path = str(request.get("file_path") or _first_string(tool_args, PATH_ARG_KEYS))
    if not file_path:
        return _allow("NO_WRITE_TARGET")
    extension = Path(file_path).suffix.lower()
    if extension not in {".mmd", ".puml", ".plantuml", ".d2"}:
        return _allow("DIAGRAM_CHECK_NOT_APPLICABLE")
    content = _first_string(tool_args, INLINE_CONTENT_KEYS)
    if not content:
        workspace_root = str(request.get("workspace_root") or "")
        try:
            content = _resolve_path(file_path, workspace_root).read_text(encoding="utf-8")
        except (OSError, UnicodeError):
            message = f"PostToolUse: 无法读取图表文件 {Path(file_path).name}，已跳过语法校验。"
            return _continue(message, "DIAGRAM_READ_FAILED", [message])
    text = content.lstrip("\ufeff")
    if not text.strip():
        valid, reason = False, "file content is empty"
    elif extension == ".mmd":
        valid, reason = _validate_mermaid(text)
    elif extension in {".puml", ".plantuml"}:
        valid, reason = _validate_plantuml(text)
    else:
        valid, reason = _validate_d2(text)
    if not valid:
        message = f"PostToolUse: 图表语法校验失败（{Path(file_path).name}）：{reason}。"
        return _continue(message, "DIAGRAM_SYNTAX_INVALID", [message])
    return _allow("DIAGRAM_SYNTAX_OK")


def _flag_is_true(value: Any) -> bool:
    if value is True:
        return True
    if isinstance(value, (int, float)):
        return value > 0
    if isinstance(value, str):
        return value.strip().lower() not in {"", "false", "0", "no"}
    if isinstance(value, list):
        return bool(value)
    return False


def _stop(request: dict[str, Any]) -> dict[str, Any]:
    tool_args = request.get("tool_args") if isinstance(request.get("tool_args"), dict) else {}
    values = {**request, **tool_args}
    incomplete_keys = (
        "incomplete", "incomplete_artifact", "incompleteArtifact", "incompleteArtifacts", "incomplete_artifacts",
    )
    check_keys = ("check_requested", "checkRequested", "requires_check", "requiresCheck", "check")
    flagged = any(_flag_is_true(values.get(key)) for key in incomplete_keys)
    requested = any(_flag_is_true(values.get(key)) for key in check_keys)
    if flagged or requested:
        message = "Stop: 检测到未完成图表或待校验标记，请完成图表校验后再结束。"
        return _continue(message, "COMPLETION_REQUIRED", [message])
    return _allow("STOP_ALLOWED")


def evaluate_policy(request: dict[str, Any]) -> dict[str, Any]:
    """Evaluate one normalized request; unexpected failures fail open."""
    event = request.get("event") if isinstance(request, dict) else None
    if event not in UNIVERSAL_EVENTS:
        return _allow("EVENT_NOT_APPLICABLE")
    handlers = {
        "SessionStart": _session_start,
        "PreToolUse": _pre_tool_use,
        "PostToolUse": _post_tool_use,
        "Stop": _stop,
    }
    try:
        return handlers[event](request)
    except Exception:
        message = "Hook diagnostic: Core guard failed open; policy evaluation was unavailable."
        return _continue(message, "GUARD_FAIL_OPEN", [message])


def read_request(stream: Any = None) -> dict[str, Any]:
    """Read and validate one schema_version 1 normalized request."""
    source = stream if stream is not None else sys.stdin
    try:
        request = json.load(source)
    except (json.JSONDecodeError, UnicodeError, OSError) as exc:
        raise ValueError("guard 请求必须是单个合法 JSON 对象") from exc
    if not isinstance(request, dict) or request.get("schema_version") != 1:
        raise ValueError("guard 请求必须包含 schema_version: 1")
    if request.get("event") not in UNIVERSAL_EVENTS:
        raise ValueError("guard 请求事件必须属于四个通用事件")
    return request


def main(argv: list[str] | None = None) -> int:
    """Run the guard subcommand and always emit one JSON envelope."""
    import argparse

    parser = argparse.ArgumentParser(description="执行图表插件通用 Hook 策略")
    parser.add_argument("--event", required=True, choices=sorted(UNIVERSAL_EVENTS))
    parser.add_argument("--json", action="store_true", help="输出 JSON 信封（默认行为）")
    args = parser.parse_args(argv)
    try:
        request = read_request()
        request["event"] = args.event
        result = evaluate_policy(request)
    except ValueError as exc:
        print(json.dumps({
            "status": "error",
            "data": _decision("deny", str(exc), "INVALID_GUARD_REQUEST"),
            "error": {"code": "INVALID_GUARD_REQUEST", "message": str(exc)},
        }, ensure_ascii=False, separators=(",", ":")))
        return 2
    # Valid policy evaluation (including decision="deny") exits 0 so runner.mjs
    # forwards the envelope; each host adapter translates deny to its wire format.
    print(json.dumps({"status": "ok", "data": result}, ensure_ascii=False, separators=(",", ":")))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
