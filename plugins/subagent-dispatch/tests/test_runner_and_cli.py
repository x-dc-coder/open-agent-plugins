from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
import threading
import time
from datetime import datetime, timezone
from pathlib import Path

import pytest

from lib import doctor as doctor_module
from lib.config import load_config

ROOT = Path(__file__).resolve().parents[1]
CLI = ROOT / "lib" / "cli.py"


def config(tmp_path: Path) -> Path:
    path = tmp_path / "config.toml"
    path.write_text('[ugw]\nbase_url="https://ugw.example.invalid"\napi_key="test-key-value"\n[models.fake]\nharness="grok"\ncarrier_model="fake-model"\ntimeout_sec=5\n', encoding="utf-8")
    return path


def write_fake_carrier(bindir: Path, name: str, script: Path) -> Path:
    """Create a cross-platform executable wrapper around a fake Python carrier script."""
    if os.name == "nt":
        binary = bindir / f"{name}.bat"
        binary.write_text(f'@"{sys.executable}" -S "{script.as_posix()}" %*\n', encoding="utf-8")
    else:
        binary = bindir / name
        binary.write_text(f'#!/bin/sh\nexec "{sys.executable}" -S "{script.as_posix()}" "$@"\n', encoding="utf-8")
        binary.chmod(0o755)
    return binary


def isolated_env(
    tmp_path: Path,
    bindir: Path,
    config_path: Path,
    *,
    include_git: bool = False,
    extra: dict[str, str] | None = None,
) -> dict[str, str]:
    """Build a minimal isolated environment that never inherits host carrier binaries or secrets."""
    keep_keys = (
        ("SYSTEMROOT", "WINDIR", "COMSPEC", "PATHEXT", "TEMP", "TMP")
        if os.name == "nt"
        else ("HOME", "TMPDIR", "LANG", "LC_ALL")
    )
    env = {k: v for k in keep_keys if (v := os.environ.get(k))}
    home_dir = tmp_path / "home"
    home_dir.mkdir(exist_ok=True)
    env["HOME"] = str(home_dir)
    if os.name == "nt":
        env["USERPROFILE"] = str(home_dir)
    path_entries = [str(bindir), str(Path(sys.executable).parent)]
    if include_git:
        git_bin = shutil.which("git")
        if git_bin:
            path_entries.append(str(Path(git_bin).parent))
    env["PATH"] = os.pathsep.join(dict.fromkeys(path_entries))
    env["SUBAGENT_DISPATCH_CONFIG"] = str(config_path)
    env["XDG_STATE_HOME"] = str(tmp_path / "state")
    env["PYTHONUTF8"] = "1"
    if extra:
        env.update(extra)
    return env


def fake_binary(tmp_path: Path) -> Path:
    bindir = tmp_path / "bin"
    bindir.mkdir()
    script = tmp_path / "fake.py"
    script.write_text(
        "import json, os, sys, time\n"
        "mode = os.environ.get('FAKE_MODE', 'ok')\n"
        "def emit(value): print(json.dumps(value), flush=True)\n"
        "emit({'type':'system','subtype':'init','session_id':'fake-session','model':'fake-model'})\n"
        "if mode == 'abort': sys.exit(1)\n"
        "if mode == 'timeout': time.sleep(30)\n"
        "if mode == 'empty':\n"
        "    emit({'type':'result','subtype':'success','is_error':False,'result':'','duration_ms':3})\n"
        "    sys.exit(0)\n"
        "if mode == 'think':\n"
        "    for index in range(3):\n"
        "        emit({'type':'AgentThoughtChunk','chunk_type':'thinking','index':index})\n"
        "        time.sleep(0.02)\n"
        "if mode == 'think-forever':\n"
        "    index = 0\n"
        "    while True:\n"
        "        emit({'type':'AgentThoughtChunk','chunk_type':'thinking','index':index})\n"
        "        index += 1\n"
        "        time.sleep(0.05)\n"
        "emit({'type':'assistant','message':{'role':'assistant','content':[{'type':'text','text':'working Bearer test-key-value'}]}})\n"
        "if mode == 'slow': time.sleep(1)\n"
        "emit({'type':'result','subtype':'success','is_error':mode == 'err','result':'FINAL Bearer test-key-value','duration_ms':12})\n",
        encoding="utf-8",
    )
    write_fake_carrier(bindir, "grok", script)
    return bindir


