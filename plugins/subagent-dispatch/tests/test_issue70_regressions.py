from __future__ import annotations

import json
import os
import subprocess
import sys
from argparse import Namespace
from datetime import datetime
from pathlib import Path

import pytest

from lib import doctor, runner
from lib.baselines import load_baselines
from lib.config import Config


def _fake_carrier(tmp_path: Path, version: str = "grok 1.0.112") -> Path:
    bindir = tmp_path / "bin"
    bindir.mkdir()
    script = tmp_path / "carrier.py"
    help_text = " ".join(load_baselines()["carriers"]["grok"]["required_flags"])
    script.write_text(
        "import json, os, sys\n"
        "if '--version' in sys.argv:\n"
        f"    print({version!r}); sys.exit(0)\n"
        "if '--help' in sys.argv:\n"
        f"    print({help_text!r}); sys.exit(0)\n"
        "print(json.dumps({'type':'result','subtype':'success','result':'OK','session_id':'s','num_turns':1}), flush=True)\n",
        encoding="utf-8",
    )
    if os.name == "nt":
        (bindir / "grok.bat").write_text(f'@"{sys.executable}" -S "{script.as_posix()}" %*\n', encoding="utf-8")
    else:
        binary = bindir / "grok"
        binary.write_text(f'#!/bin/sh\nexec "{sys.executable}" -S "{script.as_posix()}" "$@"\n', encoding="utf-8")
        binary.chmod(0o755)
    return bindir


def _config(tmp_path: Path, mode: str) -> Path:
    path = tmp_path / "config.toml"
    path.write_text(
        '[ugw]\nbase_url="https://example.invalid"\napi_key="secret"\n'
        '[models.m]\nharness="grok"\ncarrier_model="model"\n'
        f'[harnesses.grok.version_policy]\nmode="{mode}"\n',
        encoding="utf-8",
    )
    return path


def _args(tmp_path: Path) -> Namespace:
    return Namespace(
        model="m", mode="A1", slug="task", dir=str(tmp_path / "out"), skill=[], no_skill=True,
        list_skills=False, dry_run=False, allow_dirty=False, allow_drift=False,
        prompt_file="", prompt_text="hello", cwd=str(tmp_path), reasoning_effort="",
        max_turns=None, resume="", json_schema="", timeout_seconds=10, env=[], quiet=True,
        soft_timeout_ratio=0.8, thinking_stall_seconds=60, thinking_stall_chunks=1000,
        log_bytes_limit=268435456,
    )


def test_run_off_policy_executes_real_drift_check_and_finishes(tmp_path, monkeypatch) -> None:
    bindir = _fake_carrier(tmp_path)
    monkeypatch.setenv("PATH", str(bindir) + os.pathsep + os.environ.get("PATH", ""))
    monkeypatch.setenv("SUBAGENT_DISPATCH_CONFIG", str(_config(tmp_path, "off")))
    monkeypatch.setenv("XDG_STATE_HOME", str(tmp_path / "state"))
    payload, code = runner.run(_args(tmp_path))
    assert code == 0
    assert payload["status"]["derived_state"] == "DONE_OK"
    assert payload["status"]["carrier_version"] is None
    assert payload["status"]["drift_status"] == "unknown"


def test_run_block_persists_real_version_and_drift_to_terminal_sidecar(tmp_path, monkeypatch) -> None:
    bindir = _fake_carrier(tmp_path, "grok 9.0.0")
    monkeypatch.setenv("PATH", str(bindir) + os.pathsep + os.environ.get("PATH", ""))
    monkeypatch.setenv("SUBAGENT_DISPATCH_CONFIG", str(_config(tmp_path, "strict")))
    monkeypatch.setenv("XDG_STATE_HOME", str(tmp_path / "state"))
    payload, code = runner.run(_args(tmp_path))
    assert code == 5
    status_path = tmp_path / "out" / "task.jsonl.status.json"
    sidecar = json.loads(status_path.read_text(encoding="utf-8"))
    for status in (payload["status"], sidecar):
        assert status["carrier_version"] == "grok 9.0.0"
        assert status["drift_status"] == "incompatible"
        assert status["derived_state"] == "ABORTED_NO_RESULT"
        assert status["exited"] is True


def test_doctor_check_drift_off_skips_probes_and_does_not_block(tmp_path, monkeypatch) -> None:
    cfg = Config(tmp_path / "cfg", {"base_url": "https://example.invalid", "timeout_sec": 1},
                 {"m": {"harness": "grok", "auth_check": []}},
                 harnesses={"grok": {"env": {}, "version_policy": {"mode": "off"}}})
    monkeypatch.setattr(doctor, "load_config", lambda: cfg)
    monkeypatch.setattr(doctor, "resolve_models", lambda cfg, offline=False: {"models": [], "warnings": []})
    monkeypatch.setattr(doctor, "resolve_binary", lambda carrier, which: str(tmp_path / "grok"))
    monkeypatch.setattr(doctor, "probe_carrier_version", lambda *a: pytest.fail("version probe must be skipped"))
    monkeypatch.setattr(doctor, "probe_carrier_help_flags", lambda *a: pytest.fail("help probe must be skipped"))
    monkeypatch.setenv("XDG_STATE_HOME", str(tmp_path / "state"))
    payload, code = doctor.doctor(check_drift=True, carrier="grok")
    assert code == 0
    check = next(item for item in payload["checks"] if item["name"] == "version:grok")
    assert check["ok"] is True and check["skipped"] is True
    assert check["carrier_version"] is None and check["drift_status"] == "unknown"
    assert payload["carriers"]["grok"]["version"] is None


