"""Single standard-library CLI for dispatch, monitoring, extraction, and hooks."""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path
from typing import Any

_PLUGIN_ROOT = Path(__file__).resolve().parent.parent
if str(_PLUGIN_ROOT) not in sys.path:
    sys.path.insert(0, str(_PLUGIN_ROOT))

from lib.baselines import carrier_ids


class CliError(Exception):
    def __init__(self, message: str, code: int = 2):
        super().__init__(message)
        self.code = code


class Parser(argparse.ArgumentParser):
    def error(self, message: str) -> None:
        raise CliError(message)


def _positive(value: str) -> float:
    number = float(value)
    if number <= 0:
        raise argparse.ArgumentTypeError("必须为正数")
    return number


def _positive_int(value: str) -> int:
    number = int(value)
    if number <= 0:
        raise argparse.ArgumentTypeError("必须为正整数")
    return number


def _nonnegative(value: str) -> float:
    number = float(value)
    if number < 0:
        raise argparse.ArgumentTypeError("不得为负数")
    return number


def _soft_timeout_ratio(value: str) -> float:
    number = float(value)
    # NaN 与无穷大同样落在区间判断之外，统一按越界处理。
    if not (0 <= number < 1):
        raise argparse.ArgumentTypeError("必须满足 0 <= x < 1（0 表示禁用软阈值）")
    return number


def _common(parser: argparse.ArgumentParser) -> None:
    parser.add_argument("--json", action="store_true", help="stdout 输出单一 JSON 信封")


def _thinking_arguments(parser: argparse.ArgumentParser) -> None:
    parser.add_argument("--thinking-stall-seconds", type=_positive, default=600.0, help="连续 thinking 时长阈值（秒，默认 600）")
    parser.add_argument("--thinking-stall-chunks", type=_positive_int, default=100000, help="连续 thinking chunk 数阈值（默认 100000）")
    parser.add_argument("--log-bytes-limit", type=_positive_int, default=268435456, help="JSONL 与 stderr 总体积告警阈值（字节，默认 256 MiB）")


