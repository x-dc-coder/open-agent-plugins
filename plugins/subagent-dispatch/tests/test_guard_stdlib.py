from __future__ import annotations

import json
import os
import subprocess
import sys
import time
from datetime import datetime, timezone
from pathlib import Path

import pytest

from lib.guard import audit_stop, evaluate
from lib.handoff import atomic_write_handoff

PLUGIN_ROOT = Path(__file__).resolve().parents[1]
CLI = PLUGIN_ROOT / "lib" / "cli.py"
PYTHON = Path(sys.executable)


def _minimal_env() -> dict[str, str]:
    env = {"PYTHONUTF8": "1", "PYTHONPATH": str(PLUGIN_ROOT)}
    for name in ("SYSTEMROOT", "WINDIR", "COMSPEC"):
        value = os.environ.get(name)
        if value is not None:
            env[name] = value
    return env


def run_stdlib(*arguments: str, stdin: dict | None = None) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        [str(PYTHON), "-S", str(CLI), *arguments],
        input=json.dumps(stdin) if stdin is not None else None,
        capture_output=True, text=True, encoding="utf-8", env=_minimal_env(), cwd=PLUGIN_ROOT, timeout=10,
    )


def valid_handoff() -> dict:
    return {"schema_version": 1, "kind": "review_findings", "task_id": "t", "created_at": "2026-12-19T00:00:00Z", "findings": [{"id": "F1", "severity": "low", "description": "d", "evidence": ["a.py:1"]}]}


def _write_done_status(tmp_path: Path) -> None:
    (tmp_path / "done.jsonl.status.json").write_text(
        json.dumps({"has_result": True, "exited": True}), encoding="utf-8"
    )


def _write_runaway_status(tmp_path: Path) -> None:
    now = time.time()
    iso = lambda offset: datetime.fromtimestamp(now - offset, timezone.utc).isoformat()
    (tmp_path / "runaway.jsonl").write_text('{"type":"AgentThoughtChunk"}\n', encoding="utf-8")
    (tmp_path / "runaway.jsonl.status.json").write_text(
        json.dumps({
            "exited": False,
            "has_result": False,
            "last_progress_at": iso(700),
            "last_heartbeat_at": iso(1),
            "thinking": {"since_at": iso(700), "current_seconds": 700, "current_chunks": 10},
        }),
        encoding="utf-8",
    )


def test_python_S_guard_session_start_allows() -> None:
    result = run_stdlib("guard", "--event", "SessionStart", "--json", stdin={"event": "SessionStart"})
    assert result.returncode == 0, result.stderr
    assert json.loads(result.stdout) == {"decision": "allow"}


def test_python_S_guard_reports_isolated_version_drift(tmp_path: Path) -> None:
    from lib.versions import snapshot_path, write_snapshot
    old = os.environ.get("XDG_STATE_HOME")
    os.environ["XDG_STATE_HOME"] = str(tmp_path / "state")
    os.environ.pop("SUBAGENT_DISPATCH_SKIP_DRIFT_CHECK", None)
    try:
        write_snapshot(snapshot_path(), {"schema_version": 1, "carriers": {"grok": {
            "path": str(tmp_path / "missing-carrier"), "drift_status": "incompatible"}}})
        result = subprocess.run(
            [str(PYTHON), "-S", str(CLI), "guard", "--event", "SessionStart", "--json"],
            input='{"event":"SessionStart"}', capture_output=True, text=True, encoding="utf-8",
            env={**_minimal_env(), "XDG_STATE_HOME": str(tmp_path / "state")}, cwd=PLUGIN_ROOT, timeout=10,
        )
        assert result.returncode == 0, result.stderr
        payload = json.loads(result.stdout)
        assert payload["decision"] == "continue"
        assert payload["code"] == "HARNESS_VERSION_DRIFT"
        script = (
            "import sys; "
            f"sys.path.insert(0, {str(PLUGIN_ROOT)!r}); "
            "from lib.guard import evaluate; evaluate({'event': 'SessionStart'}); "
            "assert not {'subprocess', 'tomllib', 'urllib.request', 'urllib.error', 'shutil'} & set(sys.modules)"
        )
        imported = subprocess.run(
            [str(PYTHON), "-S", "-c", script], capture_output=True, text=True, encoding="utf-8",
            env={**_minimal_env(), "XDG_STATE_HOME": str(tmp_path / "state")}, cwd=PLUGIN_ROOT, timeout=10,
        )
        assert imported.returncode == 0, imported.stderr
    finally:
        if old is None:
            os.environ.pop("XDG_STATE_HOME", None)
        else:
            os.environ["XDG_STATE_HOME"] = old


