from __future__ import annotations

import json
import os
import time
from datetime import datetime, timezone
from pathlib import Path

import pytest

from lib.monitor import bounded_tails, process_alive, snapshot, status_one, wait_for_tasks


def _iso_ago(now: float, seconds: int) -> str:
    return datetime.fromtimestamp(now - seconds, timezone.utc).isoformat()


def write_status(root: Path, name: str, **values) -> Path:
    path = root / f"{name}.jsonl.status.json"
    data = {"schema_version": 2, "exited": False, "has_result": False, "last_progress_at": "2000-01-01T00:00:00Z", **values}
    path.write_text(json.dumps(data), encoding="utf-8")
    (root / f"{name}.jsonl").write_text('{"type":"system"}\n', encoding="utf-8")
    return path


def test_debug_only_activity_prevents_false_stall(tmp_path: Path) -> None:
    write_status(tmp_path, "slow")
    now = 2_000_000_000.0
    debug = tmp_path / "slow.debug.log"
    debug.write_text("thinking\n", encoding="utf-8")
    os.utime(debug, (now - 5, now - 5))
    os.utime(tmp_path / "slow.jsonl", (now - 500, now - 500))
    row = status_one(tmp_path, "slow", 180, now)
    assert row["state"] == "RUNNING"
    assert row["idle_seconds"] == 5
    os.utime(debug, (now - 181, now - 181))
    assert status_one(tmp_path, "slow", 180, now)["state"] == "STALLED"


@pytest.mark.parametrize("status,expected", [
    ({"has_result": True, "exited": True}, "DONE_OK"),
    ({"has_result": True, "exited": True, "is_error": True}, "DONE_ERR"),
    ({"max_turns_reached": True}, "MAX_TURNS_REACHED"),
    ({"prompt_ack_timeout": True}, "PROMPT_ACK_TIMEOUT"),
    ({"exited": True}, "ABORTED_NO_RESULT"),
])
def test_terminal_state_semantics(tmp_path: Path, status: dict, expected: str) -> None:
    write_status(tmp_path, "task", **status)
    assert status_one(tmp_path, "task")["state"] == expected


def test_missing_and_dead_pid(tmp_path: Path, monkeypatch) -> None:
    assert status_one(tmp_path, "none")["state"] == "MISSING"
    dead_pid = 424242
    monkeypatch.setattr("lib.monitor.process_alive", lambda pid: False if pid == dead_pid else None)
    write_status(tmp_path, "dead", pid=dead_pid)
    assert status_one(tmp_path, "dead")["state"] == "ABORTED_NO_RESULT"
    assert process_alive(os.getpid()) is True
    assert process_alive("bad") is None


def test_wait_all_terminal(tmp_path: Path) -> None:
    write_status(tmp_path, "ok", has_result=True, exited=True)
    write_status(tmp_path, "err", has_result=True, exited=True, is_error=True)
    payload, code = wait_for_tasks(tmp_path, "ok,err", max_wait_seconds=0, tail_lines=1)
    assert code == 0 and payload["exit_reason"] == "ALL_TERMINAL"


def test_wait_partial_anomaly(tmp_path: Path) -> None:
    write_status(tmp_path, "ok", has_result=True, exited=True)
    write_status(tmp_path, "err", has_result=True, exited=True, is_error=True)
    write_status(tmp_path, "active")
    payload, code = wait_for_tasks(tmp_path, "ok,err,active", max_wait_seconds=0)
    assert code == 3 and payload["exit_reason"] == "PARTIAL_ANOMALY"
    assert payload["remaining_active"] == ["active"]


def test_wait_timeout_and_bounded_tail(tmp_path: Path) -> None:
    write_status(tmp_path, "active")
    (tmp_path / "active.debug.log").write_text(("Bearer secret-token\n" * 1000), encoding="utf-8")
    payload, code = wait_for_tasks(tmp_path, "active", max_wait_seconds=0, tail_lines=2)
    assert code == 4 and payload["exit_reason"] == "TIMEOUT"
    assert payload["remaining_active"] == ["active"]
    assert len(payload["log_tails"]["active"]) == 2
    assert "secret-token" not in json.dumps(payload)