def build_parser() -> argparse.ArgumentParser:
    parser = Parser(prog="python -m lib.cli", description="subagent-dispatch 跨载体确定性 Core CLI",
                    epilog="退出码: 0 成功; 2 输入/配置错误; 3 执行或验收失败; 4 超时; 5 外部依赖错误。guard 始终输出裸决策 JSON。")
    subparsers = parser.add_subparsers(dest="command", required=True)

    guard = subparsers.add_parser("guard", help="读取规范化 Hook JSON stdin 并输出裸决策 JSON")
    guard.add_argument("--event", choices=("SessionStart", "PreToolUse", "PostToolUse", "Stop"))
    guard.add_argument("--json", action="store_true", help="兼容参数；输出始终为裸 JSON")

    models = subparsers.add_parser("models", help="列出本地绑定模型、UGW 能力与可用性")
    _common(models)
    models.add_argument("--offline", action="store_true")
    models.add_argument("--capability", default="")
    models.add_argument("--tag", default="")
    models.add_argument("--harness", choices=carrier_ids(), default="")
    models.add_argument("--available-only", action="store_true")

    doctor = subparsers.add_parser("doctor", help="只读检查配置、UGW、Harness 与鉴权")
    _common(doctor)
    doctor.add_argument("--check-drift", action="store_true", help="本地探测载体版本与帮助契约并更新快照")
    doctor.add_argument("--smoke", action="store_true", help="执行最小无头载体契约探针")
    doctor.add_argument("--carrier", choices=carrier_ids(), default="")
    doctor.add_argument("--model", default="")

    run = subparsers.add_parser("run", help="统一派发模型任务")
    _common(run)
    run.add_argument("--model", default="", help="config.toml 中的模型 ID")
    run.add_argument("--harness", choices=carrier_ids(), default="", help="显式覆写目标载体（需匹配主载体或 fallback_harness）")
    run.add_argument("--mode", default="", choices=("A1", "A2", "B1", "B2", "ResumeA1", "ResumeB"))
    run.add_argument("--dir", default="")
    run.add_argument("--slug", default="")
    run.add_argument(
        "--skill",
        action="append",
        default=[],
        metavar="NAME_OR_PATH",
        help="显式技能（SKILL.md 路径、plugin/skill-name 或裸名）；可重复传入多个 --skill 按传入顺序叠加，"
        "指向同一路径的重复技能只注入一次；不支持逗号分隔，如 --skill A,B 必须写成 --skill A --skill B",
    )
    run.add_argument("--no-skill", action="store_true")
    run.add_argument("--list-skills", action="store_true")
    run.add_argument("--dry-run", action="store_true")
    run.add_argument("--allow-dirty", action="store_true")
    run.add_argument("--allow-drift", action="store_true", help="显式放行载体漂移")
    run.add_argument("--prompt-file", default="")
    run.add_argument("--prompt-text", default="")
    run.add_argument("--task-summary", default="", help="该子任务协作主会话承担的简短描述；落盘前脱敏并截断为 300 字符")
    run.add_argument("--cwd", default="")
    run.add_argument("--reasoning-effort", default="")
    run.add_argument("--max-turns", type=int)
    run.add_argument("--resume", default="")
    run.add_argument("--json-schema", default="")
    run.add_argument("--timeout-seconds", type=int)
    run.add_argument("--soft-timeout-ratio", type=_soft_timeout_ratio, default=0.8,
                     help="软超时阈值比例（0 <= x < 1，默认 0.8；0 表示禁用；仅告警不终止进程）")
    _thinking_arguments(run)
    run.add_argument("--env", action="append", default=[])
    run.add_argument("--quiet", action="store_true", help="关闭向 stderr 输出低频进度摘要")

    extract = subparsers.add_parser("extract", help="提取最终 Markdown 结果")
    _common(extract)
    extract.add_argument("--jsonl")
    extract.add_argument("--dir")
    extract.add_argument("--slug", default="")
    extract.add_argument("--out")

    plan = subparsers.add_parser("plan", help="构建 ExecutionPlan 与命令规格（不启动子进程）")
    _common(plan)
    plan.add_argument("--carrier", choices=carrier_ids())
    plan.add_argument("--harness", choices=carrier_ids(), default="", help="未传 --carrier 时显式覆写目标载体")
    plan.add_argument("--mode", required=True, choices=("A1", "A2", "B1", "B2", "ResumeA1", "ResumeB"))
    plan.add_argument("--dir", required=True)
    plan.add_argument("--slug", required=True)
    plan.add_argument("--model", required=True)
    plan.add_argument("--prompt-file", default="")
    plan.add_argument("--prompt-text", default="")
    plan.add_argument("--cwd", default="")
    plan.add_argument("--reasoning-effort", default="")
    plan.add_argument("--max-turns", type=int)
    plan.add_argument("--resume", dest="resume_session_id", default="")
    plan.add_argument("--json-schema", default="")
    plan.add_argument("--timeout-seconds", type=int, default=1800)
    plan.add_argument("--env", action="append", default=[])

    status = subparsers.add_parser("status", help="只读查询任务状态")
    _common(status)
    status.add_argument("--dir", required=True)
    status.add_argument("--names", required=True)
    status.add_argument("--stall-seconds", type=_positive, default=180)
    _thinking_arguments(status)

    report = subparsers.add_parser("report", help="只读汇总派发载体、模型与协作任务汇报")
    _common(report)
    report.add_argument("--dir", required=True)
    report.add_argument("--names", help="逗号分隔任务名；省略时自动发现目录内所有侧车")
    report.add_argument("--format", choices=("markdown", "json"), default="markdown")
    report.add_argument("--out", help="原子写入汇报（--format json 或 --json 时写 JSON，否则写 Markdown；禁止写入 *.jsonl.status.json）")
    report.add_argument("--stall-seconds", type=_positive, default=180)
    _thinking_arguments(report)

    wait = subparsers.add_parser("wait", help="并发等待所有任务终态")
    _common(wait)
    wait.add_argument("--dir", required=True)
    wait.add_argument("--names", required=True)
    wait.add_argument("--poll-seconds", type=_positive, default=5)
    wait.add_argument("--stall-seconds", type=_positive, default=180)
    _thinking_arguments(wait)
    wait.add_argument("--max-wait-seconds", type=_nonnegative, default=1800)
    wait.add_argument("--tail-lines", type=int, default=20)

    audit = subparsers.add_parser("audit-stop", help="只读审计活跃任务与未确认终态")
    _common(audit)
    audit.add_argument("--dir")
    audit.add_argument("--names")
    _thinking_arguments(audit)

    handoff = subparsers.add_parser("validate-handoff", help="校验四类结构化交接契约")
    _common(handoff)
    handoff.add_argument("--kind", required=True, choices=("review_findings", "blue_verdict", "verifier_receipt", "failure_handoff_brief"))
    handoff.add_argument("--file", required=True)
    handoff.add_argument("--write-atomic", metavar="DEST")

    norm = subparsers.add_parser("normalize-stream", help="归一化多载体 JSONL 状态摘要")
    _common(norm)
    norm.add_argument("--carrier", required=True, choices=carrier_ids())
    norm.add_argument("--jsonl", required=True)
    norm.add_argument("--slug", default="")
    norm.add_argument("--mode", default="A1")
    norm.add_argument("--model", default="unknown")
    norm.add_argument("--exit-code", type=int)
    norm.add_argument("--out-status")
    return parser


