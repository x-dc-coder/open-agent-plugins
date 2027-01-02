from __future__ import annotations

import json
import os
import subprocess
import sys
from pathlib import Path

import pytest

from lib.drivers import (
    DriverError,
    ExecutionPlan,
    UnsafeModeError,
    get_driver,
    is_thinking_event,
    normalize_jsonl_file,
)
from lib.monitor import status_one

PLUGIN_ROOT = Path(__file__).resolve().parents[1]
CLI = PLUGIN_ROOT / "lib" / "cli.py"


def _minimal_env() -> dict[str, str]:
    env = {"PYTHONUTF8": "1", "PYTHONPATH": str(PLUGIN_ROOT)}
    for name in ("SYSTEMROOT", "WINDIR", "COMSPEC"):
        value = os.environ.get(name)
        if value is not None:
            env[name] = value
    return env


def _make_plan(
    tmp_path: Path,
    *,
    carrier: str,
    mode: str,
    slug: str,
    model: str,
    **overrides,
) -> ExecutionPlan:
    values = {
        "carrier": carrier,
        "mode": mode,
        "slug": slug,
        "out_dir": str(tmp_path),
        "model": model,
        "prompt_text": "hi",
        **overrides,
    }
    return ExecutionPlan(**values)


def test_grok_driver_a1_and_b2_contract(tmp_path: Path) -> None:
    plan_a1 = _make_plan(
        tmp_path, carrier="grok", mode="A1", slug="rev", model="m-test",
        prompt_file=str(tmp_path / "p.md"), prompt_text="", reasoning_effort="high",
    )
    spec = get_driver("grok").build_spec(plan_a1)
    assert "run_terminal_cmd" not in spec["argv"][spec["argv"].index("--tools") + 1]
    assert "run_terminal_cmd" in spec["argv"][spec["argv"].index("--disallowed-tools") + 1]
    assert "--permission-mode" in spec["argv"]
    assert "bypassPermissions" in spec["argv"]

    plan_b2 = _make_plan(
        tmp_path, carrier="grok", mode="B2", slug="impl", model="m-test",
        prompt_file=str(tmp_path / "p.md"), prompt_text="",
    )
    spec_b2 = get_driver("grok").build_spec(plan_b2)
    assert "run_terminal_cmd" in spec_b2["argv"][spec_b2["argv"].index("--tools") + 1]
    assert "-w" in spec_b2["argv"] and "impl" in spec_b2["argv"]

    with pytest.raises(UnsafeModeError):
        get_driver("grok").build_spec(
            _make_plan(tmp_path, carrier="grok", mode="A1", slug="bad", model="m-test", permission_mode="plan")
        )
    with pytest.raises(DriverError, match="add-dir"):
        get_driver("grok").build_spec(
            _make_plan(tmp_path, carrier="grok", mode="A1", slug="bad", model="m-test", add_dir=str(tmp_path))
        )


@pytest.mark.parametrize(
    "mode,expected_turns",
    [
        ("A1", "80"),
        ("A2", "100"),
        ("B1", "120"),
        ("B2", "160"),
        ("ResumeA1", "50"),
        ("ResumeB", "60"),
    ],
)
def test_grok_driver_default_max_turns_and_explicit_override(
    tmp_path: Path, mode: str, expected_turns: str
) -> None:
    resume_id = "sess-1" if mode.startswith("Resume") else ""
    spec_default = get_driver("grok").build_spec(
        _make_plan(
            tmp_path,
            carrier="grok",
            mode=mode,
            slug=f"grok-{mode.lower()}",
            model="m-test",
            resume_session_id=resume_id,
        )
    )
    assert spec_default["argv"][spec_default["argv"].index("--max-turns") + 1] == expected_turns

    spec_override = get_driver("grok").build_spec(
        _make_plan(
            tmp_path,
            carrier="grok",
            mode=mode,
            slug=f"grok-{mode.lower()}-ov",
            model="m-test",
            resume_session_id=resume_id,
            max_turns=15,
        )
    )
    assert spec_override["argv"][spec_override["argv"].index("--max-turns") + 1] == "15"


