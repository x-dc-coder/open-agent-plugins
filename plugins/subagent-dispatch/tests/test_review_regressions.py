"""High-signal regressions for the eleven heterogeneous review findings."""

from __future__ import annotations

import io
import json
import os
import subprocess
import sys
import time
from argparse import Namespace
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest

from lib import doctor as doctor_module
from lib import extract as extract_module
from lib import runner as runner_module
from lib.config import Config, load_config
from lib.drivers import command_line, escape_cmd_argument, get_driver, resolve_executable
from lib.profiles import ProfileError, resolve_models
from lib.redact import redact_text

ROOT = Path(__file__).resolve().parents[1]
CLI = ROOT / "lib" / "cli.py"
pytestmark = pytest.mark.usefixtures("isolate_runner_drift_probe")


def write_config(tmp_path: Path, harness: str = "grok") -> Path:
    path = tmp_path / "config.toml"
    path.write_text(f'[ugw]\nbase_url="https://ugw.example.invalid"\napi_key="test_config_secret"\n[models.fake]\nharness="{harness}"\ncarrier_model="fake-model"\ntimeout_sec=5\n', encoding="utf-8")
    return path


def run_args(tmp_path: Path, **overrides) -> Namespace:
    values = dict(model="fake", mode="A1", slug="task", dir=str(tmp_path / "out"), skill=[], no_skill=True,
                  list_skills=False, dry_run=False, allow_dirty=False, prompt_file="", prompt_text="hello",
                  cwd=str(tmp_path), reasoning_effort="", max_turns=None, resume="", json_schema="",
                  timeout_seconds=None, env=[])
    values.update(overrides)
    return Namespace(**values)


@pytest.mark.parametrize("mode", ["A2", "B2"])
def test_01_step_worktree_precommand_and_rollback_use_repository_root(tmp_path, monkeypatch, mode):
    repository = tmp_path / "repository with spaces"
    repository.mkdir()
    monkeypatch.setenv("SUBAGENT_DISPATCH_CONFIG", str(write_config(tmp_path, "step")))
    monkeypatch.setattr(runner_module, "resolve_executable", lambda binary, *args: [binary, *args])
    monkeypatch.setattr(runner_module, "_history", lambda status: None)
    calls = []

    def fake_run(command, **kwargs):
        # Version/help probes are ordered between worktree setup and cleanup.
        if command[:2] != ["git", "worktree"]:
            return subprocess.CompletedProcess(command, 0)
        calls.append((command, kwargs))
        if command[:3] == ["git", "worktree", "add"]:
            assert Path(kwargs["cwd"]) == repository
            assert Path(command[4]).parent.is_dir()
            Path(command[4]).mkdir()
        return subprocess.CompletedProcess(command, 0)

    def fail_popen(*args, **kwargs):
        raise OSError("carrier failed to start")

    monkeypatch.setattr(runner_module.subprocess, "run", fake_run)
    monkeypatch.setattr(runner_module.subprocess, "Popen", fail_popen)
    payload, code = runner_module.run(run_args(tmp_path, mode=mode, cwd=str(repository)))
    assert code == 5
    assert calls[0][0][:3] == ["git", "worktree", "add"]
    assert Path(calls[0][1]["cwd"]) == repository
    assert calls[-1][0][:3] == ["git", "worktree", "remove"]
    assert Path(calls[-1][1]["cwd"]) == repository
    assert payload["status"]["worktree_path"]