def _handoff(args: argparse.Namespace) -> tuple[dict[str, Any], int]:
    from lib.handoff import atomic_write_handoff, load_handoff
    data = load_handoff(args.file, args.kind)
    destination = atomic_write_handoff(data, args.write_atomic, args.kind) if args.write_atomic else None
    return {"valid": True, "kind": args.kind, "source": str(Path(args.file)), "written": str(destination) if destination else None}, 0


def _models(args: argparse.Namespace) -> tuple[dict[str, Any], int]:
    from lib.config import load_config
    from lib.profiles import resolve_models
    return resolve_models(load_config(), offline=args.offline, capability=args.capability, tag=args.tag, harness=args.harness, available_only=args.available_only), 0


def _doctor(args: argparse.Namespace) -> tuple[dict[str, Any], int]:
    from lib.doctor import doctor
    return doctor(check_drift=args.check_drift, smoke=args.smoke, carrier=args.carrier, model=args.model)


def _run(args: argparse.Namespace) -> tuple[dict[str, Any], int]:
    if args.list_skills:
        from lib.skills import list_skills
        return {"skills": list_skills(args.cwd or Path.cwd())}, 0
    missing = [name for name in ("model", "mode", "slug") if not getattr(args, name)]
    if missing:
        raise CliError("缺少必填参数: " + ", ".join("--" + name for name in missing))
    from lib.runner import run
    return run(args)


def _extract(args: argparse.Namespace) -> tuple[dict[str, Any], int]:
    from lib.extract import extract
    return extract(args.jsonl, directory=args.dir, slug=args.slug, out=args.out), 0


def _plan(args: argparse.Namespace) -> tuple[dict[str, Any], int]:
    from lib.config import load_config, resolve_model_harness
    from lib.drivers import ExecutionPlan, get_driver
    carrier = args.carrier
    model = args.model
    timeout = args.timeout_seconds
    if not carrier:
        cfg = load_config()
        if model not in cfg.models:
            raise CliError(f"模型未在本地配置中绑定: {model}")
        model_config = cfg.models[args.model]
        carrier, model = resolve_model_harness(args.model, model_config, args.harness)
        timeout = model_config.get("timeout_sec", timeout)
        args.reasoning_effort = args.reasoning_effort or model_config.get("default_effort", "")
    extra_env: dict[str, str] = {}
    for item in args.env:
        if "=" not in item:
            raise CliError(f"--env 必须为 KEY=VALUE 格式: {item!r}")
        key, value = item.split("=", 1)
        extra_env[key.strip()] = value
    plan = ExecutionPlan(carrier=carrier, mode=args.mode, slug=args.slug, out_dir=args.dir, model=model,
                         prompt_file=args.prompt_file, prompt_text=args.prompt_text, cwd=args.cwd,
                         reasoning_effort=args.reasoning_effort, max_turns=args.max_turns,
                         resume_session_id=args.resume_session_id, json_schema=args.json_schema,
                         timeout_seconds=timeout, extra_env=extra_env)
    return get_driver(carrier).build_spec(plan), 0