def test_claude_driver_a1_readonly_no_max_turns_and_no_secrets(tmp_path: Path) -> None:
    plan = _make_plan(
        tmp_path, carrier="claude", mode="A1", slug="glm-rev", model="glm-test",
        prompt_file=str(tmp_path / "p.md"), prompt_text="", reasoning_effort="high",
        max_turns=25, extra_env={"ANTHROPIC_BASE_URL": "https://example.invalid/anthropic"},
    )
    spec = get_driver("claude").build_spec(plan)
    assert spec["argv"][:2] == ["claude", "-p"]
    assert "--verbose" in spec["argv"]
    assert "--max-turns" not in spec["argv"]
    assert any("max-turns" in w for w in spec["warnings"])
    denied = spec["argv"][spec["argv"].index("--disallowedTools") + 1]
    for tool in ("Write", "Edit", "Bash", "Task", "Agent"):
        assert tool in denied
    assert spec["env"]["ANTHROPIC_BASE_URL"] == "https://example.invalid/anthropic"

    with pytest.raises(UnsafeModeError, match="凭据"):
        get_driver("claude").build_spec(
            _make_plan(
                tmp_path, carrier="claude", mode="A1", slug="bad", model="glm-test",
                extra_env={"ANTHROPIC_API_KEY": "sk-test"},
            )
        )


def test_done_unverified_when_exit_zero_without_result(tmp_path: Path) -> None:
    jsonl = tmp_path / "partial.jsonl"
    jsonl.write_text('{"type":"system","subtype":"init","session_id":"s-1","model":"m-1"}\n', encoding="utf-8")
    status_path = tmp_path / "partial.jsonl.status.json"
    st = normalize_jsonl_file("claude", jsonl, exit_code=0, out_status_path=status_path)
    assert st["derived_state"] == "DONE_UNVERIFIED"
    assert st["needs_verifier"] is True
    row = status_one(tmp_path, "partial")
    assert row["state"] == "DONE_UNVERIFIED"
    assert row["terminal"] is True
    assert row["anomaly"] is True


def test_normalize_stream_and_cli_plan_with_python_S(tmp_path: Path) -> None:
    jsonl = tmp_path / "ok.jsonl"
    jsonl.write_text(
        '\n'.join([
            json.dumps({"type": "system", "subtype": "init", "session_id": "cs-1", "model": "glm-test"}),
            json.dumps({"type": "result", "subtype": "success", "is_error": False, "result": "OK", "num_turns": 1, "duration_ms": 1200}),
        ]) + '\n',
        encoding="utf-8",
    )
    res_norm = subprocess.run(
        [sys.executable, "-S", str(CLI), "normalize-stream", "--carrier", "claude", "--jsonl", str(jsonl), "--exit-code", "0", "--json"],
        capture_output=True, text=True, encoding="utf-8", env=_minimal_env(), cwd=PLUGIN_ROOT, timeout=10,
    )
    assert res_norm.returncode == 0, res_norm.stderr
    assert json.loads(res_norm.stdout)["data"]["derived_state"] == "DONE_OK"

    res_plan = subprocess.run(
        [
            sys.executable, "-S", str(CLI), "plan",
            "--carrier", "claude", "--mode", "A1", "--dir", str(tmp_path),
            "--slug", "smoke", "--model", "glm-test", "--prompt-text", "hi",
            "--env", "ANTHROPIC_BASE_URL=https://example.invalid", "--json",
        ],
        capture_output=True, text=True, encoding="utf-8", env=_minimal_env(), cwd=PLUGIN_ROOT, timeout=10,
    )
    assert res_plan.returncode == 0, res_plan.stderr
    payload = json.loads(res_plan.stdout)
    assert payload["data"]["carrier"] == "claude"
    assert payload["data"]["mode"] == "A1"


def test_claude_prompt_file_uses_stdin_without_long_argv(tmp_path):
    plan = _make_plan(tmp_path, carrier="claude", mode="A1", slug="stdin", model="m", prompt_file=str(tmp_path / "p.md"), prompt_text="")
    spec = get_driver("claude").build_spec(plan)
    assert spec["stdin_mode"] == "prompt"
    assert "Read and follow" not in " ".join(spec["argv"])
    assert get_driver("step").build_spec(_make_plan(tmp_path, carrier="step", mode="A1", slug="s", model="m"))["stdin_mode"] == "devnull"


