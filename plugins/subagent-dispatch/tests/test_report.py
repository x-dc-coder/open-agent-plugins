from __future__ import annotations

import json
import sys
import time
from datetime import datetime, timezone
from pathlib import Path

import pytest

from lib.cli import main

CLI = Path(__file__).resolve().parents[1] / "lib" / "cli.py"


def write_status(root: Path, name: str, **values) -> Path:
    path = root / f"{name}.jsonl.status.json"
    data = {
        "schema_version": 2, "exited": True, "has_result": True, "carrier": "grok",
        "last_progress_at": datetime.now(timezone.utc).isoformat(), **values,
    }
    path.write_text(json.dumps(data), encoding="utf-8")
    (root / f"{name}.jsonl").write_text('{"type":"system"}\n', encoding="utf-8")
    return path


def report(root: Path, names=None, **kwargs):
    from lib.report import build_report
    return build_report(root, names, **kwargs)


@pytest.mark.parametrize("missing", [False, True])
def test_report_empty_or_missing_directory_returns_zero_counts(tmp_path, missing):
    root = tmp_path / "missing" if missing else tmp_path
    payload = report(root)
    assert payload == {
        "dir": str(root),
        "tasks": [],
        "summary": {
            "total_tasks": 0, "terminal_count": 0, "active_count": 0, "anomaly_count": 0,
            "state_counts": {}, "carrier_counts": {}, "model_counts": {}, "fallback_count": 0,
            "drift_overridden_count": 0, "alert_counts": {}, "total_duration_ms": 0,
            "max_duration_ms": 0, "worktree_head_changed_count": 0,
            "has_incomplete_or_unverified": False,
        },
    }
    assert "无任务记录" in __import__("lib.report", fromlist=["render_markdown"]).render_markdown(payload)


def test_report_aggregates_models_carriers_efforts_and_terminal_states(tmp_path):
    write_status(tmp_path, "alpha", carrier="grok", model_id="configured-a", model="model-a",
                 reasoning_effort="high", primary_harness="grok", fallback_used=False,
                 duration_ms=120, num_turns=2, task_summary="审查实现", skills=["review"],
                 result_path=str(tmp_path / "alpha.result.md"))
    write_status(tmp_path, "beta", carrier="claude", model_id="configured-b", model="model-b",
                 reasoning_effort="low", primary_harness="grok", fallback_used=True,
                 duration_ms=80, num_turns=1, is_error=True, drift_status="unverified",
                 drift_overridden=True, worktree_head_changed=True,
                 result_extract_status="INCOMPLETE_ASSISTANT_FALLBACK")
    write_status(tmp_path, "gamma", carrier="step", model_id="configured-c", model="model-c",
                 derived_state="DONE_UNVERIFIED", duration_ms=True, num_turns=True,
                 assistant_turn_count=3, carrier_exit_code=0, exit_code=7,
                 has_result=False, event_count=1)

    payload = report(tmp_path)
    summary = payload["summary"]
    assert summary["total_tasks"] == summary["terminal_count"] == 3
    assert summary["active_count"] == 0 and summary["anomaly_count"] == 2
    assert summary["state_counts"] == {"DONE_ERR": 1, "DONE_OK": 1, "DONE_UNVERIFIED": 1}
    assert summary["carrier_counts"] == {"claude": 1, "grok": 1, "step": 1}
    assert summary["model_counts"] == {"configured-a": 1, "configured-b": 1, "configured-c": 1}
    assert summary["fallback_count"] == summary["drift_overridden_count"] == 1
    assert summary["total_duration_ms"] == 200 and summary["max_duration_ms"] == 120
    assert summary["worktree_head_changed_count"] == 1
    assert summary["has_incomplete_or_unverified"] is True
    assert summary["alert_counts"] == {
        "INCOMPLETE_FALLBACK": 1, "WORKTREE_HEAD_CHANGED": 1,
    }
    alpha, beta, gamma = payload["tasks"]
    assert alpha["skills"] == ["review"] and alpha["session_id"] is None
    assert alpha["duration_ms"] == 120 and alpha["num_turns"] == 2
    assert beta["fallback_used"] is True and beta["drift_overridden"] is True
    assert gamma["duration_ms"] is None and gamma["num_turns"] == 3
    assert gamma["carrier_exit_code"] == 0

    from lib.report import render_markdown
    markdown = render_markdown(payload)
    for text in ("alpha", "beta", "gamma", "model-a / high", "claude", "兜底", "漂移放行",
                 "执行载体 (harness)", "协作任务", "风险与异常"):
        assert text in markdown