def test_02_claude_prompt_never_enters_argv_and_cmd_arguments_are_quoted(tmp_path, monkeypatch):
    from lib.drivers import ExecutionPlan
    prompt = "x & | < > ^ % ! DELIBERATE_METACHARACTERS"
    for prompt_file in ("", str(tmp_path / "prompt with spaces.md")):
        plan = ExecutionPlan(carrier="claude", mode="A1", slug="s", out_dir=str(tmp_path), model="m",
                             prompt_file=prompt_file, prompt_text="" if prompt_file else prompt)
        spec = get_driver("claude").build_spec(plan)
        assert spec["stdin_mode"] == "prompt"
        assert prompt not in spec["argv"] and all("DELIBERATE" not in item for item in spec["argv"])
    assert escape_cmd_argument('a b&c|d<e>f^g%h!i"j') == '"a b&c|d<e>f^g%%h!i""j"'
    if os.name == "nt":
        binary_dir = tmp_path / "bin with spaces"
        binary_dir.mkdir()
        binary = binary_dir / "echo.cmd"
        binary.write_text("@echo %~1\n", encoding="utf-8")
        monkeypatch.setattr("lib.drivers.shutil.which", lambda name: str(binary))
        command = resolve_executable("echo", "hello world")
        assert command[2:5] == ["/v:off", "/s", "/c"]
        result = subprocess.run(command_line(command), capture_output=True, text=True, encoding="utf-8", timeout=10)
        assert result.returncode == 0 and result.stdout.strip() == "hello world"


class EarlyExitProcess:
    pid = 4242
    returncode = 0

    def __init__(self):
        self.stdin = self
        self.stdout = io.BytesIO(b'{"type":"result","subtype":"success","result":"VALID"}\n')
        self.stderr = io.BytesIO(b"")

    def write(self, data):
        raise BrokenPipeError("closed")

    def close(self):
        raise BrokenPipeError("closed")

    def poll(self):
        return 0

    def wait(self, timeout=None):
        return 0


def test_03_stdin_broken_pipe_does_not_override_valid_result(tmp_path, monkeypatch):
    monkeypatch.setenv("SUBAGENT_DISPATCH_CONFIG", str(write_config(tmp_path, "claude")))
    monkeypatch.setattr(runner_module, "resolve_executable", lambda binary, *args: [binary, *args])
    monkeypatch.setattr(runner_module.subprocess, "Popen", lambda *args, **kwargs: EarlyExitProcess())
    monkeypatch.setattr(runner_module, "_history", lambda status: None)
    payload, code = runner_module.run(run_args(tmp_path, prompt_text="x" * 100_000))
    assert code == 0 and payload["status"]["has_result"]
    assert payload["status"]["last_error"] is None


def test_04_list_skills_requires_no_dispatch_arguments_and_honors_cwd(tmp_path):
    skill = tmp_path / ".grok" / "skills" / "demo" / "SKILL.md"
    skill.parent.mkdir(parents=True)
    skill.write_text("---\nname: demo\n---\nBody\n", encoding="utf-8")
    result = subprocess.run([sys.executable, "-S", str(CLI), "run", "--list-skills", "--cwd", str(tmp_path), "--json"],
                            capture_output=True, text=True, encoding="utf-8", timeout=10)
    assert result.returncode == 0, result.stdout + result.stderr
    assert "demo" in {row["name"] for row in json.loads(result.stdout)["data"]["skills"]}
    missing = subprocess.run([sys.executable, "-S", str(CLI), "run", "--no-skill", "--json"],
                             capture_output=True, text=True, encoding="utf-8", timeout=10)
    assert missing.returncode == 2 and json.loads(missing.stdout)["status"] == "error"


def test_05_redaction_and_extract_use_config_secrets(tmp_path, monkeypatch):
    text = " ".join([
        f'{"api_key"}="one"',
        f'{"api_key"} = "two"',
        f'"{"api_key"}": "three"',
        f'"{"token"}": "four"',
        f'{"secret"}: five',
    ])
    masked = redact_text(text)
    assert all(secret not in masked for secret in ("one", "two", "three", "four", "five"))
    jsonl = tmp_path / "secret.jsonl"
    jsonl.write_text(json.dumps({"type": "result", "subtype": "success", "result": "test_config_secret"}) + "\n", encoding="utf-8")
    monkeypatch.setattr(extract_module, "load_config", lambda: Config(tmp_path / "cfg", {}, {}, ["test_config_secret"]))
    result = extract_module.extract(jsonl)
    assert "test_config_secret" not in Path(result["result_path"]).read_text(encoding="utf-8")
    monkeypatch.setattr(extract_module, "load_config", lambda: (_ for _ in ()).throw(extract_module.ConfigError("missing")))
    assert extract_module.extract(jsonl)["state"] == "DONE_OK"