def test_python_S_guard_uses_real_baselines_for_version_range(tmp_path: Path) -> None:
    from lib.versions import snapshot_path, write_snapshot

    fake_bin = tmp_path / "grok"
    fake_bin.write_bytes(b"ok")
    stat = fake_bin.stat()
    state_dir = tmp_path / "state"
    env = {**_minimal_env(), "XDG_STATE_HOME": str(state_dir)}
    old = os.environ.get("XDG_STATE_HOME")
    os.environ["XDG_STATE_HOME"] = str(state_dir)
    os.environ.pop("SUBAGENT_DISPATCH_SKIP_DRIFT_CHECK", None)
    try:
        # 故意写入 drift_status=in_baseline 但 version=9.0.0，必须靠真实基线 tested_range 检出漂移。
        write_snapshot(snapshot_path(), {"schema_version": 1, "carriers": {"grok": {
            "path": str(fake_bin), "version": "grok 9.0.0", "drift_status": "in_baseline",
            "size": stat.st_size, "mtime_ns": stat.st_mtime_ns}}})
        result = subprocess.run(
            [str(PYTHON), "-S", str(CLI), "guard", "--event", "SessionStart", "--json"],
            input='{"event":"SessionStart"}', capture_output=True, text=True, encoding="utf-8",
            env=env, cwd=PLUGIN_ROOT, timeout=10,
        )
        assert result.returncode == 0, result.stderr
        payload = json.loads(result.stdout)
        assert payload["decision"] == "continue"
        assert payload["code"] == "HARNESS_VERSION_DRIFT"
        assert "outside_tested_range" in payload["message"]
    finally:
        if old is None:
            os.environ.pop("XDG_STATE_HOME", None)
        else:
            os.environ["XDG_STATE_HOME"] = old


def test_python_S_status_reports_done_ok(tmp_path: Path) -> None:
    _write_done_status(tmp_path)
    result = run_stdlib("status", "--dir", str(tmp_path), "--names", "done", "--json")
    assert result.returncode == 0, result.stderr
    assert json.loads(result.stdout)["data"]["tasks"][0]["state"] == "DONE_OK"


def test_python_S_status_reports_thinking_runaway(tmp_path: Path) -> None:
    _write_runaway_status(tmp_path)
    result = run_stdlib(
        "status", "--dir", str(tmp_path), "--names", "runaway",
        "--thinking-stall-seconds", "600", "--json",
    )
    assert result.returncode == 0, result.stderr
    row = json.loads(result.stdout)["data"]["tasks"][0]
    assert row["state"] == "THINKING_RUNAWAY"
    assert "THINKING_RUNAWAY" in row["alerts"]


def test_python_S_wait_reports_all_terminal(tmp_path: Path) -> None:
    _write_done_status(tmp_path)
    result = run_stdlib("wait", "--dir", str(tmp_path), "--names", "done", "--max-wait-seconds", "0", "--tail-lines", "1", "--json")
    assert result.returncode == 0, result.stderr
    assert json.loads(result.stdout)["data"]["exit_reason"] == "ALL_TERMINAL"


def test_pre_denies_existing_handoff_overwrite(tmp_path: Path) -> None:
    work = tmp_path / ".work"
    target = atomic_write_handoff(valid_handoff(), work / "review.json")
    request = {"event": "PreToolUse", "tool_name": "write_file", "tool_args": {"file_path": str(target)}}
    assert evaluate(request)["decision"] == "deny"