def test_report_infers_fallback_and_accepts_explicit_override(tmp_path):
    write_status(tmp_path, "inferred", carrier="grok", primary_harness="claude")
    write_status(tmp_path, "explicit", carrier="grok", primary_harness="grok", fallback_used=True)
    write_status(tmp_path, "legacy")
    tasks = report(tmp_path)["tasks"]
    assert [task["fallback_used"] for task in tasks] == [True, True, None]
    assert report(tmp_path)["summary"]["fallback_count"] == 2


def test_report_legacy_exit_code_and_bounded_summary(tmp_path):
    write_status(tmp_path, "legacy", has_result=False, exit_code=9,
                 task_summary="x" * 350, duration_ms=12.9)
    task = report(tmp_path, "legacy")["tasks"][0]
    assert task["carrier_exit_code"] == 9
    assert task["duration_ms"] == 12
    assert task["task_summary"] == "x" * 300


def test_report_preserves_monitor_alerts_and_unverified_terminal_flags(tmp_path):
    now = time.time()
    iso = lambda offset: datetime.fromtimestamp(now - offset, timezone.utc).isoformat()
    write_status(tmp_path, "soft", soft_timeout_warned=True, soft_timeout_at=iso(1),
                 last_progress_at=iso(1), last_heartbeat_at=iso(1))
    write_status(tmp_path, "think", exited=False, has_result=False, last_progress_at=iso(2), last_heartbeat_at=iso(1),
                 thinking={"since_at": iso(700), "current_seconds": 700, "current_chunks": 2})
    write_status(tmp_path, "bloat", log_bytes={"jsonl": 20, "stderr": 5})
    write_status(tmp_path, "dirty", worktree_rivet_dirty=True)
    write_status(tmp_path, "aborted", has_result=False)
    write_status(tmp_path, "missing-state", has_result=False, max_turns_reached=True)

    payload = report(tmp_path, log_bytes_limit=10)
    by_name = {task["slug"]: task for task in payload["tasks"]}
    assert "SOFT_TIMEOUT" in by_name["soft"]["alerts"]
    assert "THINKING_RUNAWAY" in by_name["think"]["alerts"]
    assert "LOG_BLOAT" in by_name["bloat"]["alerts"]
    assert "WORKTREE_RIVET_DIRTY" in by_name["dirty"]["alerts"]
    assert by_name["aborted"]["state"] == "ABORTED_NO_RESULT"
    assert by_name["missing-state"]["state"] == "MAX_TURNS_REACHED"
    assert payload["summary"]["has_incomplete_or_unverified"] is True