def test_doctor_check_drift_is_local_and_records_timestamp(tmp_path, monkeypatch) -> None:
    cfg = Config(tmp_path / "cfg", {"base_url": "https://example.invalid", "timeout_sec": 1},
                 {"m": {"harness": "grok", "auth_check": []}}, harnesses={})
    monkeypatch.setattr(doctor, "load_config", lambda: cfg)
    calls = []

    def local_models(config, offline=False):
        calls.append(offline)
        assert offline is True, "check-drift must not request UGW"
        return {"models": [], "warnings": []}

    monkeypatch.setattr(doctor, "resolve_models", local_models)
    monkeypatch.setattr(doctor, "resolve_binary", lambda carrier, which: None)
    monkeypatch.setenv("XDG_STATE_HOME", str(tmp_path / "state"))
    payload, code = doctor.doctor(check_drift=True, carrier="grok")
    assert calls == [True]
    assert code == 5  # Missing binary remains a real dependency failure.
    assert datetime.fromisoformat(payload["checked_at"]).tzinfo is not None
    from lib.versions import read_snapshot, snapshot_path
    assert read_snapshot(snapshot_path())["checked_at"] == payload["checked_at"]


@pytest.mark.parametrize("failure", [False, True])
def test_doctor_smoke_removes_created_worktree(tmp_path, monkeypatch, failure) -> None:
    repo = tmp_path / "repo"
    repo.mkdir()
    subprocess.run(["git", "init", "-b", "main"], cwd=repo, check=True, capture_output=True)
    subprocess.run(["git", "config", "user.email", "test@example.invalid"], cwd=repo, check=True)
    subprocess.run(["git", "config", "user.name", "Test"], cwd=repo, check=True)
    (repo / "README.md").write_text("init\n", encoding="utf-8")
    subprocess.run(["git", "add", "README.md"], cwd=repo, check=True)
    subprocess.run(["git", "commit", "-m", "init"], cwd=repo, check=True, capture_output=True)
    monkeypatch.chdir(repo)
    cfg = Config(tmp_path / "cfg", {"base_url": "https://example.invalid", "timeout_sec": 1},
                 {"m": {"harness": "tianshu", "auth_check": []}}, harnesses={})
    monkeypatch.setattr(doctor, "load_config", lambda: cfg)
    monkeypatch.setattr(doctor, "resolve_models", lambda cfg, offline=False: {"models": [], "warnings": []})
    monkeypatch.setattr(doctor, "resolve_binary", lambda carrier, which: str(tmp_path / "tianshu"))
    monkeypatch.setattr(doctor, "_runtime_check", lambda *a: {"name": "runtime:tianshu-node", "ok": True})
    status_path = tmp_path / "smoke.status.json"
    worktree = repo / ".worktrees" / "verify-smoke-tianshu"

    def fake_run(args):
        subprocess.run(["git", "worktree", "add", "--detach", str(worktree), "HEAD"], cwd=repo, check=True, capture_output=True)
        status = {"status_path": str(status_path), "derived_state": "DONE_OK", "worktree_path": str(worktree)}
        runner.write_status(status_path, status, [])
        if failure:
            raise RuntimeError("smoke failed")
        return {"status": status}, 0

    monkeypatch.setattr(runner, "run", fake_run)
    if failure:
        with pytest.raises(RuntimeError, match="smoke failed"):
            doctor.doctor(smoke=True, carrier="tianshu")
    else:
        payload, code = doctor.doctor(smoke=True, carrier="tianshu")
        assert code == 0 and payload["smoke"][0]["ok"] is True
    assert not worktree.exists()
    listing = subprocess.run(["git", "worktree", "list", "--porcelain"], cwd=repo, check=True, capture_output=True, text=True)
    assert "verify-smoke-tianshu" not in listing.stdout


def test_extract_prefers_carrier_exit_code(tmp_path) -> None:
    from lib.extract import extract
    jsonl = tmp_path / "task.jsonl"
    jsonl.write_text(json.dumps({"type": "result", "subtype": "success", "result": "ok"}) + "\n", encoding="utf-8")
    status = {"carrier": "grok", "exit_code": 0, "carrier_exit_code": 1, "model": "m"}
    jsonl.with_name(jsonl.name + ".status.json").write_text(json.dumps(status), encoding="utf-8")
    assert extract(jsonl)["state"] == "DONE_ERR"


def test_stream_accumulator_bounds_delta_preview() -> None:
    from lib.drivers import DRIVERS
    from lib.state import StreamAccumulator, initial_sidecar
    from lib.drivers import ExecutionPlan
    acc = StreamAccumulator(DRIVERS["tianshu"])
    status = initial_sidecar(ExecutionPlan(carrier="tianshu", mode="B2", slug="s", out_dir=".", model="m", prompt_text="p"))
    for _ in range(10000):
        acc.apply(status, {"text_delta": "x" * 100})
    assert sum(map(len, acc.text_deltas)) <= 500
    assert status["result_preview"] == "x" * 500