def environment(tmp_path: Path, bindir: Path):
    return isolated_env(tmp_path, bindir, config(tmp_path), extra={"FAKE_MODE": "ok"})


def invoke(tmp_path: Path, *extra: str, env=None, no_skill=True):
    policy = ["--no-skill"] if no_skill else []
    return subprocess.run(
        [sys.executable, "-S", str(CLI), "run", "--model", "fake", "--mode", "A1", "--slug", "task", *policy, "--prompt-text", "hello", "--json", *extra],
        cwd=tmp_path, env=env or environment(tmp_path, fake_binary(tmp_path)), capture_output=True, text=True, encoding="utf-8", timeout=20,
    )


def test_run_requires_explicit_skill_policy_and_writes_error_sidecar(tmp_path):
    result = invoke(tmp_path, "--dir", str(tmp_path / "out"), no_skill=False)
    assert result.returncode == 2
    status = json.loads((tmp_path / "out" / "task.jsonl.status.json").read_text(encoding="utf-8"))
    assert status["exited"] and status["is_error"] and status["aborted_without_result"]
    result = subprocess.run([sys.executable, "-S", str(CLI), "run", "--model", "fake", "--mode", "A1", "--slug", "x", "--dir", str(tmp_path), "--skill", "x", "--no-skill", "--prompt-text", "hi"], capture_output=True, text=True, encoding="utf-8", timeout=10)
    assert result.returncode == 2


def test_dry_run_and_default_output_and_done_ok(tmp_path):
    bindir = fake_binary(tmp_path)
    env = environment(tmp_path, bindir)
    dry = invoke(tmp_path, "--dir", str(tmp_path / "dry"), "--dry-run", env=env)
    assert dry.returncode == 0, dry.stdout + dry.stderr
    payload = json.loads(dry.stdout)
    assert payload["status"] == "ok" and payload["data"]["spec"]["carrier"] == "grok"
    assert not (tmp_path / "dry").exists()
    result = invoke(tmp_path, env=env)
    assert result.returncode == 0, result.stdout + result.stderr
    data = json.loads(result.stdout)["data"]["run"]
    assert data["state"] == "DONE_OK" and data["model_id"] == "fake"
    status_path = Path(data["status_path"])
    assert status_path.parent.parent.name == "subagent-dispatch"
    status = json.loads(status_path.read_text(encoding="utf-8"))
    assert status["exited"] and status["num_turns"] == 1
    assert status["assistant_turn_count"] == 1
    assert "test-key-value" not in status_path.read_text(encoding="utf-8")
    history = tmp_path / "state" / "agent-plugins" / "subagent-dispatch" / "history.jsonl"
    assert len(history.read_text(encoding="utf-8").splitlines()) == 1
    assert "test-key-value" not in history.read_text(encoding="utf-8")
    stderr_path = status_path.parent / "task.jsonl.stderr.log"
    if stderr_path.exists():
        assert "test-key-value" not in stderr_path.read_text(encoding="utf-8")