@pytest.mark.parametrize("carrier,events", [
    ("grok", [{"type": "assistant", "message": {"role": "assistant", "content": [{"type": "text", "text": "a"}]}}, {"type": "result", "subtype": "success", "result": "ok"}]),
    ("claude", [{"type": "assistant", "message": {"role": "assistant", "content": [{"type": "text", "text": "a"}]}}, {"type": "result", "subtype": "success", "result": "ok"}]),
    ("step", [{"type": "message_end", "message": {"role": "assistant", "content": [{"type": "text", "text": "a"}]}}, {"type": "agent_end", "status": "completed"}]),
])
def test_result_num_turns_falls_back_to_assistant_count(tmp_path, carrier, events):
    jsonl = tmp_path / "turns.jsonl"
    jsonl.write_text("\n".join(json.dumps(event) for event in events), encoding="utf-8")
    status = normalize_jsonl_file(carrier, jsonl, exit_code=0)
    assert status["num_turns"] == 1 and status["derived_state"] == "DONE_OK"


def test_resolve_executable_missing_has_install_hint(monkeypatch):
    from lib.drivers import DependencyError, resolve_executable
    monkeypatch.setattr("lib.drivers.shutil.which", lambda name: None)
    with pytest.raises(DependencyError, match="安装"):
        resolve_executable("missing-carrier")


def test_step_a1_exposes_readonly_noninteractive_spec(tmp_path: Path) -> None:
    plan = _make_plan(
        tmp_path, carrier="step", mode="A1", slug="s-rev", model="step/step-5",
        prompt_file=str(tmp_path / "p.md"), prompt_text="",
        reasoning_effort="low", max_turns=20, extra_env={"STEP_BASE_URL": "https://example.invalid"},
    )
    spec = get_driver("step").build_spec(plan)
    assert spec["argv"][:4] == ["step", "-p", "--mode", "json"]
    assert spec["argv"][spec["argv"].index("--tools") + 1] == "read,grep,find,ls"
    assert "--non-interactive-approval" in spec["argv"] and "deny" in spec["argv"]
    assert "--non-interactive-denial" in spec["argv"] and "terminate" in spec["argv"]


def test_step_a1_drops_max_turns_and_warns(tmp_path: Path) -> None:
    plan = _make_plan(
        tmp_path, carrier="step", mode="A1", slug="s-rev", model="step/step-5",
        prompt_file=str(tmp_path / "p.md"), prompt_text="",
        reasoning_effort="low", max_turns=20, extra_env={"STEP_BASE_URL": "https://example.invalid"},
    )
    spec = get_driver("step").build_spec(plan)
    assert "--max-turns" not in spec["argv"]
    assert any("max-turns" in w for w in spec["warnings"])


def test_step_warns_to_probe_auth_before_run(tmp_path: Path) -> None:
    plan = _make_plan(
        tmp_path, carrier="step", mode="A1", slug="s-rev", model="step/step-5",
        prompt_file=str(tmp_path / "p.md"), prompt_text="",
        reasoning_effort="low", max_turns=20, extra_env={"STEP_BASE_URL": "https://example.invalid"},
    )
    spec = get_driver("step").build_spec(plan)
    assert any("step auth check" in w for w in spec["warnings"])


def test_step_b2_schedules_git_worktree(tmp_path: Path) -> None:
    plan = _make_plan(
        tmp_path, carrier="step", mode="B2", slug="s-impl", model="step/step-5",
        prompt_text="implement", cwd=str(tmp_path),
    )
    spec = get_driver("step").build_spec(plan)
    assert spec["pre_commands"] and spec["pre_commands"][0][:3] == ["git", "worktree", "add"]
    assert "s-impl" in spec["cwd"]
    assert "--approval-mode" not in spec["argv"]
    assert spec["env"]["STEP_PERMISSION_PRESET"] == "full-access"
    assert spec["argv"][spec["argv"].index("--non-interactive-approval") + 1] == "allow"
    assert spec["argv"][spec["argv"].index("--non-interactive-denial") + 1] == "continue"

    spec_a2 = get_driver("step").build_spec(
        _make_plan(
            tmp_path, carrier="step", mode="A2", slug="s-rev", model="step/step-5",
            prompt_text="review", cwd=str(tmp_path), extra_env={"STEP_PERMISSION_PRESET": "approve-for-me"},
        )
    )
    assert "--approval-mode" not in spec_a2["argv"]
    assert spec_a2["env"]["STEP_PERMISSION_PRESET"] == "approve-for-me"

    for inplace_mode in ("B1", "ResumeB"):
        spec_inplace = get_driver("step").build_spec(
            _make_plan(
                tmp_path, carrier="step", mode=inplace_mode, slug="s-inplace", model="step/step-5",
                prompt_text="edit", cwd=str(tmp_path),
                resume_session_id="sess-1" if inplace_mode == "ResumeB" else "",
            )
        )
        assert "--approval-mode" in spec_inplace["argv"]
        assert spec_inplace["argv"][spec_inplace["argv"].index("--approval-mode") + 1] == "auto"
        assert "STEP_PERMISSION_PRESET" not in spec_inplace["env"]


