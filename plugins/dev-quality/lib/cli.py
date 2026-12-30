"""Single standard-library CLI for test audits and Hook decisions."""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path
from typing import Any

_PLUGIN_ROOT = Path(__file__).resolve().parent.parent
if str(_PLUGIN_ROOT) not in sys.path:
    sys.path.insert(0, str(_PLUGIN_ROOT))

from lib.audit import audit_paths
from lib.guard import evaluate


class CliError(Exception):
    def __init__(self, message: str, code: str = "INPUT_ERROR", status: int = 2, details: Any = None):
        super().__init__(message)
        self.code = code
        self.status = status
        self.details = details


class Parser(argparse.ArgumentParser):
    def error(self, message: str) -> None:
        raise CliError(message, "USAGE_ERROR")


def build_parser() -> argparse.ArgumentParser:
    parser = Parser(
        prog="python -m lib.cli",
        description="dev-quality：只读测试体检与观察型四事件 Hook",
        epilog="退出码：0 无阻断违例；2 参数或输入错误；3 存在阻断违例；5 内部或读取失败。",
    )
    commands = parser.add_subparsers(dest="command", required=True)
    audit = commands.add_parser("audit-tests", help="只读体检测试文件", epilog="退出码：0 通过；2 输入错误；3 存在 error（--strict 时含 warn）；5 内部或读取失败。")
    audit.add_argument("paths", nargs="*", metavar="PATH", help="默认扫描当前目录")
    audit.add_argument("--json", action="store_true", help="stdout 输出单一 JSON 信封")
    audit.add_argument("--strict", action="store_true", help="将 warn 也视为阻断违例")
    guard = commands.add_parser("guard", help="读取规范化 Hook JSON stdin，输出裸决策 JSON")
    guard.add_argument("--event", choices=("SessionStart", "PreToolUse", "PostToolUse", "Stop"))
    guard.add_argument("--json", action="store_true", help="兼容参数；输出始终为裸 JSON")
    return parser


def _audit(args: argparse.Namespace) -> tuple[dict[str, Any], int]:
    paths = [Path(value) for value in args.paths] if args.paths else [Path.cwd()]
    for path in paths:
        if not path.exists():
            raise CliError(f"路径不存在：{path}")
    payload = audit_paths(paths, strict=args.strict)
    return payload, 3 if payload["blocking_count"] else 0


def _guard(args: argparse.Namespace) -> tuple[dict[str, Any], int]:
    try:
        request = json.loads(sys.stdin.read())
    except (OSError, UnicodeError, json.JSONDecodeError):
        return {"decision": "continue", "message": "Hook diagnostic: invalid JSON input.", "code": "HOOK_FAIL_OPEN"}, 0
    if args.event and isinstance(request, dict):
        request = {**request, "event": args.event}
    return evaluate(request), 0


def _json_error(exc: Exception, json_mode: bool) -> None:
    code = getattr(exc, "code", "INTERNAL_ERROR")
    error: dict[str, Any] = {"code": code, "message": str(exc)}
    details = getattr(exc, "details", None)
    if details is not None:
        error["details"] = details
    payload = {"status": "error", "error": error}
    if json_mode:
        print(json.dumps(payload, ensure_ascii=False, separators=(",", ":")))
    else:
        print(f"错误 [{code}]: {exc}", file=sys.stderr)


def main(argv: list[str] | None = None) -> int:
    arguments = list(sys.argv[1:] if argv is None else argv)
    json_mode = "--json" in arguments
    try:
        args = build_parser().parse_args(arguments)
        if args.command == "guard":
            payload, status = _guard(args)
            print(json.dumps(payload, ensure_ascii=False, separators=(",", ":")))
            return status
        payload, status = _audit(args)
        if json_mode:
            if status == 3:
                _json_error(CliError("发现阻断性测试质量违例。", "TEST_QUALITY_FINDINGS", 3, details=payload), True)
            else:
                print(json.dumps({"status": "ok", "data": payload}, ensure_ascii=False, separators=(",", ":")))
        else:
            print(f"扫描测试文件：{payload['files_scanned']}；error={payload['error_count']}；warn={payload['warning_count']}；跳过={len(payload['skipped_files'])}")
            for row in payload["findings"]:
                print(f"{row['code']} [{row['severity']}] {row['message']}", file=sys.stderr)
        return status
    except CliError as exc:
        _json_error(exc, json_mode)
        return exc.status
    except (OSError, UnicodeError) as exc:
        _json_error(CliError("测试体检读取失败。", "READ_ERROR", 5), json_mode)
        return 5
    except Exception:
        _json_error(CliError("测试体检遇到内部错误。", "INTERNAL_ERROR", 5), json_mode)
        return 5


if __name__ == "__main__":
    raise SystemExit(main())