def _status(args: argparse.Namespace) -> tuple[dict[str, Any], int]:
    from lib.monitor import snapshot
    rows = snapshot(
        args.dir,
        args.names,
        args.stall_seconds,
        thinking_stall_seconds=args.thinking_stall_seconds,
        thinking_stall_chunks=args.thinking_stall_chunks,
        log_bytes_limit=args.log_bytes_limit,
    )
    return {"tasks": rows, "remaining_active": [row["name"] for row in rows if not row["terminal"]]}, 0


def _report(args: argparse.Namespace) -> tuple[dict[str, Any], int]:
    from lib.fs import atomic_write_text
    from lib.report import build_report, render_markdown
    payload = build_report(
        args.dir, args.names, stall_seconds=args.stall_seconds,
        thinking_stall_seconds=args.thinking_stall_seconds,
        thinking_stall_chunks=args.thinking_stall_chunks,
        log_bytes_limit=args.log_bytes_limit,
    )
    markdown = render_markdown(payload)
    if args.out:
        target = Path(args.out)
        if target.name.lower().endswith(".jsonl.status.json"):
            raise CliError("--out 不得写入 *.jsonl.status.json 侧车文件")
        if args.format == "json" or args.json:
            output = json.dumps(payload, ensure_ascii=False, indent=2) + "\n"
        else:
            output = markdown
        destination = atomic_write_text(target, output)
        payload["out_path"] = str(destination)
    return {**payload, "markdown": markdown}, 0


def _wait(args: argparse.Namespace) -> tuple[dict[str, Any], int]:
    from lib.monitor import wait_for_tasks
    if args.tail_lines < 0:
        raise CliError("--tail-lines 不得为负数")
    return wait_for_tasks(args.dir, args.names, poll_seconds=args.poll_seconds, stall_seconds=args.stall_seconds,
                          max_wait_seconds=args.max_wait_seconds, tail_lines=args.tail_lines,
                          thinking_stall_seconds=args.thinking_stall_seconds,
                          thinking_stall_chunks=args.thinking_stall_chunks,
                          log_bytes_limit=args.log_bytes_limit)


def _audit(args: argparse.Namespace) -> tuple[dict[str, Any], int]:
    from lib.guard import audit_stop
    from lib.monitor import ACTIVE_STATES, discover_names, snapshot, status_one
    if args.dir:
        names = args.names or discover_names(args.dir)
        rows = snapshot(
            args.dir,
            names,
            thinking_stall_seconds=args.thinking_stall_seconds,
            thinking_stall_chunks=args.thinking_stall_chunks,
            log_bytes_limit=args.log_bytes_limit,
        ) if names else []
        active = [
            {
                "name": row["name"], "state": row["state"], "idle_seconds": row["idle_seconds"],
                "alerts": row["alerts"], "status_path": row["status_path"],
            }
            for row in rows if row["state"] in ACTIVE_STATES
        ]
        return {"audited": bool(names), "active_tasks": active,
                "terminal_count": sum(row["terminal"] for row in rows) if names else None}, 0
    audit = audit_stop({})
    active: list[dict[str, Any]] = []
    for finding in audit["active_tasks"]:
        row = status_one(
            Path(finding["status_path"]).parent,
            finding["name"],
            thinking_stall_seconds=args.thinking_stall_seconds,
            thinking_stall_chunks=args.thinking_stall_chunks,
            log_bytes_limit=args.log_bytes_limit,
        )
        if row["state"] in ACTIVE_STATES:
            active.append({
                "name": row["name"], "state": row["state"], "idle_seconds": row["idle_seconds"],
                "alerts": row["alerts"], "status_path": row["status_path"],
            })
    return {"audited": audit["audited"], "active_tasks": active}, 0