def test_step_rejects_credential_env(tmp_path: Path) -> None:
    with pytest.raises(UnsafeModeError, match="凭据"):
        get_driver("step").build_spec(
            _make_plan(
                tmp_path, carrier="step", mode="A1", slug="bad", model="step/step-5",
                extra_env={"STEP_API_KEY": "sk-test"},
            )
        )


@pytest.mark.parametrize("carrier", ["grok", "claude", "step"])
def test_carriers_honestly_report_no_live_request_support(tmp_path: Path, carrier: str) -> None:
    driver = get_driver(carrier)
    plan = _make_plan(tmp_path, carrier=carrier, mode="A1", slug=f"live-{carrier}", model="m")
    assert driver.supports_live_request is False
    assert driver.request_wrap_up(plan, {}) is False


def test_step_unknown_event_stream_needs_verifier(tmp_path: Path) -> None:
    jsonl = tmp_path / "step-partial.jsonl"
    jsonl.write_text('{"type":"turn_start","sessionId":"st-1"}\n', encoding="utf-8")
    st = normalize_jsonl_file("step", jsonl, exit_code=0)
    assert st["derived_state"] == "DONE_UNVERIFIED"
    assert st["needs_verifier"] is True


def test_step_normalizes_021_event_stream(tmp_path: Path) -> None:
    jsonl = tmp_path / "step-ok.jsonl"
    jsonl.write_text(
        '\n'.join([
            json.dumps({"type": "session", "version": 3, "id": "sess-step-021"}),
            json.dumps({
                "type": "message_end",
                "message": {
                    "role": "assistant",
                    "model": "step-5",
                    "content": [{"type": "text", "text": "OK_STEP_021"}],
                },
            }),
            json.dumps({"type": "agent_end", "willRetry": False, "messageCount": 3}),
        ]) + '\n',
        encoding="utf-8",
    )
    st = normalize_jsonl_file("step", jsonl, exit_code=0)
    assert st["derived_state"] == "DONE_OK"
    assert st["session_id"] == "sess-step-021"
    assert st["model"] == "step-5"
    assert st["result_preview"] == "OK_STEP_021"


def test_step_cli_plan_reports_carrier(tmp_path: Path) -> None:
    res_plan = subprocess.run(
        [
            sys.executable, "-S", str(CLI), "plan",
            "--carrier", "step", "--mode", "A1", "--dir", str(tmp_path),
            "--slug", "smoke-step", "--model", "step/step-5", "--prompt-text", "hi", "--json",
        ],
        capture_output=True, text=True, encoding="utf-8", env=_minimal_env(), cwd=PLUGIN_ROOT, timeout=10,
    )
    assert res_plan.returncode == 0, res_plan.stderr
    assert json.loads(res_plan.stdout)["data"]["carrier"] == "step"


@pytest.mark.parametrize(
    "payload",
    [
        {"type": "AgentThoughtChunk", "chunk_type": "thinking"},
        {"type": "thinking_delta"},
        {"type": "message", "event": "reasoning"},
        {"type": "stream_event", "event": {"type": "content_block_start", "content_block": {"type": "thinking"}}},
        {"type": "stream_event", "event": {"type": "content_block_delta", "delta": {"type": "thinking_delta"}}},
        {"type": "message_update", "delta": {"type": "thinking_delta"}},
        {"type": "message_delta", "update": {"type": "reasoning"}},
    ],
)
def test_is_thinking_event_accepts_cross_carrier_shapes(payload: dict) -> None:
    assert is_thinking_event(payload) is True


@pytest.mark.parametrize("carrier", ["grok", "claude", "step"])
def test_assistant_thinking_only_is_not_progress(carrier: str) -> None:
    payload = {
        "type": "assistant" if carrier != "step" else "message_end",
        "message": {"role": "assistant", "content": [{"type": "thinking", "thinking": "..."}]},
    }
    event = get_driver(carrier).normalize_event(payload)
    assert event["progress"] is False
    assert event["thinking"] is True


