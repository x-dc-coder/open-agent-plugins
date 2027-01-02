from __future__ import annotations

import json

import pytest

from lib.state import StreamAccumulator, derive_terminal_state, initial_sidecar


@pytest.mark.parametrize("values,expected,flags", [
    ({"timed_out": True, "has_result": True, "process_exited": True}, "ABORTED_NO_RESULT", {"aborted_without_result": True}),
    ({"execution_failed": True}, "ABORTED_NO_RESULT", {"aborted_without_result": True}),
    ({"max_turns_reached": True}, "MAX_TURNS_REACHED", set()),
    ({"prompt_ack_timeout": True}, "PROMPT_ACK_TIMEOUT", set()),
    ({"recorded_state": "DONE_ERR", "process_exited": True}, "DONE_ERR", set()),
    ({"has_result": True, "process_exited": True, "raw_exit_code": 1}, "DONE_ERR", set()),
    ({"has_result": True, "process_exited": False}, None, set()),
    ({"has_result": True, "process_exited": True}, "DONE_OK", set()),
    ({"process_exited": False}, None, set()),
    ({"process_exited": True, "raw_exit_code": 0, "event_count": 1}, "DONE_UNVERIFIED", {"needs_verifier": True}),
    ({"process_exited": True}, "ABORTED_NO_RESULT", {"aborted_without_result": True}),
])
def test_terminal_priority(values, expected, flags) -> None:
    state, updates = derive_terminal_state(values)
    assert state == expected
    assert updates == dict(flags)


def test_stream_accumulator_matches_driver_derivation() -> None:
    from lib.drivers import DRIVERS, ExecutionPlan
    lines = ['{"type":"system","subtype":"init","session_id":"s"}', '{"type":"result","subtype":"success","result":"ok","num_turns":2}']
    plan = ExecutionPlan(carrier="grok", mode="A1", slug="x", out_dir=".", model="m", prompt_text="p")
    acc = StreamAccumulator(DRIVERS["grok"])
    sidecar = initial_sidecar(plan)
    for line in lines:
        acc.apply(sidecar, acc.consume(line))
    state, updates = derive_terminal_state({**sidecar, "process_exited": True, "raw_exit_code": 0})
    derived = DRIVERS["grok"].derive_status(plan, lines, exit_code=0)
    assert sidecar.get("result_preview") == derived.get("result_preview") == "ok"
    assert state == derived["derived_state"] == "DONE_OK"
    assert sidecar["session_id"] == derived["session_id"] == "s"
    assert sidecar["schema_version"] == 2
    assert updates == {}


@pytest.mark.parametrize("carrier,line", [
    ("grok", '{"type":"result","subtype":"success","result":"ok","session_id":"s","num_turns":1}'),
    ("claude", '{"type":"result","subtype":"success","result":"ok","session_id":"s","num_turns":1}'),
    ("step", '{"type":"agent_end","status":"completed","output":"ok","sessionId":"s","num_turns":1}'),
    ("tianshu", '{"type":"result","subtype":"success","result":"ok","session_id":"s","num_turns":1,"outcome":{"status":"completed"}}'),
])
def test_stream_driver_and_monitor_agree_for_each_carrier(tmp_path, carrier, line) -> None:
    from lib.drivers import DRIVERS, ExecutionPlan
    from lib.monitor import status_one
    plan = ExecutionPlan(carrier=carrier, mode="B2", slug="task", out_dir=str(tmp_path), model="m", prompt_text="p")
    acc = StreamAccumulator(DRIVERS[carrier])
    sidecar = initial_sidecar(plan)
    acc.apply(sidecar, acc.consume(line))
    state, updates = derive_terminal_state({**sidecar, "process_exited": True, "raw_exit_code": 0})
    sidecar.update(updates)
    sidecar.update({"derived_state": state, "exited": True, "carrier_exit_code": 0, "last_progress_at": "2000-01-01T00:00:00Z"})
    derived = DRIVERS[carrier].derive_status(plan, [line], exit_code=0)
    assert state == derived["derived_state"] == "DONE_OK"
    assert sidecar["session_id"] == derived["session_id"] == "s"
    assert sidecar["result_preview"] == derived["result_preview"] == "ok"
    (tmp_path / "task.jsonl.status.json").write_text(json.dumps(sidecar), encoding="utf-8")
    assert status_one(tmp_path, "task")["state"] == state


@pytest.mark.parametrize("carrier,line,exit_code,overrides,expected", [
    ("grok", '{"type":"result","subtype":"success","result":"ok"}', 0, {}, "DONE_OK"),
    ("grok", '{"type":"result","subtype":"error","is_error":true,"result":"bad"}', 1, {}, "DONE_ERR"),
    ("grok", '{"type":"system","subtype":"init"}', 0, {}, "DONE_UNVERIFIED"),
    ("grok", '{"type":"result","subtype":"max_turns","is_error":true,"result":"limit"}', 1, {}, "MAX_TURNS_REACHED"),
    ("grok", '{"type":"system","subtype":"init"}', 1, {"prompt_ack_timeout": True}, "PROMPT_ACK_TIMEOUT"),
    ("tianshu", '{"type":"result","subtype":"success","result":"blocked","outcome":{"status":"blocked"}}', 1, {}, "DONE_ERR"),
])
def test_cross_state_contract_covers_all_terminal_families(tmp_path, carrier, line, exit_code, overrides, expected) -> None:
    from lib.drivers import DRIVERS, ExecutionPlan
    from lib.monitor import status_one
    plan = ExecutionPlan(carrier=carrier, mode="B2", slug="task", out_dir=str(tmp_path), model="m", prompt_text="p")
    acc = StreamAccumulator(DRIVERS[carrier])
    sidecar = initial_sidecar(plan)
    acc.apply(sidecar, acc.consume(line))
    sidecar.update(overrides)
    state, updates = derive_terminal_state({**sidecar, "process_exited": True, "raw_exit_code": exit_code})
    assert state == expected
    if "prompt_ack_timeout" not in overrides:
        assert DRIVERS[carrier].derive_status(plan, [line], exit_code=exit_code)["derived_state"] == expected
    sidecar.update(updates)
    sidecar.update({"derived_state": state, "exited": True, "carrier_exit_code": exit_code})
    (tmp_path / "task.jsonl.status.json").write_text(json.dumps(sidecar), encoding="utf-8")
    assert status_one(tmp_path, "task")["state"] == expected


def test_stream_accumulator_counts_malformed_lines_without_inflating_events() -> None:
    from lib.drivers import DRIVERS, ExecutionPlan

    plan = ExecutionPlan(carrier="grok", mode="A1", slug="bad", out_dir=".", model="m", prompt_text="p")
    acc = StreamAccumulator(DRIVERS["grok"])
    sidecar = initial_sidecar(plan)
    assert sidecar["malformed_lines"] == 0
    acc.apply(sidecar, acc.consume("{not-valid-json"))
    acc.apply(sidecar, acc.consume("another bad line"))
    assert sidecar["malformed_lines"] == 2
    assert sidecar["event_count"] == 0
    acc.apply(sidecar, acc.consume('{"type":"system","subtype":"init","session_id":"s1"}'))
    assert sidecar["event_count"] == 1
    assert sidecar["malformed_lines"] == 2

