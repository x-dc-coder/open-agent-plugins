from __future__ import annotations

import subprocess
from argparse import Namespace
from pathlib import Path
from types import SimpleNamespace

import pytest

from lib import doctor, runner
from lib.config import Config


def test_explicit_skill_paths_skip_discovery(tmp_path, monkeypatch) -> None:
    from lib import skills
    skill = tmp_path / "SKILL.md"
    skill.write_text("---\nname: sample\n---\nbody\n", encoding="utf-8")
    monkeypatch.setattr(skills, "discover_skill_files", lambda *a, **k: pytest.fail("unexpected discovery"))
    assert skills.resolve_skills([str(skill)], tmp_path)[0].name == "sample"


@pytest.mark.parametrize("mode,status,blocked", [("warn", "unverified", False), ("strict", "unknown", True), ("warn", "incompatible", True)])
def test_run_drift_policy(monkeypatch, capsys, mode, status, blocked) -> None:
    monkeypatch.setattr(runner, "_drift_check", lambda ctx: ("1.0.0", status, {"mode": mode, "missing_flags": ["--model"], "reasons": ["test"]}))
    ctx = {"cfg": Config(Path("cfg"), {}, {}, harnesses={}), "plan": SimpleNamespace(carrier="grok"), "model_cfg": {"fallback_harness": "claude"}}
    args = Namespace(allow_drift=False, quiet=False)
    if blocked:
        with pytest.raises(runner.RunnerError) as error:
            runner._drift_response(ctx, args)
        assert error.value.code == 5
        assert "--harness claude" in str(error.value)
        assert "--model" in str(error.value)
    else:
        runner._drift_response(ctx, args)
        assert "unverified" in capsys.readouterr().err


def test_allow_drift_records_override(monkeypatch) -> None:
    monkeypatch.setattr(runner, "_drift_check", lambda ctx: ("2.0.0", "incompatible", {"mode": "strict", "missing_flags": [], "reasons": ["outside_tested_range"]}))
    ctx = {"cfg": Config(Path("cfg"), {}, {}, harnesses={}), "plan": SimpleNamespace(carrier="grok"), "model_cfg": {}}
    runner._drift_response(ctx, Namespace(allow_drift=True, quiet=True))
    assert ctx["drift_overridden"] is True


def test_posix_terminate_escalates_after_grace(monkeypatch) -> None:
    signals = []
    import signal
    monkeypatch.setattr(runner, "signal", signal if hasattr(signal, "SIGKILL") else SimpleNamespace(SIGTERM=15, SIGKILL=9))
    monkeypatch.setattr(runner, "os", SimpleNamespace(name="posix", killpg=lambda pid, sig: signals.append(sig)))
    process = SimpleNamespace(pid=42, poll=lambda: None)
    waits = iter([subprocess.TimeoutExpired("carrier", 5), 0])

    def wait(timeout=None):
        value = next(waits)
        if isinstance(value, Exception):
            raise value
        return value

    process.wait = wait
    runner._terminate(process)
    assert signals == [15, 9]


def test_doctor_check_drift_writes_snapshot(tmp_path, monkeypatch) -> None:
    from lib import versions
    cfg = Config(tmp_path / "cfg", {"base_url": "https://example.invalid", "timeout_sec": 1}, {"m": {"harness": "grok", "auth_check": []}}, harnesses={"grok": {"env": {}, "version_policy": {"mode": "warn"}}})
    monkeypatch.setattr(doctor, "load_config", lambda: cfg)
    monkeypatch.setattr(doctor, "resolve_models", lambda cfg, offline=False: {"models": [], "warnings": []})
    monkeypatch.setattr(doctor, "resolve_binary", lambda carrier, which: str(tmp_path / "grok"))
    binary = tmp_path / "grok"
    binary.write_bytes(b"abc")
    monkeypatch.setattr(doctor, "probe_carrier_version", lambda *a: "grok 1.0.112")
    baseline = doctor.load_baselines()["carriers"]["grok"]
    monkeypatch.setattr(doctor, "probe_carrier_help_flags", lambda *a: baseline["required_flags"])
    monkeypatch.setenv("XDG_STATE_HOME", str(tmp_path / "state"))
    payload, code = doctor.doctor(check_drift=True, carrier="grok")
    assert code == 0 and payload["carriers"]["grok"]["drift_status"] == "in_baseline"
    assert versions.read_snapshot(versions.snapshot_path())["carriers"]["grok"]["version"] == "grok 1.0.112"


def test_doctor_smoke_marks_sidecar(tmp_path, monkeypatch) -> None:
    from lib import runner
    cfg = Config(tmp_path / "cfg", {"base_url": "https://example.invalid", "timeout_sec": 1},
                 {"m": {"harness": "grok", "auth_check": []}}, harnesses={})
    monkeypatch.setattr(doctor, "load_config", lambda: cfg)
    monkeypatch.setattr(doctor, "resolve_models", lambda cfg, offline=False: {"models": [], "warnings": []})
    monkeypatch.setattr(doctor, "resolve_binary", lambda carrier, which: str(tmp_path / "grok"))
    status_path = tmp_path / "smoke.status.json"

    def fake_run(args):
        status = {"status_path": str(status_path), "derived_state": "DONE_OK"}
        runner.write_status(status_path, status, [])
        return {"status": status}, 0

    monkeypatch.setattr(runner, "run", fake_run)
    payload, code = doctor.doctor(smoke=True, carrier="grok")
    assert code == 0 and payload["smoke"][0]["ok"] is True
    import json
    assert json.loads(status_path.read_text(encoding="utf-8"))["smoke"] is True


def test_config_version_policy_validation(tmp_path) -> None:
    from lib.config import ConfigError, load_config
    path = tmp_path / "config.toml"
    template = '[ugw]\nbase_url="https://example.invalid"\n[harnesses.grok.version_policy]\nmode="{}"\n'
    path.write_text(template.format("strict"), encoding="utf-8")
    assert load_config(path).harnesses["grok"]["version_policy"]["mode"] == "strict"
    path.write_text(template.format("invalid"), encoding="utf-8")
    with pytest.raises(ConfigError):
        load_config(path)