def test_done_ok_writes_result_file_and_reports_extract_failure_honestly(tmp_path):
    env = environment(tmp_path, fake_binary(tmp_path))
    ok = invoke(tmp_path, "--dir", str(tmp_path / "ok"), env=env)
    assert ok.returncode == 0, ok.stdout + ok.stderr
    run = json.loads(ok.stdout)["data"]["run"]
    assert run["state"] == "DONE_OK" and run["has_result"] is True
    result_path = Path(run["result_path"])
    assert result_path == tmp_path / "ok" / "task.result.md"
    assert result_path.is_file()
    report = result_path.read_text(encoding="utf-8")
    assert "- State: DONE_OK" in report and "- Carrier: grok" in report
    assert "FINAL" in report and "test-key-value" not in report
    assert "result_extract_error" not in run

    failed_env = {**env, "FAKE_MODE": "empty"}
    failed = invoke(tmp_path, "--dir", str(tmp_path / "empty"), env=failed_env)
    assert failed.returncode == 0, failed.stdout + failed.stderr
    failed_run = json.loads(failed.stdout)["data"]["run"]
    assert failed_run["state"] == "DONE_OK" and failed_run["has_result"] is True
    assert failed_run["result_path"] is None
    assert failed_run.get("result_extract_error")
    assert not (tmp_path / "empty" / "task.result.md").exists()
    failed_status = json.loads((tmp_path / "empty" / "task.jsonl.status.json").read_text(encoding="utf-8"))
    assert failed_status["has_result"] is True and failed_status["result_path"] is None


def test_run_emits_throttled_stderr_progress_and_respects_quiet(tmp_path):
    env = environment(tmp_path, fake_binary(tmp_path))
    loud = invoke(tmp_path, "--dir", str(tmp_path / "loud"), env=env)
    assert loud.returncode == 0, loud.stdout + loud.stderr
    assert json.loads(loud.stdout)["data"]["run"]["state"] == "DONE_OK"
    assert "[subagent-dispatch] task STARTING" in loud.stderr
    assert "[subagent-dispatch] task RUNNING" in loud.stderr
    assert "[subagent-dispatch] task DONE_OK" in loud.stderr
    assert "test-key-value" not in loud.stderr
    quiet = invoke(tmp_path, "--dir", str(tmp_path / "quiet"), "--quiet", env=env)
    assert quiet.returncode == 0, quiet.stdout + quiet.stderr
    assert json.loads(quiet.stdout)["data"]["run"]["state"] == "DONE_OK"
    assert "[subagent-dispatch]" not in quiet.stderr


@pytest.mark.parametrize("mode,expected_state", [("err", "DONE_ERR"), ("abort", "ABORTED_NO_RESULT")])
def test_run_terminal_failures_exit_three(tmp_path, mode, expected_state):
    env = environment(tmp_path, fake_binary(tmp_path))
    env["FAKE_MODE"] = mode
    result = invoke(tmp_path, "--dir", str(tmp_path / "out"), env=env)
    assert result.returncode == 3, result.stdout + result.stderr
    envelope = json.loads(result.stdout)
    status = envelope["error"]["details"]["status"]
    assert status["derived_state"] == expected_state


def test_timeout_kills_process_tree_and_writes_state(tmp_path):
    env = environment(tmp_path, fake_binary(tmp_path))
    env["FAKE_MODE"] = "timeout"
    started = time.monotonic()
    result = invoke(tmp_path, "--dir", str(tmp_path / "out"), "--timeout-seconds", "1", env=env)
    assert result.returncode == 4, result.stdout + result.stderr
    assert time.monotonic() - started < 15
    status = json.loads((tmp_path / "out" / "task.jsonl.status.json").read_text(encoding="utf-8"))
    assert status["timed_out"] and status["aborted_without_result"] and status["derived_state"] == "ABORTED_NO_RESULT"


def test_thinking_metrics_and_progress_line(tmp_path):
    env = environment(tmp_path, fake_binary(tmp_path))
    env["FAKE_MODE"] = "think"
    result = invoke(
        tmp_path,
        "--dir", str(tmp_path / "out"),
        "--thinking-stall-chunks", "1",
        env=env,
    )
    assert result.returncode == 0, result.stdout + result.stderr
    status = json.loads((tmp_path / "out" / "task.jsonl.status.json").read_text(encoding="utf-8"))
    assert status["thinking"]["total_chunks"] == 3
    assert status["thinking"]["current_chunks"] == 0
    assert status["thinking"]["segments"] == 1
    assert status["log_bytes"]["jsonl"] > 0
    assert "think=" in result.stderr and "/1c" in result.stderr


