"""Unified standard-library-first CLI for diagram generation and hooks."""

from __future__ import annotations

import argparse
import importlib
import json
import shutil
import subprocess
import sys
from pathlib import Path
from typing import Any

# Support direct script invocation from any user working directory (`python <plugin-root>/lib/cli.py`).
_PLUGIN_ROOT = Path(__file__).resolve().parent.parent
if str(_PLUGIN_ROOT) not in sys.path:
    sys.path.insert(0, str(_PLUGIN_ROOT))

EXIT_OK = 0
EXIT_USAGE = 2
EXIT_VALIDATION = 3
EXIT_DEPENDENCY = 5

EXIT_CODES = """稳定退出码：
  0  成功（guard 子命令合法策略求值含 deny 亦返回 0，由 JSON 信封承载决策）
  2  用法错误或输入错误
  3  校验失败
  5  外部依赖缺失或内部错误
"""


class CliError(Exception):
    """Base class for errors that have a stable CLI exit code."""

    exit_code = EXIT_DEPENDENCY
    code = "INTERNAL_ERROR"

    def __init__(self, message: str):
        super().__init__(message)
        self.message = message


class InputError(CliError):
    exit_code = EXIT_USAGE
    code = "INPUT_ERROR"


class ValidationError(CliError):
    exit_code = EXIT_VALIDATION
    code = "VALIDATION_FAILED"


class DependencyError(CliError):
    exit_code = EXIT_DEPENDENCY
    code = "DEPENDENCY_ERROR"


class DiagramArgumentParser(argparse.ArgumentParser):
    """Convert argument failures into JSON-aware stable exit code 2."""

    def error(self, message: str) -> None:
        raise InputError(message)


def _add_common_output_arguments(parser: argparse.ArgumentParser, keep_work: bool = True) -> None:
    parser.add_argument("--output", "--out", dest="output", help="显式输出文件或目录")
    if keep_work:
        parser.add_argument("--keep-work", action="store_true", help="保留 .work/ 中间产物")
    parser.add_argument("--json", action="store_true", help="stdout 仅输出单个 JSON 信封")


def build_parser() -> argparse.ArgumentParser:
    parser = DiagramArgumentParser(
        prog="python -m lib.cli",
        description="图表生成、环境检查与通用 Hook 策略统一入口",
        epilog=EXIT_CODES,
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )
    subparsers = parser.add_subparsers(dest="command", required=True)

    er = subparsers.add_parser("er", help="从 SQL DDL 生成 ER 图", epilog=EXIT_CODES)
    er.add_argument("--sql-file", required=True)
    er.add_argument("--dialect", default="mysql")
    er.add_argument("--scale", type=int, default=4)
    er.add_argument("--downsample", action="store_true")
    _add_common_output_arguments(er)

    module = subparsers.add_parser("module", help="从 JSON 生成模块图", epilog=EXIT_CODES)
    module.add_argument("--json-file", required=True)
    module.add_argument("--scale", type=int)
    module.add_argument("--downsample", action="store_true")
    module.add_argument("--no-auto-crop", action="store_true")
    module.add_argument("--safe-margin", type=int, default=24)
    _add_common_output_arguments(module)

    sequence = subparsers.add_parser("sequence", help="从 JSON 或 Mermaid 生成时序图", epilog=EXIT_CODES)
    source = sequence.add_mutually_exclusive_group(required=True)
    source.add_argument("--json-file")
    source.add_argument("--mmd-file")
    sequence.add_argument("--scale", type=int, default=2)
    sequence.add_argument("--bg", default="white")
    sequence.add_argument("--format", choices=("png", "svg"), default="png")
    _add_common_output_arguments(sequence)

    usecase = subparsers.add_parser("usecase", help="从 JSON 生成用例图", epilog=EXIT_CODES)
    usecase.add_argument("--json-file", required=True)
    usecase.add_argument("--scale", type=int)
    usecase.add_argument("--downsample", action="store_true")
    usecase.add_argument("--safe-margin", type=int, default=24)
    _add_common_output_arguments(usecase)

    env_check = subparsers.add_parser("env-check", help="检查 uv 与 mmdc", epilog=EXIT_CODES)
    env_check.add_argument("--json", action="store_true")

    guard = subparsers.add_parser("guard", help="执行四事件 Hook 策略", epilog=EXIT_CODES)
    guard.add_argument("--event", required=True, choices=("SessionStart", "PreToolUse", "PostToolUse", "Stop"))
    guard.add_argument("--json", action="store_true", help="输出 JSON 信封（默认行为）")
    return parser