def test_06_extract_uses_last_assistant_and_generic_result_inference(tmp_path):
    jsonl = tmp_path / "partial.jsonl"
    events = [{"type": "assistant", "message": {"role": "assistant", "content": [{"type": "text", "text": text}]}} for text in ("FIRST", "LAST")]
    jsonl.write_text("\n".join(json.dumps(event) for event in events), encoding="utf-8")
    result = extract_module.extract(jsonl)
    report = Path(result["result_path"]).read_text(encoding="utf-8")
    assert "LAST" in report and "FIRST" not in report
    assert result["carrier_inference_basis"] == "generic-result"
    jsonl.write_text(json.dumps({"type": "result", "subtype": "success", "result": "RESULT"}) + "\n", encoding="utf-8")
    assert extract_module.extract(jsonl)["carrier_inference_basis"] == "generic-result"


@pytest.mark.parametrize("remote", [
    {"id": "m", "available": "false"},
    {"id": "m", "available": True, "efforts": []},
    {"id": "m", "available": True, "tags": "coding"},
    {"id": "m", "available": True, "timeout_sec": True},
])
def test_07_profiles_reject_invalid_remote_types(remote):
    cfg = Config(Path("unused"), {"base_url": "https://ugw.example.invalid", "api_key": "", "timeout_sec": 1},
                 {"m": {"harness": "grok", "carrier_model": "m", "source": "ugw", "tags": [], "timeout_sec": 1, "efforts": {}, "auth_check": []}})
    with pytest.raises(ProfileError):
        resolve_models(cfg, fetcher=lambda cfg: {"schema_version": "1", "models": [remote]})


def test_08_reused_slug_truncates_old_logs(tmp_path, monkeypatch):
    bindir = tmp_path / "bin"
    bindir.mkdir()
    script = tmp_path / "fake.py"
    script.write_text("import json\nprint(json.dumps({'type':'result','subtype':'success','result':'NEW'}), flush=True)\n", encoding="utf-8")
    if os.name == "nt":
        (bindir / "grok.bat").write_text(f'@"{sys.executable}" -S "{script.as_posix()}" %*\n', encoding="utf-8")
    else:
        binary = bindir / "grok"
        binary.write_text(f'#!/bin/sh\nexec "{sys.executable}" -S "{script.as_posix()}" "$@"\n', encoding="utf-8")
        binary.chmod(0o755)
    out = tmp_path / "out"
    out.mkdir()
    for suffix in ("jsonl", "jsonl.stderr.log", "debug.log"):
        (out / f"task.{suffix}").write_text("OLD_RESIDUE\n", encoding="utf-8")
    home_dir = tmp_path / "home"
    home_dir.mkdir()
    keep_keys = ("SYSTEMROOT", "WINDIR", "COMSPEC", "PATHEXT", "TEMP", "TMP") if os.name == "nt" else ("TMPDIR", "LANG", "LC_ALL")
    env = {k: v for k in keep_keys if (v := os.environ.get(k))}
    env.update({
        "HOME": str(home_dir),
        "PATH": os.pathsep.join([str(bindir), str(Path(sys.executable).parent)]),
        "SUBAGENT_DISPATCH_CONFIG": str(write_config(tmp_path)),
        "XDG_STATE_HOME": str(tmp_path / "state"),
        "PYTHONUTF8": "1",
    })
    if os.name == "nt":
        env["USERPROFILE"] = str(home_dir)
    result = subprocess.run([sys.executable, "-S", str(CLI), "run", "--model", "fake", "--mode", "A1", "--slug", "task",
                             "--dir", str(out), "--no-skill", "--prompt-text", "hello", "--json"],
                            env=env, capture_output=True, text=True, encoding="utf-8", timeout=15)
    assert result.returncode == 0, result.stdout + result.stderr
    assert "OLD_RESIDUE" not in (out / "task.jsonl").read_text(encoding="utf-8")
    assert (out / "task.jsonl.stderr.log").read_text(encoding="utf-8") == ""
    assert not (out / "task.debug.log").exists() or (out / "task.debug.log").read_text(encoding="utf-8") == ""


