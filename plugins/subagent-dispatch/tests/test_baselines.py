from __future__ import annotations

import json
from pathlib import Path

import pytest

from lib.baselines import BaselineError, carrier_ids, load_baselines, validate_baselines
from lib.drivers import DRIVERS, ExecutionPlan, UnsafeModeError

ROOT = Path(__file__).resolve().parents[1]


def test_baselines_cover_registered_drivers_and_all_generated_flags() -> None:
    data = load_baselines()
    validate_baselines(data)
    assert set(data["carriers"]) == set(DRIVERS)
    for carrier, baseline in data["carriers"].items():
        for mode in ("A1", "A2", "B1", "B2", "ResumeA1", "ResumeB"):
            plan = ExecutionPlan(carrier=carrier, mode=mode, slug="flags", out_dir="out", model="provider:model",
                                 prompt_text="hello", max_turns=2, resume_session_id="session" if mode.startswith("Resume") else "",
                                 reasoning_effort="high", json_schema="{}", cwd=".")
            try:
                argv = DRIVERS[carrier].build_spec(plan)["argv"]
            except UnsafeModeError as exc:
                if carrier == "tianshu" and mode in {"A1", "ResumeA1"}:
                    continue
                raise exc
            flags = {item for item in argv if item.startswith("-")}
            assert flags <= set(baseline["required_flags"]), (carrier, mode, flags - set(baseline["required_flags"]))


def test_baselines_load_rejects_oversize_and_bad_schema(tmp_path: Path) -> None:
    path = tmp_path / "bad.json"
    path.write_text("{}", encoding="utf-8")
    with pytest.raises(BaselineError):
        load_baselines(path)
    path.write_bytes(b" " * (256 * 1024 + 1))
    with pytest.raises(BaselineError):
        load_baselines(path)


def test_carrier_ids_are_dynamic() -> None:
    assert carrier_ids() == ["claude", "grok", "step", "tianshu"]


def test_lib_has_no_hardcoded_carrier_version_literals() -> None:
    literals = ("1.0.112", "2.1.351", "0.2.1", "3.37.10", "24.22.1", "26.12.1")
    for path in (ROOT / "lib").glob("*.py"):
        source = path.read_text(encoding="utf-8")
        assert not any(literal in source for literal in literals), path


def test_driver_declarations_consume_baseline_contracts() -> None:
    data = load_baselines()["carriers"]
    assert DRIVERS["tianshu"].binary_aliases == tuple(data["tianshu"]["aliases"])
    for carrier, driver in DRIVERS.items():
        assert driver.result_event_types == tuple(data[carrier]["result_event_types"])
        assert driver.stderr_patterns() == tuple(data[carrier]["stderr_patterns"])
        suppression = data[carrier]["update_suppression"]
        expected_env = suppression.get("env", {}) if suppression else {}
        assert driver.update_suppression_env() == expected_env


def test_update_suppression_env_reaches_specs() -> None:
    plan = ExecutionPlan(carrier="step", mode="A1", slug="s", out_dir="o", model="m", prompt_text="p")
    assert DRIVERS["step"].build_spec(plan)["env"]["STEPCODE_DISABLE_PI_SERVICES"] == "1"
    assert "--no-update-check" in DRIVERS["step"].build_spec(plan)["argv"]
    plan = ExecutionPlan(carrier="tianshu", mode="B2", slug="s", out_dir="o", model="m", prompt_text="p")
    assert DRIVERS["tianshu"].build_spec(plan)["env"]["RIVET_NO_UPDATE_CHECK"] == "1"