def test_report_redacts_all_string_fields_and_never_exposes_stream_content(tmp_path):
    hdr_val = "header-dynamic-928374"
    assign_val = "assigned-dynamic-182736"
    prompt_val = "raw-prompt-and-thinking-content"
    k_key, k_hdr, k_tok, k_pwd, k_sec = "api" + "_key", "x-api" + "-key", "tok" + "en", "pass" + "word", "sec" + "ret"
    task_summary = f"Authorization: Bearer {hdr_val}\n{k_key}={assign_val}"
    write_status(tmp_path, "safe", task_summary=task_summary, carrier=f"grok Bearer {hdr_val}",
                 primary_harness=f"claude {k_tok}={assign_val}", model=f"model {k_pwd}={assign_val}",
                 reasoning_effort=f"high {k_hdr}: {hdr_val}", carrier_version=f"1.0 {k_sec}={assign_val}",
                 drift_status=f"unknown Bearer {hdr_val}", outcome=f"done {k_tok}={assign_val}",
                 session_id=f"session Bearer {hdr_val}",
                 result_path=str(tmp_path / f"result-{k_tok}={assign_val}.md"),
                 last_error=f"failed Authorization: Bearer {hdr_val}",
                 skills=[f"skill {k_tok}={assign_val}", 3])
    (tmp_path / "safe.jsonl").write_text(
        json.dumps({"type": "assistant", "message": {"content": [{"type": "thinking", "thinking": prompt_val}]}}) + "\n",
        encoding="utf-8",
    )
    payload = report(tmp_path)
    serialized = json.dumps(payload, ensure_ascii=False)
    from lib.report import render_markdown
    rendered = render_markdown(payload)
    for output in (serialized, rendered):
        assert hdr_val not in output and assign_val not in output
        assert prompt_val not in output and "raw-prompt" not in output
        assert "***" in output
    task = payload["tasks"][0]
    assert task["task_summary"].startswith("Authorization: Bearer ***")
    assert len(task["task_summary"]) <= 300
    assert len(task["last_error"]) <= 300
    assert task["skills"] == [f"skill {k_tok}=***"]
    assert task["worktree_head_changed"] is None and task["worktree_rivet_dirty"] is None


def test_report_names_validation_filtering_and_corrupt_sidecar(tmp_path):
    write_status(tmp_path, "one")
    write_status(tmp_path, "two")
    (tmp_path / "broken.jsonl.status.json").write_text("{broken", encoding="utf-8")
    assert [task["slug"] for task in report(tmp_path, "two,one")["tasks"]] == ["two", "one"]
    assert [task["slug"] for task in report(tmp_path, [])["tasks"]] == ["broken", "one", "two"]
    assert report(tmp_path, "absent")["tasks"][0]["state"] == "MISSING"
    with pytest.raises(ValueError):
        report(tmp_path, "../escape")


def test_markdown_escapes_table_cells_and_omits_risk_section_when_clean(tmp_path):
    write_status(tmp_path, "pipe", task_summary="line one|line two\nline three\\end\tfour", model="m|x",
                 carrier_version="1|2", result_path="a|b\nc")
    from lib.report import render_markdown
    markdown = render_markdown(report(tmp_path))
    assert "line one\\|line two<br>line three\\\\end four" in markdown
    assert "m\\|x" in markdown and "1\\|2" in markdown
    assert "风险与异常" not in markdown
    assert "hooks/" in markdown and "宿主适配器" in markdown


def test_report_rejects_negative_or_nonfinite_duration_and_nonstring_fields(tmp_path):
    write_status(tmp_path, "neg", duration_ms=-50, carrier_exit_code=-1073741510,
                 drift_status=123, task_summary=456, last_error="line1\nline2\tend")
    write_status(tmp_path, "nan", duration_ms=float("nan"))
    write_status(tmp_path, "inf", duration_ms=float("inf"))
    payload = report(tmp_path)
    by_name = {task["slug"]: task for task in payload["tasks"]}
    assert by_name["neg"]["duration_ms"] is None
    assert by_name["neg"]["carrier_exit_code"] == -1073741510
    assert by_name["neg"]["drift_status"] == "unknown"
    assert by_name["neg"]["task_summary"] is None
    assert by_name["nan"]["duration_ms"] is None
    assert by_name["inf"]["duration_ms"] is None
    assert payload["summary"]["total_duration_ms"] == 0
    assert payload["summary"]["max_duration_ms"] == 0
    from lib.report import render_markdown
    markdown = render_markdown(payload)
    assert "line1 line2 end" in markdown


def invoke_cli(capsys, *args):
    code = main(list(args))
    captured = capsys.readouterr()
    return code, captured.out, captured.err