@pytest.mark.parametrize("overrides", [{"no_skill": False}, {"mode": "B1"}])
def test_09_dry_run_preflight_failures_never_write(tmp_path, monkeypatch, overrides):
    monkeypatch.setenv("SUBAGENT_DISPATCH_CONFIG", str(write_config(tmp_path)))
    monkeypatch.setattr(runner_module, "_dirty", lambda cwd: True)
    out = tmp_path / "dry"
    with pytest.raises(runner_module.RunnerError):
        runner_module.run(run_args(tmp_path, dir=str(out), dry_run=True, **overrides))
    assert not out.exists()


def test_10_history_removes_stale_lock_with_dead_pid(tmp_path, monkeypatch):
    monkeypatch.setenv("XDG_STATE_HOME", str(tmp_path / "state"))
    directory = tmp_path / "state" / "agent-plugins" / "subagent-dispatch"
    directory.mkdir(parents=True)
    lock = directory / "history.lock"
    lock.write_text(json.dumps({"pid": 424242, "created_at": (datetime.now(timezone.utc) - timedelta(seconds=31)).isoformat()}), encoding="utf-8")
    monkeypatch.setattr(runner_module, "process_alive", lambda pid: False)
    runner_module._history({"state": "DONE_OK"})
    assert not lock.exists()
    assert len((directory / "history.jsonl").read_text(encoding="utf-8").splitlines()) == 1


def test_10b_history_immediately_reclaims_fresh_lock_from_dead_pid(tmp_path, monkeypatch):
    monkeypatch.setenv("XDG_STATE_HOME", str(tmp_path / "state"))
    directory = tmp_path / "state" / "agent-plugins" / "subagent-dispatch"
    directory.mkdir(parents=True)
    lock = directory / "history.lock"
    lock.write_text(json.dumps({"pid": 424242, "created_at": datetime.now(timezone.utc).isoformat()}), encoding="utf-8")
    monkeypatch.setattr(runner_module, "process_alive", lambda pid: False)
    started = time.monotonic()
    runner_module._history({"state": "DONE_OK"})
    elapsed = time.monotonic() - started
    assert elapsed < 1.0
    assert not lock.exists()
    assert len((directory / "history.jsonl").read_text(encoding="utf-8").splitlines()) == 1


def test_10c_history_lock_timeout_warns_redacted_to_stderr(tmp_path, monkeypatch, capsys):
    state_root = tmp_path / ("state-" + "tok" + "en=dummy-history-val")
    monkeypatch.setenv("XDG_STATE_HOME", str(state_root))
    directory = state_root / "agent-plugins" / "subagent-dispatch"
    directory.mkdir(parents=True)
    lock = directory / "history.lock"
    lock.write_text(json.dumps({"pid": os.getpid(), "created_at": datetime.now(timezone.utc).isoformat()}), encoding="utf-8")
    monkeypatch.setattr(runner_module, "process_alive", lambda pid: True)
    ticks = iter([100.0, 106.0])
    monkeypatch.setattr(runner_module.time, "monotonic", lambda: next(ticks, 106.0))
    monkeypatch.setattr(runner_module.time, "sleep", lambda _: None)
    runner_module._history({"state": "DONE_OK"})
    captured = capsys.readouterr()
    assert "history lock timeout" in captured.err
    assert "dummy-history-val" not in captured.err
    assert lock.exists()


def test_10d_history_reclaims_corrupt_lock_after_30s(tmp_path, monkeypatch):
    monkeypatch.setenv("XDG_STATE_HOME", str(tmp_path / "state"))
    directory = tmp_path / "state" / "agent-plugins" / "subagent-dispatch"
    directory.mkdir(parents=True)
    lock = directory / "history.lock"
    lock.write_text("{corrupt", encoding="utf-8")
    old_mtime = time.time() - 35
    os.utime(lock, (old_mtime, old_mtime))
    runner_module._history({"state": "DONE_OK"})
    assert not lock.exists()
    assert len((directory / "history.jsonl").read_text(encoding="utf-8").splitlines()) == 1