@pytest.mark.parametrize("ratio", ["-0.1", "1.0", "1.5", "nan"])
def test_soft_timeout_ratio_out_of_range_exits_two(tmp_path, ratio):
    env = environment(tmp_path, fake_binary(tmp_path))
    result = invoke(tmp_path, "--dir", str(tmp_path / "out"), "--dry-run", "--soft-timeout-ratio", ratio, env=env)
    assert result.returncode == 2, result.stdout + result.stderr


def test_soft_timeout_defaults_and_model_timeout_fallback(tmp_path):
    env = environment(tmp_path, fake_binary(tmp_path))
    result = invoke(tmp_path, "--dir", str(tmp_path / "out"), env=env)
    assert result.returncode == 0, result.stdout + result.stderr
    status = json.loads((tmp_path / "out" / "task.jsonl.status.json").read_text(encoding="utf-8"))
    assert status["timeout_seconds"] == 5
    assert status["soft_timeout_ratio"] == 0.8
    assert status["soft_timeout_warned"] is False
    assert status["soft_timeout_at"] is None
    assert status["soft_timeout_delivery"] == "sidecar+stderr+wait-alert"
    assert "SOFT_TIMEOUT" not in result.stderr


def test_soft_timeout_warns_once_without_killing_and_hard_timeout_exits_four(tmp_path):
    env = environment(tmp_path, fake_binary(tmp_path))
    env["FAKE_MODE"] = "timeout"
    result = invoke(
        tmp_path,
        "--dir", str(tmp_path / "out"),
        "--timeout-seconds", "2",
        "--soft-timeout-ratio", "0.5",
        env=env,
    )
    assert result.returncode == 4, result.stdout + result.stderr
    status = json.loads((tmp_path / "out" / "task.jsonl.status.json").read_text(encoding="utf-8"))
    assert status["soft_timeout_warned"] is True
    assert status["soft_timeout_at"]
    datetime.fromisoformat(status["soft_timeout_at"])
    assert status["soft_timeout_delivery"] == "sidecar+stderr+wait-alert"
    assert status["timed_out"] is True and status["derived_state"] == "ABORTED_NO_RESULT"
    assert status["exit_code"] == 4
    assert result.stderr.count("SOFT_TIMEOUT") == 1
    assert "live_request=unsupported" in result.stderr
    assert "不支持运行中实时注入" in result.stderr
    assert "已注入" not in result.stderr


def test_soft_timeout_ratio_zero_disables_soft_threshold(tmp_path):
    env = environment(tmp_path, fake_binary(tmp_path))
    env["FAKE_MODE"] = "timeout"
    result = invoke(
        tmp_path,
        "--dir", str(tmp_path / "out"),
        "--timeout-seconds", "1",
        "--soft-timeout-ratio", "0",
        env=env,
    )
    assert result.returncode == 4, result.stdout + result.stderr
    status = json.loads((tmp_path / "out" / "task.jsonl.status.json").read_text(encoding="utf-8"))
    assert status["soft_timeout_warned"] is False
    assert status["soft_timeout_at"] is None
    assert status["soft_timeout_delivery"] == "disabled"
    assert "SOFT_TIMEOUT" not in result.stderr


def test_thinking_forever_still_times_out_and_keeps_heartbeat_separate(tmp_path):
    env = environment(tmp_path, fake_binary(tmp_path))
    env["FAKE_MODE"] = "think-forever"
    result = invoke(
        tmp_path,
        "--dir", str(tmp_path / "out"),
        "--timeout-seconds", "1",
        "--thinking-stall-chunks", "2",
        env=env,
    )
    assert result.returncode == 4, result.stdout + result.stderr
    status = json.loads((tmp_path / "out" / "task.jsonl.status.json").read_text(encoding="utf-8"))
    assert status["timed_out"] is True
    assert status["derived_state"] == "ABORTED_NO_RESULT"
    assert status["thinking"]["total_chunks"] >= 2
    assert status["last_progress_at"] < status["last_heartbeat_at"]
    assert status["log_bytes"]["jsonl"] > 0