def _read_json(path_value: str) -> Any:
    path = Path(path_value)
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except FileNotFoundError as exc:
        raise InputError(f"输入文件不存在：{path}") from exc
    except (OSError, UnicodeError, json.JSONDecodeError) as exc:
        raise InputError(f"无法读取 JSON 输入：{path}") from exc


def _read_text(path_value: str) -> str:
    path = Path(path_value)
    try:
        return path.read_text(encoding="utf-8")
    except FileNotFoundError as exc:
        raise InputError(f"输入文件不存在：{path}") from exc
    except (OSError, UnicodeError) as exc:
        raise InputError(f"无法读取文本输入：{path}") from exc


def _validate_scale(scale: int | None) -> None:
    if scale is not None and scale <= 0:
        raise InputError("--scale 必须为正整数")


def _load_render_module(helper: str, module_name: str) -> Any:
    scripts_root = Path(__file__).resolve().parent.parent / "skills" / "diagram" / "scripts"
    helper_dir = scripts_root / helper
    sys.path.insert(0, str(helper_dir))
    try:
        return importlib.import_module(f"scripts.{module_name}")
    except ImportError as exc:
        raise DependencyError(f"无法加载 {helper} 渲染模块：{exc}") from exc
    finally:
        sys.path.pop(0)


def _render_png(helper: str, module_name: str, function_name: str, kwargs: dict[str, Any]) -> bytes:
    module = _load_render_module(helper, module_name)
    try:
        result = getattr(module, function_name)(**kwargs)
    except (ValueError, TypeError, KeyError) as exc:
        raise ValidationError(f"图表输入校验失败：{exc}") from exc
    except Exception as exc:
        raise DependencyError(f"图表渲染失败：{exc}") from exc
    if not isinstance(result, (bytes, bytearray)):
        raise DependencyError("渲染器未返回 PNG 字节数据")
    return bytes(result)


def _commit_plan(plan: Any, payload: bytes, json_mode: bool) -> dict[str, Any]:
    from lib.output import atomic_write_bytes

    try:
        output_path = atomic_write_bytes(plan.primary, payload)
    except OSError as exc:
        raise DependencyError(f"写入最终产物失败：{exc}") from exc
    if not json_mode:
        print(f"Generated: {output_path}")
    data: dict[str, Any] = {"output": str(output_path), "lifecycle": "final"}
    if plan.companion is not None:
        data["companion"] = str(plan.companion)
        data["companion_lifecycle"] = "companion"
    return data


def _run_er(args: argparse.Namespace) -> dict[str, Any]:
    from lib.output import plan_output

    _validate_scale(args.scale)
    sql_text = _read_text(args.sql_file)
    module = _load_render_module("diagram-er", "parser")
    try:
        model = module.ddl_to_model(sql_text, dialect=args.dialect)
    except Exception as exc:
        raise ValidationError(f"SQL DDL 校验失败：{exc}") from exc
    renderer = _load_render_module("diagram-er", "renderer")
    try:
        png = renderer.render_diagram_png(model, scale=args.scale, downsample_output=args.downsample)
    except Exception as exc:
        raise DependencyError(f"ER 图渲染失败：{exc}") from exc
    plan = plan_output("diagram-er", "er-diagram.png", explicit=args.output)
    return _commit_plan(plan, bytes(png), args.json)


def _run_module(args: argparse.Namespace) -> dict[str, Any]:
    from lib.output import plan_output

    _validate_scale(args.scale)
    data = _read_json(args.json_file)
    if not isinstance(data, dict):
        raise ValidationError("模块图 JSON 顶层必须是对象")
    kwargs: dict[str, Any] = {
        "auto_crop": not args.no_auto_crop,
        "safe_margin": max(0, args.safe_margin),
        "downsample_output": args.downsample,
    }
    if args.scale is not None:
        kwargs["scale"] = args.scale
    png = _render_png("diagram-module", "module", "render_module_diagram", {"model": data, **kwargs})
    plan = plan_output("diagram-module", "module-diagram.png", explicit=args.output)
    return _commit_plan(plan, png, args.json)