def test_10e_history_reclaims_aged_lock_even_when_pid_reused(tmp_path, monkeypatch):
    monkeypatch.setenv("XDG_STATE_HOME", str(tmp_path / "state"))
    directory = tmp_path / "state" / "agent-plugins" / "subagent-dispatch"
    directory.mkdir(parents=True)
    lock = directory / "history.lock"
    lock.write_text(
        json.dumps({"pid": os.getpid(), "created_at": (datetime.now(timezone.utc) - timedelta(seconds=35)).isoformat()}),
        encoding="utf-8",
    )
    monkeypatch.setattr(runner_module, "process_alive", lambda pid: True)
    runner_module._history({"state": "DONE_OK"})
    assert not lock.exists()
    assert len((directory / "history.jsonl").read_text(encoding="utf-8").splitlines()) == 1


def test_11_nonempty_api_key_skips_missing_key_file_and_doctor_warns(tmp_path, monkeypatch):
    path = tmp_path / "config.toml"
    path.write_text('[ugw]\nbase_url="https://ugw.example.invalid"\napi_key="test_direct_secret"\napi_key_file="missing-key-file"\n[models.fake]\nharness="grok"\n', encoding="utf-8")
    cfg = load_config(path)
    assert cfg.ugw["api_key"] == "test_direct_secret" and cfg.warnings
    monkeypatch.setattr(doctor_module, "load_config", lambda: cfg)
    monkeypatch.setattr(doctor_module, "resolve_models", lambda cfg, offline=False: {"models": [], "warnings": []})
    monkeypatch.setattr(doctor_module.shutil, "which", lambda name: "resolved")
    payload, code = doctor_module.doctor()
    assert code == 0 and any("api_key_file" in warning for warning in payload["warnings"])


def test_12_harness_env_merges_non_secret_proxy_and_blocks_secrets(tmp_path, monkeypatch):
    cfg_path = tmp_path / "config.toml"
    cfg_path.write_text(
        '[ugw]\nbase_url="https://ugw.example.invalid"\napi_key="test_k"\n'
        '[models.fake]\nharness="grok"\n'
        '[harnesses.grok.env]\nHTTPS_PROXY="http://proxy.example.invalid:7890"\nNO_PROXY="localhost,.example.invalid"\n',
        encoding="utf-8",
    )
    monkeypatch.setenv("SUBAGENT_DISPATCH_CONFIG", str(cfg_path))
    payload, code = runner_module.run(run_args(tmp_path, dry_run=True))
    assert code == 0
    assert payload["spec"]["env"]["HTTPS_PROXY"] == "http://proxy.example.invalid:7890"
    assert payload["spec"]["env"]["NO_PROXY"] == "localhost,.example.invalid"
    cfg_path.write_text(
        '[ugw]\nbase_url="https://ugw.example.invalid"\napi_key="test_k"\n'
        '[models.fake]\nharness="grok"\n[harnesses.grok.env]\nAPI_KEY="test_invalid_key"\n',
        encoding="utf-8",
    )
    with pytest.raises(runner_module.RunnerError):
        runner_module.run(run_args(tmp_path, dry_run=True))


def test_13_step_agent_end_extracts_as_done_ok(tmp_path):
    jsonl = tmp_path / "step-ok.jsonl"
    jsonl.write_text(
        json.dumps({"type": "session", "id": "sid-step"}) + "\n"
        + json.dumps({"type": "message_end", "message": {"role": "assistant", "model": "step-5", "content": [{"type": "text", "text": "FINAL STEP BODY"}]}}) + "\n"
        + json.dumps({"type": "agent_end", "status": "completed"}) + "\n",
        encoding="utf-8",
    )
    jsonl.with_name(jsonl.name + ".status.json").write_text(json.dumps({"carrier": "step", "model_id": "step-5", "exit_code": 0}), encoding="utf-8")
    from lib.extract import extract as run_extract
    result = run_extract(jsonl)
    assert result["state"] == "DONE_OK"
    assert "FINAL STEP BODY" in Path(result["result_path"]).read_text(encoding="utf-8")
