"""Read-only sidecar aggregation and Markdown rendering for dispatch review."""

from __future__ import annotations

from collections import Counter
import math
from pathlib import Path
from typing import Any, Iterable

from lib.monitor import _read_status, discover_names, parse_names, status_one
from lib.redact import redact_text

_INCOMPLETE_STATES = {
    "DONE_UNVERIFIED", "DONE_ERR", "ABORTED_NO_RESULT", "MAX_TURNS_REACHED",
    "PROMPT_ACK_TIMEOUT", "MISSING",
}


def _text(value: Any, limit: int | None = None) -> str | None:
    if value is None:
        return None
    text = redact_text(str(value))
    return text[:limit] if limit is not None else text


def _bounded_text(value: Any) -> str | None:
    if not isinstance(value, str) or not value.strip():
        return None
    return _text(value, 300)


def _number(value: Any, *, nonnegative: bool = False) -> int | None:
    if not isinstance(value, (int, float)) or isinstance(value, bool):
        return None
    if not math.isfinite(value):
        return None
    try:
        number = int(value)
    except (ValueError, OverflowError):
        return None
    if nonnegative and number < 0:
        return None
    return number


def _string_field(value: Any, limit: int | None = None) -> str | None:
    if not isinstance(value, str) or not value.strip():
        return None
    return _text(value, limit)


def _optional_bool(value: Any) -> bool | None:
    return value if isinstance(value, bool) else None


def _task(row: dict[str, Any], status: dict[str, Any]) -> dict[str, Any]:
    carrier = _text(status.get("carrier"))
    primary = _text(status.get("primary_harness"))
    explicit_fallback = status.get("fallback_used")
    if isinstance(explicit_fallback, bool):
        fallback = explicit_fallback
    elif carrier is not None and primary is not None:
        fallback = carrier != primary
    else:
        fallback = None
    alerts = list(row.get("alerts", []))
    additions = (
        (status.get("worktree_head_changed") is True, "WORKTREE_HEAD_CHANGED"),
        (status.get("worktree_rivet_dirty") is True, "WORKTREE_RIVET_DIRTY"),
        (status.get("result_extract_status") == "INCOMPLETE_ASSISTANT_FALLBACK", "INCOMPLETE_FALLBACK"),
    )
    for enabled, alert in additions:
        if enabled and alert not in alerts:
            alerts.append(alert)
    num_turns = status.get("num_turns")
    if not isinstance(num_turns, int) or isinstance(num_turns, bool):
        assistant_turns = status.get("assistant_turn_count")
        num_turns = assistant_turns if isinstance(assistant_turns, int) and not isinstance(assistant_turns, bool) and assistant_turns > 0 else None
    raw_skills = status.get("skills")
    skills = [_text(item) for item in raw_skills if isinstance(item, str)] if isinstance(raw_skills, list) else []
    raw_summary = status.get("task_summary")
    task_summary = _string_field(raw_summary, 300)
    exit_code = status.get("carrier_exit_code")
    if exit_code is None:
        exit_code = status.get("exit_code")
    return {
        "slug": _text(row["name"]),
        "mode": _text(status.get("mode")),
        "task_summary": task_summary,
        "carrier": carrier,
        "primary_harness": primary,
        "fallback_used": fallback,
        "model_id": _text(status.get("model_id")),
        "model": _text(status.get("model")),
        "reasoning_effort": _text(status.get("reasoning_effort")),
        "carrier_version": _text(status.get("carrier_version")),
        "drift_status": _string_field(status.get("drift_status")) or "unknown",
        "drift_overridden": bool(status.get("drift_overridden", False)),
        "state": row["state"],
        "terminal": row["terminal"],
        "anomaly": row["anomaly"],
        "outcome": _text(status.get("outcome")),
        "duration_ms": _number(status.get("duration_ms"), nonnegative=True),
        "num_turns": num_turns,
        "carrier_exit_code": _number(exit_code),
        "session_id": _text(row.get("session_id") or status.get("session_id")),
        "alerts": [_text(alert) for alert in alerts],
        "worktree_head_changed": _optional_bool(status.get("worktree_head_changed")),
        "worktree_rivet_dirty": _optional_bool(status.get("worktree_rivet_dirty")),
        "result_path": _text(status.get("result_path")),
        "status_path": _text(row["status_path"]),
        "jsonl_path": _text(row["jsonl_path"]),
        "last_error": _bounded_text(row.get("last_error")),
        "skills": skills,
    }