def _json_to_mermaid(data: dict[str, Any]) -> str:
    """Convert sequence JSON into Mermaid sequenceDiagram source."""
    lines = [
        "%%{init: {'themeVariables': { 'fontFamily': 'SimSun, Noto Serif CJK SC, serif', 'fontSize': '12px'}}}%%",
        "sequenceDiagram",
    ]
    for participant in data.get("participants", []):
        participant_type = participant.get("type", "participant")
        name = participant["name"]
        if participant_type == "actor":
            lines.append(f"    actor {name}")
        elif participant_type == "database":
            lines.append(f"    participant {name} as database")
        else:
            lines.append(f"    participant {name}")

    active_stack: dict[str, int] = {}
    for message in data.get("messages", []):
        source = message["from"]
        destination = message["to"]
        text = message.get("text", "")
        arrow = "-->>" if message.get("dashed", False) else "->>"
        if source == destination:
            lines.append(f"    activate {source}")
            lines.append(f"    {source}{arrow}{source}: {text}")
        else:
            lines.append(f"    {source}{arrow}{destination}: {text}")
        if message.get("activate", False):
            lines.append(f"    activate {destination}")
            active_stack[destination] = active_stack.get(destination, 0) + 1
        if message.get("deactivate", False):
            target = source
            if active_stack.get(target, 0) > 0:
                lines.append(f"    deactivate {target}")
                active_stack[target] -= 1
        if message.get("note", ""):
            lines.append(f"    Note over {source},{destination}: {message['note']}")
    for name, count in active_stack.items():
        lines.extend(f"    deactivate {name}" for _ in range(count))
    title = data.get("title", "")
    if title:
        lines.insert(0, f"---\ntitle: {title}\n---")
    return "\n".join(lines) + "\n"


def _render_mmd(
    mmd_text: str,
    output_path: str,
    work_directory: Path,
    bg: str = "white",
    scale: int = 2,
    fmt: str = "png",
) -> None:
    """Render Mermaid through mmdc using only run-scoped work files."""
    from lib.output import atomic_write_text

    if shutil.which("mmdc") is None:
        raise DependencyError(
            "缺少外部依赖 mmdc。请先安装 Node.js 与 Mermaid CLI：npm install -g @mermaid-js/mermaid-cli"
        )
    mmd_path = work_directory / "sequence-render.mmd"
    atomic_write_text(mmd_path, mmd_text)
    command = ["mmdc", "-i", str(mmd_path), "-o", str(output_path), "-e", fmt]
    if fmt == "png":
        command.extend(["-b", bg, "-s", str(scale)])
    try:
        result = subprocess.run(command, capture_output=True, text=True, encoding="utf-8", errors="replace")
    except OSError as exc:
        raise DependencyError(f"无法执行 mmdc：{exc}") from exc
    if result.returncode != 0:
        detail = (result.stderr or result.stdout or "unknown error").strip()
        raise DependencyError(f"mmdc 渲染失败：{detail[:1000]}")


def _run_sequence(args: argparse.Namespace) -> dict[str, Any]:
    from lib.output import atomic_write_bytes, atomic_write_text, plan_output, work_session

    _validate_scale(args.scale)
    default_name = f"sequence-diagram.{args.format}"
    generated_source = args.json_file is not None
    plan = plan_output(
        "diagram-sequence",
        default_name,
        explicit=args.output,
        companion_name=f"{Path(default_name).stem}.mmd" if generated_source else None,
    )
    mmd_text = ""
    if args.json_file:
        data = _read_json(args.json_file)
        if not isinstance(data, dict):
            raise ValidationError("时序图 JSON 顶层必须是对象")
        try:
            mmd_text = _json_to_mermaid(data)
        except (KeyError, TypeError) as exc:
            raise ValidationError(f"时序图 JSON 校验失败：{exc}") from exc
    else:
        mmd_text = _read_text(args.mmd_file)
        if not mmd_text.strip():
            raise ValidationError("Mermaid 输入内容为空")

    with work_session(keep_work=args.keep_work) as work_directory:
        rendered_path = work_directory / f"sequence-render.{args.format}"
        _render_mmd(mmd_text, str(rendered_path), work_directory, bg=args.bg, scale=args.scale, fmt=args.format)
        try:
            payload = rendered_path.read_bytes()
        except OSError as exc:
            raise DependencyError(f"mmdc 未生成可读取的产物：{exc}") from exc
        if plan.companion is not None:
            atomic_write_text(plan.companion, mmd_text)
        data = _commit_plan(plan, payload, args.json)
        data["work"] = str(work_directory)
        data["work_retained"] = bool(args.keep_work)
        return data