def test_snapshot_names_validation(tmp_path: Path) -> None:
    with pytest.raises(ValueError):
        snapshot(tmp_path, "../escape")
    with pytest.raises(ValueError):
        snapshot(tmp_path, "")


def test_prompt_echo_in_debug_log_not_terminal(tmp_path: Path) -> None:
    write_status(tmp_path, "echo")
    debug = tmp_path / "echo.debug.log"
    debug.write_text(
        '2026-12-19T08:49:25Z DEBUG xai_acp_lib::gateway: sending "session/prompt" request: '
        '{"prompt":[{"type":"text","text":"handle MAX_TURNS_REACHED and prompt_ack_timeout"}]}\n',
        encoding="utf-8",
    )
    assert status_one(tmp_path, "echo")["state"] == "RUNNING"
    debug.write_text("2026-12-19T08:50:00Z INFO cancellationCategory=max_turns_reached\n", encoding="utf-8")
    assert status_one(tmp_path, "echo")["state"] == "MAX_TURNS_REACHED"


def test_new_sidecar_thinking_heartbeat_does_not_reset_progress_idle(tmp_path: Path) -> None:
    now = float(int(time.time()))
    write_status(
        tmp_path,
        "thinking",
        last_progress_at=_iso_ago(now, 100),
        last_heartbeat_at=_iso_ago(now, 1),
        thinking={"since_at": _iso_ago(now, 300), "current_seconds": 300, "current_chunks": 3},
    )
    os.utime(tmp_path / "thinking.jsonl", (now - 500, now - 500))
    row = status_one(tmp_path, "thinking", 180, now, thinking_stall_seconds=600)
    assert row["state"] == "RUNNING"
    assert row["idle_seconds"] == 100
    assert row["heartbeat_idle_seconds"] == 1


@pytest.mark.parametrize(
    "since_seconds,current_chunks,threshold_seconds,threshold_chunks",
    [
        (700, 2, 600, 100000),
        (1, 5, 600, 5),
    ],
)
def test_thinking_limits_report_runaway(
    tmp_path: Path, since_seconds: int, current_chunks: int, threshold_seconds: int, threshold_chunks: int
) -> None:
    now = time.time()
    write_status(
        tmp_path,
        "runaway",
        last_progress_at=_iso_ago(now, 700),
        last_heartbeat_at=_iso_ago(now, 1),
        thinking={
            "since_at": _iso_ago(now, since_seconds),
            "current_seconds": since_seconds,
            "current_chunks": current_chunks,
        },
    )
    os.utime(tmp_path / "runaway.jsonl", (now - 5, now - 5))
    row = status_one(
        tmp_path,
        "runaway",
        180,
        now,
        thinking_stall_seconds=threshold_seconds,
        thinking_stall_chunks=threshold_chunks,
    )
    assert row["state"] == "THINKING_RUNAWAY"
    assert row["terminal"] is False
    assert row["anomaly"] is True
    assert "THINKING_RUNAWAY" in row["alerts"]


def test_stopped_heartbeat_reports_stalled_not_runaway(tmp_path: Path) -> None:
    now = time.time()
    write_status(
        tmp_path,
        "stopped",
        last_progress_at=_iso_ago(now, 1),
        last_heartbeat_at=_iso_ago(now, 200),
        thinking={"since_at": _iso_ago(now, 700), "current_seconds": 700, "current_chunks": 10},
    )
    os.utime(tmp_path / "stopped.jsonl", (now - 500, now - 500))
    row = status_one(tmp_path, "stopped", 180, now, thinking_stall_seconds=600)
    assert row["state"] == "STALLED"
    assert "THINKING_RUNAWAY" not in row["alerts"]