@pytest.mark.parametrize(
    "carrier,block_type",
    [("grok", "tool_use"), ("claude", "tool_use"), ("step", "toolCall")],
)
def test_assistant_tool_use_is_progress(carrier: str, block_type: str) -> None:
    payload = {
        "type": "assistant" if carrier != "step" else "message_end",
        "message": {"role": "assistant", "content": [{"type": block_type, "id": "tool-1"}]},
    }
    event = get_driver(carrier).normalize_event(payload)
    assert event["progress"] is True
    assert event["thinking"] is False


@pytest.mark.parametrize("carrier", ["grok", "claude", "step"])
def test_unknown_event_is_neither_progress_nor_thinking(carrier: str) -> None:
    event = get_driver(carrier).normalize_event({"type": "future_event"})
    assert event["progress"] is False
    assert event["thinking"] is False


def test_real_claude_system_thinking_tokens_is_not_progress() -> None:
    payload = {
        "type": "system",
        "subtype": "thinking_tokens",
        "estimated_tokens": 1,
        "estimated_tokens_delta": 1,
    }
    event = get_driver("claude").normalize_event(payload)
    assert event["thinking"] is True
    assert event["progress"] is False


@pytest.mark.parametrize("subtype", ["started", "completed"])
def test_real_grok_tool_call_is_progress(subtype: str) -> None:
    event = get_driver("grok").normalize_event({"type": "tool_call", "subtype": subtype})
    assert event["progress"] is True
    assert event["thinking"] is False


@pytest.mark.parametrize("subtype", ["delta", "completed"])
def test_real_grok_thinking_event_is_not_progress(subtype: str) -> None:
    event = get_driver("grok").normalize_event({"type": "thinking", "subtype": subtype, "text": "..."})
    assert event["thinking"] is True
    assert event["progress"] is False


def test_derive_status_treats_nonzero_exit_with_result_as_done_err(tmp_path: Path) -> None:
    jsonl = tmp_path / "nonzero.jsonl"
    jsonl.write_text(
        json.dumps({"type": "result", "subtype": "success", "is_error": False, "result": "ok"}) + "\n",
        encoding="utf-8",
    )
    status = normalize_jsonl_file("grok", jsonl, exit_code=1)
    assert status["derived_state"] == "DONE_ERR"


def test_step_blocked_terminate_with_agent_end_is_done_err(tmp_path: Path) -> None:
    jsonl = tmp_path / "blocked.jsonl"
    jsonl.write_text(
        "\n".join([
            json.dumps({"type": "session", "id": "sess-blocked"}),
            json.dumps({
                "type": "tool_execution_end",
                "toolName": "run_command",
                "result": {"isError": True, "terminate": True},
                "isError": True,
                "executed": False,
                "notExecuted": {"kind": "blocked", "by": "no_approver"},
            }),
            json.dumps({"type": "agent_end", "willRetry": False, "messageCount": 2}),
        ]) + "\n",
        encoding="utf-8",
    )
    status = normalize_jsonl_file("step", jsonl, exit_code=0)
    assert status["derived_state"] == "DONE_ERR"
    assert status["permission_error"] is True
    assert status["blocked_terminated"] is True
    assert "blocked" in (status["last_error"] or "")


def test_normalize_jsonl_file_retries_transient_permission_error(tmp_path: Path, monkeypatch) -> None:
    jsonl = tmp_path / "retry.jsonl"
    jsonl.write_text(
        json.dumps({"type": "result", "subtype": "success", "is_error": False, "result": "ok"}) + "\n",
        encoding="utf-8",
    )
    out_status = tmp_path / "retry.jsonl.status.json"
    real_replace = os.replace
    calls = {"count": 0}

    def flaky_replace(src, dst):
        calls["count"] += 1
        if calls["count"] == 1:
            raise PermissionError("transient lock")
        return real_replace(src, dst)

    monkeypatch.setattr(os, "replace", flaky_replace)
    status = normalize_jsonl_file("grok", jsonl, exit_code=0, out_status_path=out_status)
    assert calls["count"] == 2
    assert status["derived_state"] == "DONE_OK"
    assert json.loads(out_status.read_text(encoding="utf-8"))["derived_state"] == "DONE_OK"
    assert not list(tmp_path.glob("*.tmp"))
