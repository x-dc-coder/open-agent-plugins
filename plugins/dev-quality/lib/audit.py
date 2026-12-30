"""Standard-library, read-only test-quality audit rules."""

from __future__ import annotations

import ast
import re
from pathlib import Path
from typing import Any

MAX_BYTES = 262144
SKIP_DIRS = {".git", ".venv", "node_modules", "__pycache__", "skills-output", "archive", ".dist"}
_TEST_SUFFIXES = (".test.mjs", ".test.js", ".test.ts", ".spec.mjs", ".spec.js", ".spec.ts")
_ISSUE_NAME = re.compile(r"^test_issue\d+", re.IGNORECASE)
_COUNT_NAMES = re.compile(r"plugin|skill|mcp|pattern|entr(?:y|ies)", re.IGNORECASE)
_SUBPROCESS_CALLS = {"run", "Popen", "check_call", "check_output", "call", "system"}


def is_test_file(path: Path) -> bool:
    name = path.name
    return name.endswith(".py") and (name.startswith("test_") or name.endswith("_test.py")) or name.endswith(_TEST_SUFFIXES)


def _finding(code: str, severity: str, message: str, line: int) -> dict[str, Any]:
    return {"code": code, "severity": severity, "message": message, "line": line}


def _call_name(node: ast.AST) -> str:
    if isinstance(node, ast.Name):
        return node.id
    if isinstance(node, ast.Attribute):
        return node.attr
    return ""


def _strings(node: ast.AST | None) -> list[str]:
    if isinstance(node, (ast.List, ast.Tuple, ast.Set)):
        return [item.value for item in node.elts if isinstance(item, ast.Constant) and isinstance(item.value, str)]
    if isinstance(node, ast.Constant) and isinstance(node.value, str):
        return [node.value]
    return []


def _nested_suite(values: list[str]) -> bool:
    lowered = [value.lower().replace("\\", "/") for value in values]
    if not lowered:
        return False
    first = Path(lowered[0]).name
    if first in {"npm", "npm.cmd", "yarn", "pnpm"} and any(value in {"test", "test:unit", "test:ci"} for value in lowered[1:]):
        return True
    if first in {"node", "node.exe"} and "--test" in lowered:
        return True
    if first in {"pytest", "pytest.exe", "py.test"}:
        positional = [value for value in lowered[1:] if not value.startswith("-")]
        return not positional
    return False


def _copy_host_env(tree: ast.FunctionDef | ast.AsyncFunctionDef) -> set[int]:
    lines: set[int] = set()
    copies = [node for node in ast.walk(tree) if isinstance(node, ast.Call)
              and isinstance(node.func, ast.Attribute) and node.func.attr == "copy"
              and isinstance(node.func.value, ast.Attribute) and node.func.value.attr == "environ"
              and isinstance(node.func.value.value, ast.Name) and node.func.value.value.id == "os"]
    if not copies:
        return lines
    safe = False
    for node in ast.walk(tree):
        if isinstance(node, ast.Assign) and isinstance(node.value, ast.Dict):
            targets = {target.id for target in node.targets if isinstance(target, ast.Name)}
            if targets & {"env", "environment"}:
                safe = True
        if isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute) and node.func.attr == "pop":
            if isinstance(node.func.value, ast.Name) and node.func.value.id in {"env", "environment"}:
                safe = safe or bool(node.args and isinstance(node.args[0], ast.Constant) and node.args[0].value == "PATH")
    if not safe:
        lines.update(node.lineno for node in copies)
    return lines