def test_exited_task_never_reports_runaway(tmp_path: Path) -> None:
    now = time.time()
    write_status(
        tmp_path,
        "exited",
        exited=True,
        last_progress_at=_iso_ago(now, 700),
        last_heartbeat_at=_iso_ago(now, 1),
        thinking={"since_at": _iso_ago(now, 700), "current_seconds": 700, "current_chunks": 10},
    )
    row = status_one(tmp_path, "exited", 180, now, thinking_stall_seconds=600)
    assert row["state"] == "ABORTED_NO_RESULT"
    assert "THINKING_RUNAWAY" not in row["alerts"]


def test_log_bloat_alert(tmp_path: Path) -> None:
    write_status(tmp_path, "bloated", log_bytes={"jsonl": 20, "stderr": 5})
    row = status_one(tmp_path, "bloated", log_bytes_limit=10)
    assert "LOG_BLOAT" in row["alerts"]
    assert row["anomaly"] is True


def test_wait_returns_partial_anomaly_for_runaway(tmp_path: Path) -> None:
    now = time.time()
    write_status(
        tmp_path,
        "runaway",
        last_progress_at=_iso_ago(now, 10),
        last_heartbeat_at=_iso_ago(now, 1),
        thinking={"since_at": _iso_ago(now, 10), "current_seconds": 10, "current_chunks": 2},
    )
    payload, code = wait_for_tasks(
        tmp_path,
        "runaway",
        max_wait_seconds=0,
        thinking_stall_seconds=1,
    )
    assert code == 3
    assert payload["exit_reason"] == "PARTIAL_ANOMALY"
    assert payload["anomalies"] == ["runaway"]


def test_active_soft_timeout_alert_is_anomaly_and_wait_reports_partial(tmp_path: Path) -> None:
    now = time.time()
    write_status(
        tmp_path,
        "soft",
        last_progress_at=_iso_ago(now, 1),
        last_heartbeat_at=_iso_ago(now, 1),
        soft_timeout_warned=True,
        soft_timeout_at=_iso_ago(now, 5),
    )
    os.utime(tmp_path / "soft.jsonl", (now - 1, now - 1))
    row = status_one(tmp_path, "soft", 180, now)
    assert row["state"] == "RUNNING"
    assert "SOFT_TIMEOUT" in row["alerts"]
    assert row["anomaly"] is True
    payload, code = wait_for_tasks(tmp_path, "soft", max_wait_seconds=0)
    assert code == 3
    assert payload["exit_reason"] == "PARTIAL_ANOMALY"
    assert "SOFT_TIMEOUT" in payload["tasks"][0]["alerts"]


def test_terminal_done_ok_with_historical_soft_timeout_still_all_terminal(tmp_path: Path) -> None:
    write_status(
        tmp_path,
        "done",
        has_result=True,
        exited=True,
        soft_timeout_warned=True,
        soft_timeout_at="2026-01-01T00:00:00+00:00",
    )
    row = status_one(tmp_path, "done")
    assert row["state"] == "DONE_OK"
    assert "SOFT_TIMEOUT" in row["alerts"]
    payload, code = wait_for_tasks(tmp_path, "done", max_wait_seconds=0, tail_lines=0)
    assert code == 0
    assert payload["exit_reason"] == "ALL_TERMINAL"
    assert payload["remaining_active"] == []
    assert payload["tasks"][0]["alerts"] == ["SOFT_TIMEOUT"]


def test_status_one_consumes_stderr_max_turns(tmp_path: Path) -> None:
    write_status(tmp_path, "grok-mt", exited=True, has_result=False)
    (tmp_path / "grok-mt.jsonl.stderr.log").write_text(
        "warning: retrying request\nError: max turns reached\n",
        encoding="utf-8",
    )
    row = status_one(tmp_path, "grok-mt")
    assert row["state"] == "MAX_TURNS_REACHED"
    assert row["terminal"] is True
    assert row["last_error"] == "Error: max turns reached"