def test_audit_stop_reports_thinking_runaway(tmp_path):
    now = time.time()
    iso = lambda offset: datetime.fromtimestamp(now - offset, timezone.utc).isoformat()
    out = tmp_path / "out"
    out.mkdir()
    (out / "runaway.jsonl").write_text('{"type":"AgentThoughtChunk"}\n', encoding="utf-8")
    (out / "runaway.jsonl.status.json").write_text(
        json.dumps({
            "exited": False,
            "has_result": False,
            "last_progress_at": iso(10),
            "last_heartbeat_at": iso(1),
            "thinking": {"since_at": iso(10), "current_seconds": 10, "current_chunks": 2},
        }),
        encoding="utf-8",
    )
    result = subprocess.run(
        [
            sys.executable, "-S", str(CLI), "audit-stop", "--dir", str(out),
            "--names", "runaway", "--thinking-stall-seconds", "1", "--json",
        ],
        capture_output=True, text=True, encoding="utf-8", timeout=10,
    )
    assert result.returncode == 0, result.stderr
    active = json.loads(result.stdout)["data"]["active_tasks"]
    assert active[0]["state"] == "THINKING_RUNAWAY"
    assert "THINKING_RUNAWAY" in active[0]["alerts"]


def test_audit_stop_default_scan_uses_threshold_arguments(tmp_path):
    now = time.time()
    iso = lambda offset: datetime.fromtimestamp(now - offset, timezone.utc).isoformat()
    out = tmp_path / "watch"
    out.mkdir()
    (out / "runaway.jsonl").write_text('{"type":"AgentThoughtChunk"}\n', encoding="utf-8")
    (out / "runaway.jsonl.status.json").write_text(
        json.dumps({
            "exited": False,
            "has_result": False,
            "last_progress_at": iso(10),
            "last_heartbeat_at": iso(1),
            "thinking": {"since_at": iso(10), "current_seconds": 10, "current_chunks": 2},
        }),
        encoding="utf-8",
    )
    result = subprocess.run(
        [
            sys.executable, "-S", str(CLI), "audit-stop",
            "--thinking-stall-seconds", "1", "--json",
        ],
        capture_output=True, text=True, encoding="utf-8", timeout=10,
        env={**os.environ, "SUBAGENT_DISPATCH_WATCH_DIR": str(out)},
    )
    assert result.returncode == 0, result.stderr
    active = json.loads(result.stdout)["data"]["active_tasks"]
    assert active[0]["state"] == "THINKING_RUNAWAY"


@pytest.mark.parametrize(
    "option",
    ["--thinking-stall-seconds", "--thinking-stall-chunks", "--log-bytes-limit"],
)
def test_nonpositive_threshold_arguments_exit_two(tmp_path, option):
    result = subprocess.run(
        [
            sys.executable, "-S", str(CLI), "status", "--dir", str(tmp_path),
            "--names", "task", option, "0", "--json",
        ],
        capture_output=True, text=True, encoding="utf-8", timeout=10,
    )
    assert result.returncode == 2


def test_starting_sidecar_is_visible_during_run(tmp_path):
    bindir = fake_binary(tmp_path)
    env = environment(tmp_path, bindir)
    env["FAKE_MODE"] = "slow"
    holder = {}

    def worker():
        holder["result"] = invoke(tmp_path, "--dir", str(tmp_path / "out"), env=env)

    thread = threading.Thread(target=worker)
    thread.start()
    deadline = time.monotonic() + 5
    observed = None
    status_path = tmp_path / "out" / "task.jsonl.status.json"
    while time.monotonic() < deadline:
        if status_path.exists():
            observed = json.loads(status_path.read_text(encoding="utf-8"))
            if observed.get("event_count", 0) >= 1:
                break
        time.sleep(0.02)
    thread.join(timeout=15)
    assert observed is not None and observed["started_at"] and observed["carrier"] == "grok"
    assert holder["result"].returncode == 0