def _run_usecase(args: argparse.Namespace) -> dict[str, Any]:
    from lib.output import plan_output

    _validate_scale(args.scale)
    data = _read_json(args.json_file)
    if not isinstance(data, dict):
        raise ValidationError("用例图 JSON 顶层必须是对象")
    kwargs: dict[str, Any] = {
        "auto_crop": not getattr(args, "no_auto_crop", False),
        "safe_margin": max(0, args.safe_margin),
        "downsample_output": args.downsample,
    }
    if args.scale is not None:
        kwargs["scale"] = args.scale
    png = _render_png("diagram-usecase", "usecase", "render_usecase_diagram", {"model": data, **kwargs})
    plan = plan_output("diagram-usecase", "usecase-diagram.png", explicit=args.output)
    return _commit_plan(plan, png, args.json)


def _env_check(json_mode: bool) -> int:
    from lib.guard import REQUIRED_BINS

    missing = [command for command in REQUIRED_BINS if shutil.which(command) is None]
    data = {"ok": not missing, "required_bins": list(REQUIRED_BINS), "missing": missing}
    if json_mode:
        envelope: dict[str, Any] = {"status": "ok", "data": data}
        if missing:
            envelope["status"] = "error"
            envelope["error"] = {
                "code": "DEPENDENCY_MISSING",
                "message": "缺少外部依赖: " + ", ".join(missing),
            }
        print(json.dumps(envelope, ensure_ascii=False, separators=(",", ":")))
    elif missing:
        print("环境检查失败，缺少：" + ", ".join(missing), file=sys.stderr)
        print("安装 uv 与 Mermaid CLI：npm install -g @mermaid-js/mermaid-cli", file=sys.stderr)
    else:
        print("环境检查通过：" + ", ".join(REQUIRED_BINS))
    return EXIT_DEPENDENCY if missing else EXIT_OK


def _json_requested(argv: list[str]) -> bool:
    return "--json" in argv


def _emit_error(error: CliError, json_mode: bool) -> int:
    if json_mode:
        print(json.dumps(
            {
                "status": "error",
                "data": None,
                "error": {"code": error.code, "message": error.message},
            },
            ensure_ascii=False,
            separators=(",", ":"),
        ))
    else:
        print(error.message, file=sys.stderr)
    return error.exit_code


def main(argv: list[str] | None = None) -> int:
    """Dispatch one command; heavy dependencies load only inside renderers."""
    arguments = list(sys.argv[1:] if argv is None else argv)
    json_mode = _json_requested(arguments)
    try:
        args = build_parser().parse_args(arguments)
        if args.command == "guard":
            from lib.guard import main as guard_main

            return guard_main(["--event", args.event, *(["--json"] if args.json else [])])
        if args.command == "env-check":
            return _env_check(args.json)
        handlers = {
            "er": _run_er,
            "module": _run_module,
            "sequence": _run_sequence,
            "usecase": _run_usecase,
        }
        data = handlers[args.command](args)
        if args.json:
            print(json.dumps({"status": "ok", "data": data}, ensure_ascii=False, separators=(",", ":")))
        return EXIT_OK
    except CliError as exc:
        return _emit_error(exc, json_mode)
    except (OSError, ValueError) as exc:
        return _emit_error(InputError(str(exc)), json_mode)
    except Exception as exc:
        return _emit_error(DependencyError(f"内部错误：{exc}"), json_mode)


if __name__ == "__main__":
    raise SystemExit(main())