@pytest.mark.parametrize(
    "stderr_content,expected_snippet",
    [
        (
            "Error: Internal error: "
            + json.dumps({
                "api" + "_key": "fake-key-xyz",
                "message": "API error (status 503 Service Unavailable): upstream overloaded Bearer dummy-secret-999",
            })
            + "\n",
            "API error (status 503 Service Unavailable)",
        ),
        (
            "Error: 400 Bad Request: invalid parameter " + "tok" + "en=dummy-secret-999\n",
            "400 Bad Request",
        ),
        (
            "info: streaming\nError: response failed due to max_tokens_truncation while generating tool call\n",
            "max_tokens_truncation",
        ),
    ],
)
def test_status_one_extracts_redacted_stderr_error_summary(
    tmp_path: Path, stderr_content: str, expected_snippet: str
) -> None:
    write_status(tmp_path, "grok-err", exited=True, has_result=False)
    (tmp_path / "grok-err.jsonl.stderr.log").write_text(stderr_content, encoding="utf-8")
    row = status_one(tmp_path, "grok-err")
    assert row["state"] == "ABORTED_NO_RESULT"
    assert row["last_error"] is not None
    assert expected_snippet in row["last_error"]
    assert "fake-key-xyz" not in row["last_error"]
    assert "dummy-secret-999" not in row["last_error"]


def test_done_ok_not_affected_by_stderr_warnings(tmp_path: Path) -> None:
    write_status(tmp_path, "grok-ok", exited=True, has_result=True)
    (tmp_path / "grok-ok.jsonl.stderr.log").write_text(
        "WARN: ExperimentalWarning: fetch API\n",
        encoding="utf-8",
    )
    row = status_one(tmp_path, "grok-ok")
    assert row["state"] == "DONE_OK"
    assert row["last_error"] is None


def test_bounded_tails_reads_jsonl_stderr_log_and_redacts(tmp_path: Path) -> None:
    write_status(tmp_path, "aborted", exited=True, has_result=False)
    (tmp_path / "aborted.jsonl.stderr.log").write_text(
        "Error: API error (status 503) Bearer dummy-tail-val\n",
        encoding="utf-8",
    )
    tails = bounded_tails(tmp_path, ["aborted"], tail_lines=5)
    assert tails["aborted"]
    joined = "\n".join(tails["aborted"])
    assert "status 503" in joined
    assert "dummy-tail-val" not in joined


@pytest.mark.parametrize(
    "overrides",
    [
        {"has_result": True, "is_error": False, "exited": True, "exit_code": 1, "derived_state": "DONE_ERR"},
        {"has_result": True, "is_error": False, "exited": True, "exit_code": 1},
        {"has_result": True, "is_error": False, "exited": True, "exit_code": 0, "blocked_terminated": True},
        {"has_result": True, "is_error": False, "exited": True, "exit_code": 0, "derived_state": "DONE_ERR"},
    ],
)
def test_status_one_and_wait_never_invert_done_err_to_done_ok(tmp_path: Path, overrides: dict) -> None:
    write_status(tmp_path, "failed", **overrides)
    write_status(tmp_path, "active")
    row = status_one(tmp_path, "failed")
    assert row["state"] == "DONE_ERR"
    assert row["terminal"] is True
    assert row["anomaly"] is True

    payload, code = wait_for_tasks(tmp_path, "failed,active", max_wait_seconds=0)
    assert code == 3
    assert payload["exit_reason"] == "PARTIAL_ANOMALY"
    assert payload["anomalies"] == ["failed"]
    assert payload["remaining_active"] == ["active"]


def test_grok_benign_hooks_stderr_does_not_pollute_last_error(tmp_path: Path) -> None:
    from lib.monitor import parse_stderr_terminal

    stderr_path = tmp_path / "grok.jsonl.stderr.log"
    stderr_path.write_text(
        "Hooks loaded with 2 error(s). See /hooks or grok inspect.\n",
        encoding="utf-8",
    )
    max_turns, error = parse_stderr_terminal(stderr_path, carrier="grok")
    assert max_turns is False
    assert error is None

    stderr_path.write_text(
        "Hooks loaded with 1 error(s). See /hooks or grok inspect.\n"
        "Error: API error (status 503 Service Unavailable)\n",
        encoding="utf-8",
    )
    max_turns, error = parse_stderr_terminal(stderr_path, carrier="grok")
    assert max_turns is False
    assert error is not None and "503" in error and "Hooks loaded" not in error