def test_doctor_success_and_failure_exit_codes(tmp_path, monkeypatch):
    cfg = load_config(config(tmp_path))
    monkeypatch.setattr(doctor_module, "load_config", lambda: cfg)
    monkeypatch.setattr(doctor_module, "resolve_models", lambda cfg: {"models": [], "warnings": []})
    monkeypatch.setattr(
        doctor_module.shutil,
        "which",
        lambda name: sys.executable if name == sys.executable else ("resolved" if name == "grok" else None),
    )
    payload, code = doctor_module.doctor()
    assert code == 0 and payload["ok"]
    cfg.models["fake"]["auth_check"] = [sys.executable, "-c", "print('ready')"]
    payload, code = doctor_module.doctor()
    auth_checks = [item for item in payload["checks"] if item["name"] == "auth:fake"]
    assert code == 0 and payload["ok"] and len(auth_checks) == 1 and auth_checks[0]["ok"]
    cfg.models["fake"]["auth_check"] = ["missing-auth", "--json"]
    payload, code = doctor_module.doctor()
    auth_checks = [item for item in payload["checks"] if item["name"] == "auth:fake"]
    assert code == 5 and not payload["ok"] and len(auth_checks) == 1 and "missing-auth" in auth_checks[0]["detail"]
    monkeypatch.setattr(doctor_module, "load_config", lambda: (_ for _ in ()).throw(doctor_module.ConfigError("bad config")))
    with pytest.raises(doctor_module.DoctorError) as error:
        doctor_module.doctor()
    assert error.value.code == 2


def test_help_and_guard_stdlib_gates():
    help_result = subprocess.run([sys.executable, "-S", str(CLI), "--help"], capture_output=True, text=True, encoding="utf-8", timeout=10)
    assert help_result.returncode == 0 and "models" in help_result.stdout
    guard = subprocess.run([sys.executable, "-S", str(CLI), "guard", "--event", "SessionStart", "--json"], input='{"event":"SessionStart"}', capture_output=True, text=True, encoding="utf-8", timeout=10)
    assert guard.returncode == 0 and json.loads(guard.stdout) == {"decision": "allow"}


def test_step_b2_preserves_dirty_worktree_and_reports_done_err_on_nonzero_exit(tmp_path):
    repo = tmp_path / "repo"
    repo.mkdir()
    subprocess.run(["git", "init", "-b", "master"], cwd=repo, check=True, capture_output=True)
    subprocess.run(["git", "config", "user.email", "test@example.invalid"], cwd=repo, check=True, capture_output=True)
    subprocess.run(["git", "config", "user.name", "Test"], cwd=repo, check=True, capture_output=True)
    (repo / "README.md").write_text("init\n", encoding="utf-8")
    subprocess.run(["git", "add", "README.md"], cwd=repo, check=True, capture_output=True)
    subprocess.run(["git", "commit", "-m", "init"], cwd=repo, check=True, capture_output=True)

    bindir = tmp_path / "step-bin"
    bindir.mkdir()
    script = tmp_path / "fake_step.py"
    script.write_text(
        "import json, pathlib, sys\n"
        "args = sys.argv[1:]\n"
        "cwd = pathlib.Path(args[args.index('--cwd') + 1])\n"
        "(cwd / 'fixed.txt').write_text('preserved', encoding='utf-8')\n"
        "for item in [\n"
        "    {'type': 'session', 'id': 'sess-issue50'},\n"
        "    {'type': 'tool_execution_end', 'toolName': 'run_command', 'result': {'isError': True, 'terminate': True}, 'isError': True, 'executed': False, 'notExecuted': {'kind': 'blocked', 'by': 'no_approver'}},\n"
        "    {'type': 'agent_end', 'willRetry': False, 'messageCount': 2},\n"
        "]:\n"
        "    print(json.dumps(item), flush=True)\n"
        "sys.exit(1)\n",
        encoding="utf-8",
    )
    write_fake_carrier(bindir, "step", script)

    cfg = tmp_path / "step-config.toml"
    cfg.write_text(
        '[ugw]\nbase_url = "https://ugw.example.invalid"\napi_key = "test-key-value"\ntimeout_sec = 5\n\n'
        '[models.fake-step]\nharness = "step"\ncarrier_model = "step/step-5"\nsource = "direct"\n'
        'tags = ["coding"]\ntimeout_sec = 30\n',
        encoding="utf-8",
    )
    env = isolated_env(tmp_path, bindir, cfg, include_git=True)
    out = tmp_path / "out"
    result = subprocess.run(
        [
            sys.executable, "-S", str(CLI), "run",
            "--model", "fake-step", "--mode", "B2", "--slug", "issue50-repro",
            "--no-skill", "--dir", str(out), "--prompt-text", "fix it", "--json",
        ],
        cwd=repo, env=env, capture_output=True, text=True, encoding="utf-8", timeout=20,
    )
    assert result.returncode == 3, result.stdout + result.stderr
    status = json.loads((out / "issue50-repro.jsonl.status.json").read_text(encoding="utf-8"))
    assert status["derived_state"] == "DONE_ERR"
    assert status["exit_code"] == 3
    assert status["permission_error"] is True
    worktree = Path(status["worktree_path"])
    assert worktree.exists()
    assert (worktree / "fixed.txt").read_text(encoding="utf-8") == "preserved"
    subprocess.run(["git", "worktree", "remove", "--force", str(worktree)], cwd=repo, check=False, capture_output=True)