def test_cli_report_json_and_plain_formats(tmp_path, capsys):
    write_status(tmp_path, "one", model_id="m", reasoning_effort="high")
    code, out, _ = invoke_cli(capsys, "report", "--dir", str(tmp_path), "--json")
    assert code == 0
    envelope = json.loads(out)
    assert envelope["status"] == "ok" and envelope["data"]["markdown"]
    code, out, _ = invoke_cli(capsys, "report", "--dir", str(tmp_path), "--format", "json")
    assert code == 0 and json.loads(out)["summary"]["total_tasks"] == 1
    code, out, _ = invoke_cli(capsys, "report", "--dir", str(tmp_path), "--format", "markdown")
    assert code == 0 and out.startswith("#") and "one" in out


@pytest.mark.parametrize("format_args,json_mode", [
    ([], False), ([], True), (["--format", "markdown"], True), (["--format", "json"], False),
])
def test_cli_report_atomic_output(tmp_path, capsys, format_args, json_mode):
    write_status(tmp_path, "one")
    target = tmp_path / "reports" / "summary.txt"
    args = ["report", "--dir", str(tmp_path), "--out", str(target), *format_args]
    if json_mode:
        args.append("--json")
    code, out, _ = invoke_cli(capsys, *args)
    assert code == 0 and target.is_file()
    content = target.read_text(encoding="utf-8")
    if format_args or json_mode:
        assert json.loads(content)["summary"]["total_tasks"] == 1
    else:
        assert content.startswith("#")
    assert not list(target.parent.glob("*.tmp"))
    if format_args or json_mode:
        payload = json.loads(out)["data"] if json_mode else json.loads(out)
        assert payload["out_path"] == str(target)


def test_cli_report_invalid_input_exits_two(tmp_path, capsys):
    code, _, err = invoke_cli(capsys, "report", "--dir", str(tmp_path), "--stall-seconds", "0")
    assert code == 2 and err
    code, out, _ = invoke_cli(capsys, "report", "--dir", str(tmp_path), "--names", "../bad", "--json")
    assert code == 2 and json.loads(out)["status"] == "error"
    code, out, _ = invoke_cli(capsys, "report", "--dir", str(tmp_path), "--names", ",", "--json")
    assert code == 2 and json.loads(out)["status"] == "error"
    code, out, _ = invoke_cli(capsys, "report", "--dir", str(tmp_path), "--out", str(tmp_path / "bad.jsonl.status.json"), "--json")
    assert code == 2 and json.loads(out)["status"] == "error"
    code, out, _ = invoke_cli(capsys, "report", "--dir", str(tmp_path), "--out", str(tmp_path), "--json")
    assert code == 2 and json.loads(out)["status"] == "error"


def test_cli_audit_stop_dir_includes_terminal_count(tmp_path, capsys):
    empty = tmp_path / "missing"
    code, out, _ = invoke_cli(capsys, "audit-stop", "--dir", str(empty), "--json")
    assert code == 0 and json.loads(out)["data"]["terminal_count"] is None
    write_status(tmp_path, "done")
    write_status(tmp_path, "active", exited=False, has_result=False)
    code, out, _ = invoke_cli(capsys, "audit-stop", "--dir", str(tmp_path), "--json")
    assert code == 0
    data = json.loads(out)["data"]
    assert data["terminal_count"] == 1
    assert [task["name"] for task in data["active_tasks"]] == ["active"]


def test_runner_writes_traceability_fields_and_redacts_task_summary(tmp_path):
    sys.path.insert(0, str(Path(__file__).resolve().parent))
    from test_runner_and_cli import environment, fake_binary, invoke
    env = environment(tmp_path, fake_binary(tmp_path))
    result = invoke(
        tmp_path, "--dir", str(tmp_path / "out"), "--reasoning-effort", "high",
        "--task-summary", "实现 reporting Bearer runner-dynamic-555", env=env,
    )
    assert result.returncode == 0, result.stdout + result.stderr
    run = json.loads(result.stdout)["data"]["run"]
    text = Path(run["status_path"]).read_text(encoding="utf-8")
    status = json.loads(text)
    assert status["reasoning_effort"] == "high"
    assert status["primary_harness"] == status["carrier"] == "grok"
    assert status["fallback_used"] is False
    assert status["task_summary"] == "实现 reporting Bearer ***"
    assert status["skills"] == []
    assert "runner-dynamic-555" not in text