def _python_findings(source: str) -> list[dict[str, Any]]:
    try:
        tree = ast.parse(source)
    except (SyntaxError, ValueError):
        return []
    findings: list[dict[str, Any]] = []
    lines = source.splitlines()
    test_calls: set[int] = set()
    for node in ast.walk(tree):
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
            if node.name.startswith("test_"):
                test_calls.update(id(child) for child in ast.walk(node) if isinstance(child, ast.Call))
            findings.extend(_finding("DQ-P0-HOST-ENV", "error", "测试进程继承了完整宿主环境；请构造最小白名单或清除 PATH。", line)
                            for line in sorted(_copy_host_env(node)))
        if isinstance(node, ast.Call) and id(node) in test_calls and _call_name(node.func) in _SUBPROCESS_CALLS:
            argument = node.args[0] if node.args else next((kw.value for kw in node.keywords if kw.arg == "args"), None)
            if _nested_suite(_strings(argument)):
                findings.append(_finding("DQ-P0-NESTED-SUITE", "error", "测试函数内不应启动兄弟测试套件；请在外层统一运行。", node.lineno))
        if isinstance(node, ast.Assert) and isinstance(node.test, ast.Compare):
            compare = node.test
            if (len(compare.ops) == 1 and isinstance(compare.ops[0], ast.Eq)
                    and isinstance(compare.left, ast.Call) and _call_name(compare.left.func) == "len"
                    and compare.left.args and isinstance(compare.left.args[0], ast.Name)
                    and _COUNT_NAMES.search(compare.left.args[0].id)
                    and isinstance(compare.comparators[0], ast.Constant) and isinstance(compare.comparators[0].value, int)):
                findings.append(_finding("DQ-W-HARDCODED-COUNT", "warn", "避免硬编码全局集合数量；请断言具体契约。", node.lineno))
        if isinstance(node, ast.Call) and _call_name(node.func) == "sleep" and isinstance(node.func, ast.Attribute):
            value = node.func.value
            if isinstance(value, ast.Name) and value.id == "time" and node.args and isinstance(node.args[0], ast.Constant):
                if isinstance(node.args[0].value, (int, float)) and node.args[0].value >= 1:
                    findings.append(_finding("DQ-W-LONG-SLEEP", "warn", "测试中的长休眠容易造成抖动；请使用条件等待。", node.lineno))
    if len(lines) > 400:
        tests = [node for node in ast.walk(tree) if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)) and node.name.startswith("test_")]
        if len(tests) >= 6 and "parametrize" not in source:
            findings.append(_finding("DQ-W-LARGE-NO-PARAM", "warn", "大型测试文件未参数化；请按行为合并重复用例。", tests[0].lineno))
    return findings


def _js_findings(source: str) -> list[dict[str, Any]]:
    findings: list[dict[str, Any]] = []
    lines = source.splitlines()
    in_env = False
    for number, line in enumerate(lines, 1):
        if re.search(r"\benv\s*[:=]\s*\{", line):
            in_env = True
        if in_env and re.search(r"\bPATH\s*:\s*process\.env\.PATH\b", line):
            findings.append(_finding("DQ-P0-HOST-ENV", "error", "子进程直接继承宿主 PATH；请显式构造最小环境。", number))
        if line.count("}") > line.count("{"):
            in_env = False
        for match in re.finditer(r"\bsetTimeout\s*\([^,]+,\s*(\d+)\s*\)", line):
            if int(match.group(1)) >= 1000:
                findings.append(_finding("DQ-W-LONG-SLEEP", "warn", "测试中的长定时器容易造成抖动；请使用条件等待。", number))
    return findings


def audit_file(path: Path, *, max_bytes: int = MAX_BYTES) -> dict[str, Any]:
    result: dict[str, Any] = {"path": str(path), "findings": [], "scanned": False, "skipped": False}
    if not is_test_file(path):
        return result
    try:
        if path.stat().st_size > max_bytes:
            result["skipped"] = True
            return result
        raw = path.read_bytes()
    except OSError:
        result["skipped"] = True
        return result
    try:
        source = raw.decode("utf-8")
    except UnicodeDecodeError:
        result["skipped"] = True
        return result
    result["scanned"] = True
    findings = _python_findings(source) if path.suffix == ".py" else _js_findings(source)
    if _ISSUE_NAME.match(path.name):
        findings.append(_finding("DQ-W-ISSUE-FILENAME", "warn", "请以行为命名测试，不要把 Issue 编号作为文件名前缀。", 1))
    result["findings"] = sorted(findings, key=lambda row: (row["line"], row["code"]))
    return result


def audit_paths(paths: list[Path], *, strict: bool = False) -> dict[str, Any]:
    files: list[Path] = []
    seen: set[Path] = set()
    for path in paths:
        candidates = path.rglob("*") if path.is_dir() else [path]
        for candidate in candidates:
            if any(part in SKIP_DIRS for part in candidate.parts) or not candidate.is_file():
                continue
            if candidate not in seen:
                seen.add(candidate)
                files.append(candidate)
    rows = [audit_file(candidate) for candidate in sorted(files) if is_test_file(candidate)]
    findings = [{**finding, "path": row["path"]} for row in rows for finding in row["findings"]]
    blocking = sum(item["severity"] == "error" or strict for item in findings)
    return {
        "files_scanned": sum(row["scanned"] for row in rows),
        "findings": findings,
        "error_count": sum(item["severity"] == "error" for item in findings),
        "warning_count": sum(item["severity"] == "warn" for item in findings),
        "blocking_count": blocking,
        "skipped_files": [row["path"] for row in rows if row["skipped"]],
    }