def test_run_and_plan_harness_override_uses_fallback_and_effective_env(tmp_path):
    cfg_path = tmp_path / "config.toml"
    cfg_path.write_text(
        '[ugw]\nbase_url = "https://ugw.example.invalid"\napi_key = "test-key"\ntimeout_sec = 5\n\n'
        '[models.deepseek-flash]\n'
        'harness = "tianshu"\n'
        'carrier_model = "ugw:deepseek-flash"\n'
        'fallback_harness = "grok"\n'
        'fallback_carrier_model = "deepseek-flash"\n'
        'timeout_sec = 45\n\n'
        '[harnesses.tianshu.env]\n'
        'RIVET_TOOL_PRESET = "minimal"\n\n'
        '[harnesses.grok.env]\n'
        'HTTPS_PROXY = "http://grok-proxy.example.invalid:7890"\n',
        encoding="utf-8",
    )
    env = isolated_env(tmp_path, tmp_path, cfg_path)

    # run --dry-run --harness grok switches to fallback carrier, carrier_model, and effective harness env.
    res_fb = subprocess.run(
        [
            sys.executable, "-S", str(CLI), "run",
            "--model", "deepseek-flash", "--harness", "grok", "--mode", "A1",
            "--slug", "fb-a1", "--no-skill", "--prompt-text", "review", "--dry-run", "--json",
        ],
        cwd=tmp_path, env=env, capture_output=True, text=True, encoding="utf-8", timeout=10,
    )
    assert res_fb.returncode == 0, res_fb.stdout + res_fb.stderr
    fb_data = json.loads(res_fb.stdout)["data"]
    assert fb_data["carrier"] == "grok"
    assert fb_data["model"] == "deepseek-flash"
    assert fb_data["spec"]["carrier"] == "grok"
    assert fb_data["spec"]["model_id"] == "deepseek-flash"
    assert fb_data["spec"]["env"].get("HTTPS_PROXY") == "http://grok-proxy.example.invalid:7890"
    assert "RIVET_TOOL_PRESET" not in fb_data["spec"]["env"]

    # run --dry-run --harness tianshu explicitly selects primary harness and primary env.
    res_primary = subprocess.run(
        [
            sys.executable, "-S", str(CLI), "run",
            "--model", "deepseek-flash", "--harness", "tianshu", "--mode", "A2",
            "--slug", "pri-a2", "--no-skill", "--prompt-text", "review", "--dry-run", "--json",
        ],
        cwd=tmp_path, env=env, capture_output=True, text=True, encoding="utf-8", timeout=10,
    )
    assert res_primary.returncode == 0, res_primary.stdout + res_primary.stderr
    pri_data = json.loads(res_primary.stdout)["data"]
    assert pri_data["carrier"] == "tianshu"
    assert pri_data["model"] == "ugw:deepseek-flash"
    assert pri_data["spec"]["env"].get("RIVET_TOOL_PRESET") == "minimal"
    assert "HTTPS_PROXY" not in pri_data["spec"]["env"]

    # Unsupported --harness exits 2 and reports allowed primary + fallback harnesses.
    res_bad = subprocess.run(
        [
            sys.executable, "-S", str(CLI), "run",
            "--model", "deepseek-flash", "--harness", "claude", "--mode", "A1",
            "--slug", "bad-h", "--no-skill", "--prompt-text", "review", "--dry-run", "--json",
        ],
        cwd=tmp_path, env=env, capture_output=True, text=True, encoding="utf-8", timeout=10,
    )
    assert res_bad.returncode == 2
    bad_msg = json.loads(res_bad.stdout)["error"]["message"]
    assert "tianshu" in bad_msg and "grok" in bad_msg

    # plan --harness without --carrier uses fallback harness and fallback_carrier_model.
    res_plan = subprocess.run(
        [
            sys.executable, "-S", str(CLI), "plan",
            "--model", "deepseek-flash", "--harness", "grok", "--mode", "A1",
            "--dir", str(tmp_path), "--slug", "plan-fb", "--prompt-text", "hi", "--json",
        ],
        cwd=tmp_path, env=env, capture_output=True, text=True, encoding="utf-8", timeout=10,
    )
    assert res_plan.returncode == 0, res_plan.stdout + res_plan.stderr
    plan_data = json.loads(res_plan.stdout)["data"]
    assert plan_data["carrier"] == "grok"
    assert plan_data["model_id"] == "deepseek-flash"

    # plan --harness with unsupported harness exits 2.
    res_plan_bad = subprocess.run(
        [
            sys.executable, "-S", str(CLI), "plan",
            "--model", "deepseek-flash", "--harness", "step", "--mode", "A1",
            "--dir", str(tmp_path), "--slug", "plan-bad", "--prompt-text", "hi", "--json",
        ],
        cwd=tmp_path, env=env, capture_output=True, text=True, encoding="utf-8", timeout=10,
    )
    assert res_plan_bad.returncode == 2
    plan_bad_msg = json.loads(res_plan_bad.stdout)["error"]["message"]
    assert "tianshu" in plan_bad_msg and "grok" in plan_bad_msg