def _normalize_stream(args: argparse.Namespace) -> tuple[dict[str, Any], int]:
    from lib.drivers import normalize_jsonl_file
    return normalize_jsonl_file(args.carrier, args.jsonl, slug=args.slug, mode=args.mode, model=args.model,
                                exit_code=args.exit_code, out_status_path=args.out_status), 0


def _guard(args: argparse.Namespace) -> tuple[dict[str, Any], int]:
    from lib.guard import evaluate
    try:
        request = json.loads(sys.stdin.read())
    except (OSError, UnicodeError, json.JSONDecodeError):
        return {"decision": "continue", "message": "Hook diagnostic: invalid JSON input.", "code": "HOOK_FAIL_OPEN"}, 0
    if args.event and isinstance(request, dict):
        request = {**request, "event": args.event}
    return evaluate(request), 0


def _text(payload: dict[str, Any]) -> None:
    if "tasks" in payload:
        for row in payload["tasks"]:
            alerts = f"\talerts={','.join(row['alerts'])}" if row.get("alerts") else ""
            print(f"{row['name']}\t{row['state']}\tidle={row['idle_seconds']}s{alerts}")
    elif "models" in payload and isinstance(payload["models"], list):
        for row in payload["models"]:
            print(f"{row['id']}\t{row['harness']}\t{row['available']}\t{row['profile_source']}\t{','.join(row.get('tags', []))}")
    elif "checks" in payload:
        for row in payload["checks"]:
            print(f"{'PASS' if row['ok'] else 'FAIL'}\t{row['name']}")
    elif "run" in payload:
        print(f"{payload['run']['state']}\t{payload['run']['result_path']}")
    elif "result_path" in payload:
        print(payload["result_path"])
    else:
        print(json.dumps(payload, ensure_ascii=False, indent=2))


def main(argv: list[str] | None = None) -> int:
    arguments = list(sys.argv[1:] if argv is None else argv)
    json_mode = "--json" in arguments
    try:
        args = build_parser().parse_args(arguments)
        handlers = {"validate-handoff": _handoff, "models": _models, "doctor": _doctor, "run": _run,
                    "extract": _extract, "plan": _plan, "status": _status, "wait": _wait,
                    "report": _report, "audit-stop": _audit, "normalize-stream": _normalize_stream, "guard": _guard}
        payload, code = handlers[args.command](args)
        if args.command == "guard":
            print(json.dumps(payload, ensure_ascii=False, separators=(",", ":")))
        elif args.command == "report" and not args.json:
            print(json.dumps(payload, ensure_ascii=False, indent=2) if args.format == "json" else payload["markdown"])
        elif args.json:
            print(json.dumps({"status": "ok" if code == 0 else "error", "data": payload} if code == 0 else
                              {"status": "error", "error": {"code": "EXECUTION_FAILED", "message": f"命令失败，退出码 {code}", "details": payload}}, ensure_ascii=False, separators=(",", ":")))
        else:
            _text(payload)
        return code
    except Exception as exc:
        code = getattr(exc, "code", 2 if isinstance(exc, (OSError, ValueError, argparse.ArgumentTypeError)) else 5)
        error_code = {2: "INPUT_OR_CONFIG_ERROR", 3: "VALIDATION_ERROR", 4: "TIMEOUT", 5: "EXTERNAL_DEPENDENCY_ERROR"}.get(code, "INTERNAL_ERROR")
        if json_mode:
            print(json.dumps({"status": "error", "error": {"code": error_code, "message": str(exc)}}, ensure_ascii=False, separators=(",", ":")))
        else:
            print(f"错误 [{error_code}]: {exc}", file=sys.stderr)
        return code


if __name__ == "__main__":
    raise SystemExit(main())