def test_pre_allows_write_inside_home_artifact_dir() -> None:
    ordinary = {"event": "PreToolUse", "tool_name": "write_file", "tool_args": {"file_path": str(Path.home() / "ArtifactDir" / "note.md")}}
    assert evaluate(ordinary)["decision"] == "allow"


@pytest.mark.parametrize(
    "command",
    [
        "Set-Content .work/review.json '{}'",
        "echo {} > .work/review.json",
        "Get-Content a.json | Out-File .work\\review.json",
        "echo '{\"kind\":\"review_findings\"}' | tee .work/review.json",
        "tee -a .work/review.json",
        "echo '{}' | tee --append .work/review.json",
        "echo '{}' | Tee-Object .work/review.json",
        "echo x>.work/review.json",
        "printf '{}'>>.work/review.json",
        "New-Item > .work/review.json -ItemType Directory",
    ],
)
def test_pre_denies_shell_write_to_handoff(command: str) -> None:
    request = {"event": "PreToolUse", "tool_name": "run_command", "tool_args": {"command": command}}
    assert evaluate(request)["decision"] == "deny"


@pytest.mark.parametrize(
    "command",
    [
        "cat .work/review.json",
        "grep review .work/review.json",
        "echo hi | tee other.txt",
        "cat .work/review.json | tee other.txt",
    ],
)
def test_pre_allows_readonly_handoff_commands_and_non_handoff_tee(command: str) -> None:
    request = {"event": "PreToolUse", "tool_name": "run_command", "tool_args": {"command": command}}
    assert evaluate(request)["decision"] == "allow"


def test_pre_allows_directory_creation_and_stderr_merge() -> None:
    benign = {
        "event": "PreToolUse",
        "tool_name": "run_command",
        "tool_args": {"command": "New-Item -ItemType Directory -Force -Path 'x\\.work' | Out-Null; grok inspect --json 2>&1"},
    }
    assert evaluate(benign)["decision"] == "allow"


def test_post_denies_invalid_handoff_schema(tmp_path: Path) -> None:
    work = tmp_path / ".work"
    work.mkdir()
    target = work / "review.json"
    target.write_text('{"kind":"review_findings"}', encoding="utf-8")
    post = {"event": "PostToolUse", "tool_name": "write_file", "tool_args": {"file_path": str(target)}}
    result = evaluate(post)
    assert result["decision"] == "continue"
    assert "Schema" in result["message"]


def test_post_allows_valid_handoff_schema(tmp_path: Path) -> None:
    work = tmp_path / ".work"
    work.mkdir()
    target = work / "review.json"
    post = {"event": "PostToolUse", "tool_name": "write_file", "tool_args": {"file_path": str(target)}}
    atomic_write_handoff(valid_handoff(), target)
    assert evaluate(post)["decision"] == "allow"


def test_stop_reports_remaining_active_tasks(tmp_path: Path, monkeypatch) -> None:
    monkeypatch.setenv("SUBAGENT_DISPATCH_WATCH_DIR", str(tmp_path))
    (tmp_path / "active.jsonl.status.json").write_text(json.dumps({"exited": False, "has_result": False}), encoding="utf-8")
    (tmp_path / "active.jsonl").write_text('{"type":"system"}\n', encoding="utf-8")
    result = evaluate({"event": "Stop"})
    assert result["code"] == "ACTIVE_TASKS_REMAIN"
    assert audit_stop()["active_tasks"][0]["name"] == "active"


def test_stop_reports_thinking_runaway_as_active(tmp_path: Path, monkeypatch) -> None:
    monkeypatch.setenv("SUBAGENT_DISPATCH_WATCH_DIR", str(tmp_path))
    _write_runaway_status(tmp_path)
    result = evaluate({"event": "Stop"})
    assert result["code"] == "ACTIVE_TASKS_REMAIN"
    assert "runaway=THINKING_RUNAWAY" in result["message"]
    assert audit_stop()["active_tasks"][0]["state"] == "THINKING_RUNAWAY"