def test_doctor_checks_fallback_harness_binaries_and_tianshu_node(tmp_path, monkeypatch):
    cfg_path = tmp_path / "config.toml"
    cfg_path.write_text(
        '[ugw]\nbase_url = "https://ugw.example.invalid"\napi_key = "test-key"\n\n'
        '[models.glm]\nharness = "claude"\nfallback_harness = "grok"\n\n'
        '[models.alt]\nharness = "grok"\nfallback_harness = "tianshu"\n',
        encoding="utf-8",
    )
    cfg = load_config(cfg_path)
    monkeypatch.setattr(doctor_module, "load_config", lambda: cfg)
    monkeypatch.setattr(doctor_module, "resolve_models", lambda c: {"models": [], "warnings": []})
    fake_bin = tmp_path / "bin"
    fake_bin.mkdir()
    tianshu_bin = fake_bin / ("tianshu.cmd" if os.name == "nt" else "tianshu")
    tianshu_bin.write_text("", encoding="utf-8")
    monkeypatch.setattr(
        doctor_module.shutil,
        "which",
        lambda name: str(tianshu_bin) if name == "tianshu" else (f"/fake/{name}" if name in {"claude", "grok", "node"} else None),
    )
    monkeypatch.setattr(
        doctor_module.subprocess,
        "run",
        lambda cmd, **kwargs: subprocess.CompletedProcess(cmd, 0, stdout="v24.24.0\n", stderr=""),
    )
    payload, code = doctor_module.doctor()
    check_names = {item["name"] for item in payload["checks"]}
    assert code == 0 and payload["ok"] is True
    assert {"binary:claude", "binary:grok", "binary:tianshu", "runtime:tianshu-node"}.issubset(check_names)