def build_report(
    directory: str | Path,
    names: str | Iterable[str] | None = None,
    *,
    stall_seconds: float = 180.0,
    thinking_stall_seconds: float = 600.0,
    thinking_stall_chunks: int = 100000,
    log_bytes_limit: int = 268435456,
) -> dict[str, Any]:
    """Aggregate status sidecars without changing tasks or reading prompt content."""
    root = Path(directory)
    if names is None:
        selected = discover_names(root)
    elif isinstance(names, str):
        selected = discover_names(root) if not names.strip() else parse_names(names)
    else:
        supplied = list(names)
        selected = parse_names(supplied) if supplied else discover_names(root)
    tasks: list[dict[str, Any]] = []
    for name in selected:
        row = status_one(
            root, name, stall_seconds,
            thinking_stall_seconds=thinking_stall_seconds,
            thinking_stall_chunks=thinking_stall_chunks,
            log_bytes_limit=log_bytes_limit,
        )
        status = _read_status(Path(row["status_path"])) or {}
        tasks.append(_task(row, status))
    states = Counter(task["state"] for task in tasks)
    carriers = Counter(task["carrier"] or "unknown" for task in tasks)
    models = Counter(task["model_id"] or task["model"] or "unknown" for task in tasks)
    alerts = Counter(alert for task in tasks for alert in task["alerts"])
    durations = [task["duration_ms"] for task in tasks if task["duration_ms"] is not None]
    summary = {
        "total_tasks": len(tasks),
        "terminal_count": sum(task["terminal"] for task in tasks),
        "active_count": sum(not task["terminal"] for task in tasks),
        "anomaly_count": sum(task["anomaly"] for task in tasks),
        "state_counts": dict(sorted(states.items())),
        "carrier_counts": dict(sorted(carriers.items())),
        "model_counts": dict(sorted(models.items())),
        "fallback_count": sum(task["fallback_used"] is True for task in tasks),
        "drift_overridden_count": sum(task["drift_overridden"] is True for task in tasks),
        "alert_counts": dict(sorted(alerts.items())),
        "total_duration_ms": sum(durations),
        "max_duration_ms": max(durations, default=0),
        "worktree_head_changed_count": sum(task["worktree_head_changed"] is True for task in tasks),
        "has_incomplete_or_unverified": any(
            task["state"] in _INCOMPLETE_STATES or "INCOMPLETE_FALLBACK" in task["alerts"]
            for task in tasks
        ),
    }
    return {"dir": redact_text(str(root)), "summary": summary, "tasks": tasks}


def _cell(value: Any) -> str:
    text = "-" if value is None or value == "" else str(value)
    return (
        text.replace("\\", "\\\\")
        .replace("|", "\\|")
        .replace("\r\n", "\n")
        .replace("\r", "\n")
        .replace("\n", "<br>")
        .replace("\t", " ")
    )


def _inline_text(value: Any) -> str:
    text = "" if value is None else str(value)
    return text.replace("\r\n", " ").replace("\r", " ").replace("\n", " ").replace("\t", " ")


def _distribution(counts: dict[str, int]) -> str:
    return "、".join(f"{name}: {count}" for name, count in counts.items()) or "无"