def test_stop_audits_two_level_default_output_tree(tmp_path, monkeypatch):
    monkeypatch.delenv("SUBAGENT_DISPATCH_WATCH_DIR", raising=False)
    run_dir = tmp_path / "skills-output" / "subagent-dispatch" / "subagent-dispatch" / "20261221-120000"
    run_dir.mkdir(parents=True)
    (run_dir / "nested.jsonl.status.json").write_text(json.dumps({"exited": False, "has_result": False}), encoding="utf-8")
    result = evaluate({"event": "Stop", "workspace_root": str(tmp_path)})
    assert result["code"] == "ACTIVE_TASKS_REMAIN"
    assert audit_stop({"workspace_root": str(tmp_path)})["active_tasks"][0]["name"] == "nested"


def test_stop_allows_when_all_tasks_terminal(tmp_path: Path, monkeypatch) -> None:
    monkeypatch.setenv("SUBAGENT_DISPATCH_WATCH_DIR", str(tmp_path))
    (tmp_path / "active.jsonl.status.json").write_text(json.dumps({"has_result": True, "exited": True}), encoding="utf-8")
    (tmp_path / "active.jsonl").write_text('{"type":"system"}\n', encoding="utf-8")
    assert evaluate({"event": "Stop"})["decision"] == "allow"


def test_unknown_event_allows() -> None:
    assert evaluate({"event": "SubagentStop"})["decision"] == "allow"


def test_guard_malformed_payload_fails_open() -> None:
    result = run_stdlib("guard", stdin={"broken": True})
    assert result.returncode == 0
    assert json.loads(result.stdout)["decision"] == "allow"


def test_guard_invalid_json_fails_open() -> None:
    result = subprocess.run(
        [str(PYTHON), "-S", str(CLI), "guard"],
        input="{", capture_output=True, text=True, encoding="utf-8",
        env=_minimal_env(), cwd=PLUGIN_ROOT, timeout=10,
    )
    assert result.returncode == 0
    assert json.loads(result.stdout)["code"] == "HOOK_FAIL_OPEN"


def test_module_entry_runs_with_python_S(tmp_path: Path) -> None:
    _write_done_status(tmp_path)
    result = subprocess.run(
        [str(PYTHON), "-S", "-m", "lib.cli", "status", "--dir", str(tmp_path), "--names", "done", "--json"],
        capture_output=True, text=True, encoding="utf-8",
        env=_minimal_env(), cwd=PLUGIN_ROOT, timeout=10,
    )
    assert result.returncode == 0, result.stderr
    assert json.loads(result.stdout)["data"]["tasks"][0]["state"] == "DONE_OK"


def test_importing_cli_keeps_guard_hot_path_stdlib_only() -> None:
    script = (
        "import sys; "
        f"sys.path.insert(0, {str(PLUGIN_ROOT)!r}); "
        "import lib.cli; "
        "assert 'tomllib' not in sys.modules, 'tomllib imported'; "
        "assert 'urllib.request' not in sys.modules, 'urllib.request imported'; "
        "assert 'urllib.error' not in sys.modules, 'urllib.error imported'; "
        "assert 'subprocess' not in sys.modules, 'subprocess imported'; "
        "assert 'shutil' not in sys.modules, 'shutil imported'; "
        "nonstdlib=sorted({name.split('.')[0] for name in sys.modules "
        "if name.split('.')[0] not in sys.stdlib_module_names "
        "and name.split('.')[0] not in {'lib', '__main__'}}); "
        "assert not nonstdlib, nonstdlib"
    )
    result = subprocess.run(
        [str(PYTHON), "-S", "-c", script],
        capture_output=True, text=True, encoding="utf-8", timeout=10,
    )
    assert result.returncode == 0, result.stderr