def _risks(task: dict[str, Any]) -> list[str]:
    risks: list[str] = []
    if task["anomaly"]:
        risks.append(f"异常状态 {task['state']}")
    if task["alerts"]:
        risks.append("告警 " + ", ".join(task["alerts"]))
    if task["fallback_used"]:
        risks.append(f"兜底切换 {task['primary_harness'] or '未知'} -> {task['carrier'] or '未知'}")
    if task["drift_overridden"]:
        risks.append(f"漂移放行（{task['drift_status']}）")
    if task["worktree_head_changed"]:
        risks.append("worktree HEAD 发生变化")
    if task["worktree_rivet_dirty"]:
        risks.append("worktree .rivet 目录有残留")
    if task["state"] in _INCOMPLETE_STATES or "INCOMPLETE_FALLBACK" in task["alerts"]:
        risks.append("结果未完成或未核验，不能单独作为完成凭据")
    if task["last_error"]:
        risks.append(f"最后错误：{task['last_error']}")
    return risks


def render_markdown(report: dict[str, Any]) -> str:
    """Render a review-friendly Chinese report; harness means external carrier."""
    summary = report["summary"]
    tasks = report["tasks"]
    safe_dir = _inline_text(report["dir"]).replace("`", "\\`")
    lines = [
        "# 子代理派发汇报", "",
        "术语：下文 harness 指外部执行载体（grok、claude、step、tianshu），与 hooks/ 中的宿主适配器 harness 独立。", "",
        f"运行目录：`{safe_dir}`", "", "## 汇总概览", "",
        f"- 任务：{summary['total_tasks']}（终态 {summary['terminal_count']} / 活跃 {summary['active_count']} / 异常 {summary['anomaly_count']}）",
        f"- 兜底切换：{summary['fallback_count']}；漂移放行：{summary['drift_overridden_count']}",
        f"- 总耗时：{summary['total_duration_ms']} ms；最长耗时：{summary['max_duration_ms']} ms",
        f"- 执行载体分布：{_distribution(summary['carrier_counts'])}",
        f"- 模型分布：{_distribution(summary['model_counts'])}",
        f"- 终态分布：{_distribution(summary['state_counts'])}",
        f"- 告警分布：{_distribution(summary['alert_counts'])}",
        f"- 存在未完成或未核验结果：{'是' if summary['has_incomplete_or_unverified'] else '否'}", "",
    ]
    if not tasks:
        lines.extend(["## 任务明细", "", "无任务记录。", ""])
        return "\n".join(lines)
    lines.extend([
        "## 任务明细", "",
        "| slug | 模式 | 执行载体 (harness) | 兜底 | 模型 / 档位 | 版本 / 漂移 | 终态 | 耗时 / 轮次 | 告警 | 协作任务 / 产物 |",
        "| --- | --- | --- | --- | --- | --- | --- | --- | --- | --- |",
    ])
    for task in tasks:
        model = task["model"] or task["model_id"] or "-"
        model_id = f"（配置 ID：{task['model_id']}）" if task["model_id"] and task["model_id"] != model else ""
        model_cell = f"{model} / {task['reasoning_effort'] or '-'}{model_id}"
        drift = task["drift_status"] + ("（已放行）" if task["drift_overridden"] else "")
        fallback = "是" if task["fallback_used"] is True else "否" if task["fallback_used"] is False else "未知"
        duration = f"{task['duration_ms']} ms" if task["duration_ms"] is not None else "未知"
        turns = task["num_turns"] if task["num_turns"] is not None else "未知"
        cooperation = task["task_summary"] or "未填写协作任务摘要"
        if task["skills"]:
            cooperation += "；技能：" + ", ".join(task["skills"])
        if task["result_path"]:
            cooperation += f"；产物：{task['result_path']}"
        if task["session_id"]:
            cooperation += f"；会话：{task['session_id']}"
        values = (
            task["slug"], task["mode"], task["carrier"], fallback, model_cell,
            f"{task['carrier_version'] or '未知'} / {drift}", task["state"],
            f"{duration} / {turns} 轮", ", ".join(task["alerts"]) or "无", cooperation,
        )
        lines.append("| " + " | ".join(_cell(value) for value in values) + " |")
    risk_items = [(task["slug"], risk) for task in tasks for risk in _risks(task)]
    if risk_items:
        lines.extend(["", "## 风险与异常", ""])
        lines.extend(f"- {_cell(slug)}：{_inline_text(risk)}" for slug, risk in risk_items)
        lines.append("")
    return "\n".join(lines)
