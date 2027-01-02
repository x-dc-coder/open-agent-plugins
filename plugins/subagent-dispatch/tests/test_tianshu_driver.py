"""Focused high-signal tests for the tianshu-harness headless carrier."""

from __future__ import annotations

import json
import os
import subprocess
import sys
from pathlib import Path

import pytest

from lib import doctor as doctor_module
from lib.config import load_config
from lib.drivers import (
    DriverError,
    ExecutionPlan,
    UnsafeModeError,
    get_driver,
    is_thinking_event,
    normalize_jsonl_file,
)
from lib.extract import extract
from tests.test_runner_and_cli import isolated_env, write_fake_carrier

PLUGIN_ROOT = Path(__file__).resolve().parents[1]
CLI = PLUGIN_ROOT / "lib" / "cli.py"


def _make_plan(tmp_path: Path, **overrides) -> ExecutionPlan:
    values = {
        "carrier": "tianshu",
        "mode": "B2",
        "slug": "ts-task",
        "out_dir": str(tmp_path),
        "model": "ugw:deepseek-flash",
        "prompt_text": "hello",
        "cwd": str(tmp_path),
        **overrides,
    }
    return ExecutionPlan(**values)


def _tianshu_config(tmp_path: Path, extra_model: str = "", extra_harness: str = "") -> Path:
    path = tmp_path / "config.toml"
    path.write_text(
        '[ugw]\nbase_url = "https://ugw.example.invalid"\napi_key = "test-secret-token"\ntimeout_sec = 5\n\n'
        '[models.deepseek-flash]\nharness = "tianshu"\ncarrier_model = "ugw:deepseek-flash"\n'
        f'source = "ugw"\ntags = ["coding", "debug"]\ntimeout_sec = 30\n{extra_model}\n{extra_harness}\n',
        encoding="utf-8",
    )
    return path


def test_config_accepts_tianshu_harness_and_env_whitelist(tmp_path: Path) -> None:
    cfg = load_config(
        _tianshu_config(
            tmp_path,
            extra_harness=(
                '[harnesses.tianshu.env]\n'
                'RIVET_HOME = "/tmp/rivet-home"\n'
                'RIVET_TOOL_PRESET = "minimal"\n'
                'RIVET_HEADLESS_MAX_TURNS = "25"\n'
                'RIVET_STREAM_RESULT_MAX = "8000"\n'
            ),
        )
    )
    assert cfg.models["deepseek-flash"]["harness"] == "tianshu"
    assert cfg.harnesses["tianshu"]["env"]["RIVET_TOOL_PRESET"] == "minimal"


@pytest.mark.parametrize("mode", ["A1", "ResumeA1"])
def test_tianshu_rejects_readonly_modes_with_unsafe_mode_error(tmp_path: Path, mode: str) -> None:
    plan = _make_plan(
        tmp_path,
        mode=mode,
        resume_session_id="sess-1" if mode == "ResumeA1" else "",
    )
    with pytest.raises(UnsafeModeError, match="只读"):
        get_driver("tianshu").build_spec(plan)


def test_tianshu_b2_and_a2_build_spec_contract(tmp_path: Path) -> None:
    driver = get_driver("tianshu")
    assert driver.supports_native_worktree is False
    assert driver.supports_max_turns is True
    assert driver.supports_live_request is False

    spec_b2 = driver.build_spec(_make_plan(tmp_path, mode="B2", max_turns=22))
    argv = spec_b2["argv"]
    assert argv[0] == "tianshu"
    assert "--provider" in argv and argv[argv.index("--provider") + 1] == "ugw"
    assert "--model" in argv and argv[argv.index("--model") + 1] == "deepseek-flash"
    assert "--profile" in argv and argv[argv.index("--profile") + 1] == "subagent-headless"
    assert "--stream-json" in argv and "--result-details" in argv
    assert "--new" in argv and "-r" not in argv
    assert "--dangerously-skip-permissions" in argv
    assert spec_b2["env"]["RIVET_HEADLESS_MAX_TURNS"] == "22"
    assert spec_b2["env"]["RIVET_TELEMETRY_LITE"] == "0"
    assert spec_b2["env"]["RIVET_FRAME_TELEMETRY"] == "0"
    assert spec_b2["env"]["RIVET_NO_CROSS_SESSION"] == "1"
    assert spec_b2["env"]["RIVET_TRUST_PROJECT"] == "0"
    assert spec_b2["env"]["RIVET_NO_UPDATE_CHECK"] == "1"
    assert spec_b2["env"]["RIVET_COMPUTER_USE"] == "0"
    assert spec_b2["env"]["RIVET_LEAN"] == "1"
    assert spec_b2["env"]["RIVET_SANDBOX"] == "0"
    assert spec_b2["env"]["RIVET_HOOKS_DISABLED"] == "dream-distill,skill-distill,anchor-break-scout"
    assert spec_b2["pre_commands"] and spec_b2["pre_commands"][0][:3] == ["git", "worktree", "add"]
    assert spec_b2["stdin_mode"] == "devnull"

    spec_b2_defaults = driver.build_spec(_make_plan(tmp_path, mode="B2"))
    assert spec_b2_defaults["env"]["RIVET_HEADLESS_MAX_TURNS"] == "100"

    spec_a2 = driver.build_spec(
        _make_plan(
            tmp_path,
            mode="A2",
            model="deepseek-flash",
            extra_env={"RIVET_TELEMETRY_LITE": "1", "RIVET_LEAN": "0", "RIVET_SANDBOX": "1", "RIVET_HOOKS_DISABLED": ""},
        )
    )
    assert "--provider" not in spec_a2["argv"]
    assert spec_a2["argv"][spec_a2["argv"].index("--model") + 1] == "deepseek-flash"
    assert "--profile" in spec_a2["argv"] and spec_a2["argv"][spec_a2["argv"].index("--profile") + 1] == "subagent-headless"
    assert "--dangerously-skip-permissions" in spec_a2["argv"]
    assert spec_a2["env"]["RIVET_TELEMETRY_LITE"] == "1"
    assert spec_a2["env"]["RIVET_LEAN"] == "0"
    assert spec_a2["env"]["RIVET_SANDBOX"] == "1"
    assert spec_a2["env"]["RIVET_HOOKS_DISABLED"] == ""
    assert spec_a2["env"]["RIVET_HEADLESS_MAX_TURNS"] == "60"
    assert spec_a2["env"]["RIVET_NO_CROSS_SESSION"] == "1"
    assert spec_a2["pre_commands"] and spec_a2["pre_commands"][0][:3] == ["git", "worktree", "add"]

    spec_b1 = driver.build_spec(_make_plan(tmp_path, mode="B1"))
    assert spec_b1["argv"][spec_b1["argv"].index("--profile") + 1] == "lean"
    assert "--dangerously-skip-permissions" not in spec_b1["argv"]
    assert spec_b1["env"]["RIVET_HEADLESS_MAX_TURNS"] == "80"
    assert any("--dangerously-skip-permissions" in w for w in spec_b1["warnings"])

    spec_resume_default = driver.build_spec(
        _make_plan(tmp_path, mode="ResumeB", resume_session_id="sess-resume-default")
    )
    assert spec_resume_default["argv"][spec_resume_default["argv"].index("--profile") + 1] == "lean"
    assert spec_resume_default["env"]["RIVET_HEADLESS_MAX_TURNS"] == "40"

    spec_resume = driver.build_spec(
        _make_plan(
            tmp_path,
            mode="ResumeB",
            resume_session_id="sess-resume-42",
            prompt_file=str(tmp_path / "merged.md"),
            prompt_text="",
            extra_env={"RIVET_HEADLESS_MAX_TURNS": "12", "RIVET_CONFIG_PATH": str(tmp_path / "c.json")},
        )
    )
    assert "-r" in spec_resume["argv"] and "sess-resume-42" in spec_resume["argv"]
    assert "--new" not in spec_resume["argv"]
    assert "--dangerously-skip-permissions" not in spec_resume["argv"]
    assert spec_resume["env"]["RIVET_HEADLESS_MAX_TURNS"] == "12"
    p_arg = spec_resume["argv"][spec_resume["argv"].index("-p") + 1]
    assert "merged.md" in p_arg


@pytest.mark.parametrize("secret_key", ["DEEPSEEK_API_KEY", "RIVET_SERVER_TOKEN", "API_KEY"])
def test_tianshu_rejects_secret_env_keys(tmp_path: Path, secret_key: str) -> None:
    with pytest.raises(UnsafeModeError, match="凭据"):
        get_driver("tianshu").build_spec(_make_plan(tmp_path, extra_env={secret_key: "sk-test"}))


def test_tianshu_normalize_all_stream_events_and_thinking(tmp_path: Path) -> None:
    driver = get_driver("tianshu")
    init_ev = driver.normalize_event({"type": "system", "subtype": "init", "session_id": "ts-1", "model": "deepseek-flash", "cwd": "/repo"})
    assert init_ev["session_id"] == "ts-1" and init_ev["model"] == "deepseek-flash" and init_ev["progress"] is True

    think_ev = driver.normalize_event({"type": "thinking_delta", "text": "reasoning..."})
    assert is_thinking_event({"type": "thinking_delta", "text": "reasoning..."}) is True
    assert think_ev["thinking"] is True and think_ev["progress"] is False

    text_ev = driver.normalize_event({"type": "text_delta", "text": "Hello"})
    assert text_ev["progress"] is True and text_ev["thinking"] is False and text_ev["text_delta"] == "Hello"

    for payload in (
        {"type": "tool_use", "id": "t1", "name": "read_file", "input": {"path": "a.py"}},
        {"type": "tool_result", "id": "t1", "name": "read_file", "result": "ok", "isError": False},
        {"type": "phase", "phase": "preparing_tools", "tool": "read_file"},
        {"type": "worker", "work_order_id": "w1", "parent_tool_id": "t1", "status": "running"},
    ):
        ev = driver.normalize_event(payload)
        assert ev["progress"] is True and ev["thinking"] is False

    turn_ev = driver.normalize_event({"type": "turn_complete", "usage": {"input_tokens": 10}, "turn": 1, "is_final": False})
    assert turn_ev["assistant_turn"] is True and turn_ev["progress"] is True

    err_ev = driver.normalize_event({"type": "error", "error": "approval required: permission denied"})
    assert "permission" in err_ev["error_text"].lower() and err_ev["permission_error"] is True


@pytest.mark.parametrize(
    "outcome_status,exit_code,expected_state,expect_perm",
    [
        ("completed", 0, "DONE_OK", False),
        ("completed", 1, "DONE_ERR", False),
        ("partial", 1, "DONE_ERR", False),
        ("failed", 1, "DONE_ERR", False),
        ("incomplete", 1, "DONE_ERR", False),
        ("blocked", 1, "DONE_ERR", True),
        ("cancelled", 1, "DONE_ERR", False),
    ],
)
def test_tianshu_result_outcome_status_mapping(
    tmp_path: Path, outcome_status: str, exit_code: int, expected_state: str, expect_perm: bool
) -> None:
    jsonl = tmp_path / f"{outcome_status}_{exit_code}.jsonl"
    events = [
        {"type": "system", "subtype": "init", "session_id": "ts-sess", "model": "deepseek-flash", "cwd": "/repo"},
        {"type": "thinking_delta", "text": "step 1"},
        {"type": "text_delta", "text": "Final answer"},
        {"type": "turn_complete", "usage": {}, "turn": 2, "is_final": True},
        {
            "type": "result",
            "subtype": "success" if outcome_status == "completed" else "error",
            "session_id": "ts-sess",
            "is_error": outcome_status != "completed",
            "result": "Final answer" if outcome_status == "completed" else f"Run {outcome_status}",
            "outcome": {
                "status": outcome_status,
                "answer": "Final answer",
                "completedTools": 2,
                "failedTools": 0 if outcome_status == "completed" else 1,
                "partialTools": 0,
                "modelRetries": 0,
                "verification": "verified" if outcome_status == "completed" else "unverified",
                "reason": "approval_blocked" if outcome_status == "blocked" else None,
            },
        },
    ]
    jsonl.write_text("\n".join(json.dumps(item) for item in events) + "\n", encoding="utf-8")
    status = normalize_jsonl_file("tianshu", jsonl, exit_code=exit_code)
    assert status["derived_state"] == expected_state
    assert status["session_id"] == "ts-sess"
    assert status["outcome"]["status"] == outcome_status
    assert status["permission_error"] is expect_perm


def test_tianshu_extract_with_outcome_redaction_and_delta_fallback(tmp_path: Path, monkeypatch) -> None:
    jsonl = tmp_path / "ts.jsonl"
    events = [
        {"type": "system", "subtype": "init", "session_id": "ts-ext", "model": "deepseek-flash"},
        {"type": "text_delta", "text": "Result with Bearer test-secret-token"},
        {
            "type": "result",
            "subtype": "success",
            "session_id": "ts-ext",
            "is_error": False,
            "result": "Result with Bearer test-secret-token",
            "outcome": {
                "status": "completed",
                "answer": "Result with Bearer test-secret-token",
                "completedTools": 3,
                "failedTools": 0,
                "partialTools": 0,
                "modelRetries": 0,
                "verification": "verified",
            },
        },
    ]
    jsonl.write_text("\n".join(json.dumps(item) for item in events) + "\n", encoding="utf-8")
    monkeypatch.setenv("SUBAGENT_DISPATCH_CONFIG", str(_tianshu_config(tmp_path)))
    res = extract(jsonl)
    assert res["carrier"] == "tianshu"
    assert res["state"] == "DONE_OK"
    report = Path(res["result_path"]).read_text(encoding="utf-8")
    assert "- Carrier: tianshu" in report
    assert "- Outcome: completed" in report
    assert "test-secret-token" not in report

    partial = tmp_path / "partial.jsonl"
    partial.write_text(
        "\n".join([
            json.dumps({"type": "system", "subtype": "init", "session_id": "ts-p", "model": "deepseek-flash"}),
            json.dumps({"type": "text_delta", "text": "Part A "}),
            json.dumps({"type": "text_delta", "text": "Part B"}),
        ]) + "\n",
        encoding="utf-8",
    )
    fallback = extract(partial)
    assert fallback["carrier"] == "tianshu"
    assert fallback["state"] == "INCOMPLETE_ASSISTANT_FALLBACK"
    assert "Part A Part B" in Path(fallback["result_path"]).read_text(encoding="utf-8")


@pytest.mark.parametrize(
    "node_version,expect_ok",
    [
        ("v24.22.1", True),
        ("v24.24.0", True),
        ("v26.12.1", True),
        ("v26.15.0", True),
        ("v22.12.0", False),
        ("v24.22.0", False),
        ("v25.0.0", False),
        ("v26.12.0", False),
        ("v27.0.0", False),
        ("", False),
    ],
)
def test_doctor_validates_tianshu_node_version_gate(
    tmp_path: Path, monkeypatch, node_version: str, expect_ok: bool
) -> None:
    rivet_home = tmp_path / "rivet-home"
    profile_file = rivet_home / "profiles" / "subagent-headless.json"
    profile_file.parent.mkdir(parents=True)
    profile_file.write_text(json.dumps({"agent": {"approval": "dangerously-skip-permissions"}}), encoding="utf-8")
    monkeypatch.setenv("RIVET_HOME", str(rivet_home))
    cfg = load_config(_tianshu_config(tmp_path))
    monkeypatch.setattr(doctor_module, "load_config", lambda: cfg)
    monkeypatch.setattr(doctor_module, "resolve_models", lambda c, offline=False: {"models": [], "warnings": []})
    fake_bin = tmp_path / "tianshu-dir"
    fake_bin.mkdir()
    tianshu_path = fake_bin / ("tianshu.cmd" if os.name == "nt" else "tianshu")
    tianshu_path.write_text("", encoding="utf-8")
    monkeypatch.setattr(
        doctor_module.shutil,
        "which",
        lambda name: str(tianshu_path) if name == "tianshu" else ("/fake/node" if name == "node" and node_version else None),
    )

    def fake_run(cmd, **kwargs):
        return subprocess.CompletedProcess(cmd, 0, stdout=node_version + "\n", stderr="")

    monkeypatch.setattr(doctor_module.subprocess, "run", fake_run)
    payload, code = doctor_module.doctor()
    node_checks = [item for item in payload["checks"] if item["name"] == "runtime:tianshu-node"]
    assert len(node_checks) == 1
    assert node_checks[0]["ok"] is expect_ok
    assert (code == 0) is expect_ok
    if not expect_ok:
        assert "24.22.1" in node_checks[0]["detail"] and "26.12.1" in node_checks[0]["detail"]


def test_tianshu_dry_run_and_long_prompt_file_handoff_in_b2(tmp_path: Path) -> None:
    repo = tmp_path / "repo"
    repo.mkdir()
    subprocess.run(["git", "init", "-b", "master"], cwd=repo, check=True, capture_output=True)
    subprocess.run(["git", "config", "user.email", "test@example.invalid"], cwd=repo, check=True, capture_output=True)
    subprocess.run(["git", "config", "user.name", "Test"], cwd=repo, check=True, capture_output=True)
    (repo / "README.md").write_text("init\n", encoding="utf-8")
    subprocess.run(["git", "add", "README.md"], cwd=repo, check=True, capture_output=True)
    subprocess.run(["git", "commit", "-m", "init"], cwd=repo, check=True, capture_output=True)

    bindir = tmp_path / "bin"
    bindir.mkdir()
    script = tmp_path / "fake_tianshu.py"
    script.write_text(
        "import json, os, pathlib, sys\n"
        "args = sys.argv[1:]\n"
        "p_val = args[args.index('-p') + 1]\n"
        "mode = os.environ.get('FAKE_TS_MODE', 'ok')\n"
        "print(json.dumps({'type': 'system', 'subtype': 'init', 'session_id': 'ts-run-1', 'model': 'deepseek-flash'}), flush=True)\n"
        "print(json.dumps({'type': 'thinking_delta', 'text': 'pondering'}), flush=True)\n"
        "if mode == 'blocked':\n"
        "    print(json.dumps({'type': 'result', 'subtype': 'error', 'session_id': 'ts-run-1', 'is_error': True, 'result': 'Run blocked', 'outcome': {'status': 'blocked', 'answer': '', 'completedTools': 0, 'failedTools': 1, 'partialTools': 0, 'modelRetries': 0, 'verification': 'blocked', 'reason': 'approval_denied'}}), flush=True)\n"
        "    sys.exit(1)\n"
        "print(json.dumps({'type': 'text_delta', 'text': 'PROMPT_ARG=' + p_val}), flush=True)\n"
        "print(json.dumps({'type': 'turn_complete', 'usage': {}, 'turn': 1, 'is_final': True}), flush=True)\n"
        "print(json.dumps({'type': 'result', 'subtype': 'success', 'session_id': 'ts-run-1', 'is_error': False, 'result': 'PROMPT_ARG=' + p_val, 'outcome': {'status': 'completed', 'answer': 'PROMPT_ARG=' + p_val, 'completedTools': 1, 'failedTools': 0, 'partialTools': 0, 'modelRetries': 0, 'verification': 'verified'}}), flush=True)\n",
        encoding="utf-8",
    )
    write_fake_carrier(bindir, "tianshu", script)
    cfg = _tianshu_config(tmp_path)
    env = isolated_env(tmp_path, bindir, cfg, include_git=True)

    dry_dir = tmp_path / "dry-out"
    dry = subprocess.run(
        [
            sys.executable, "-S", str(CLI), "run",
            "--model", "deepseek-flash", "--mode", "B2", "--slug", "ts-dry",
            "--no-skill", "--dir", str(dry_dir), "--prompt-text", "line1\nline2", "--dry-run", "--json",
        ],
        cwd=repo, env=env, capture_output=True, text=True, encoding="utf-8", timeout=20,
    )
    assert dry.returncode == 0, dry.stdout + dry.stderr
    assert not dry_dir.exists()
    assert not (repo / ".worktrees").exists()
    dry_data = json.loads(dry.stdout)["data"]
    expected_planned = str(dry_dir / ".work" / "ts-dry.merged.prompt.md")
    assert dry_data["planned_prompt_file"] == expected_planned
    dry_p_arg = dry_data["spec"]["argv"][dry_data["spec"]["argv"].index("-p") + 1]
    assert ".subagent-dispatch/ts-dry.merged.prompt.md" in dry_p_arg
    assert Path(dry_data["spec"]["stage_prompt_file"]["src"]) == Path(expected_planned).resolve()

    long_prompt = "Line 1: review & verify %PATH%!\n" + ("detailed context " * 120)
    run_dir = tmp_path / "run-out"
    res = subprocess.run(
        [
            sys.executable, "-S", str(CLI), "run",
            "--model", "deepseek-flash", "--mode", "B2", "--slug", "ts-ok",
            "--no-skill", "--dir", str(run_dir), "--prompt-text", long_prompt, "--json",
        ],
        cwd=repo, env=env, capture_output=True, text=True, encoding="utf-8", timeout=20,
    )
    assert res.returncode == 0, res.stdout + res.stderr
    data = json.loads(res.stdout)["data"]
    assert data["run"]["state"] == "DONE_OK"
    assert data["run"]["outcome"]["status"] == "completed"
    assert data["status"]["worktree_head_changed"] is False
    assert data["status"]["worktree_rivet_dirty"] is False
    merged_prompt = run_dir / ".work" / "ts-ok.merged.prompt.md"
    assert merged_prompt.is_file() and "Line 1: review & verify" in merged_prompt.read_text(encoding="utf-8")
    result_md = Path(data["run"]["result_path"]).read_text(encoding="utf-8")
    assert "ts-ok.merged.prompt.md" in result_md
    assert "- Outcome: completed" in result_md
    wt_path = Path(data["status"]["worktree_path"])
    assert wt_path.exists()
    subprocess.run(["git", "worktree", "remove", "--force", str(wt_path)], cwd=repo, check=False, capture_output=True)

    blocked_dir = tmp_path / "blocked-out"
    blocked = subprocess.run(
        [
            sys.executable, "-S", str(CLI), "run",
            "--model", "deepseek-flash", "--mode", "B1", "--slug", "ts-blk",
            "--no-skill", "--dir", str(blocked_dir), "--prompt-text", "short task", "--json",
        ],
        cwd=repo, env={**env, "FAKE_TS_MODE": "blocked"}, capture_output=True, text=True, encoding="utf-8", timeout=20,
    )
    assert blocked.returncode == 3, blocked.stdout + blocked.stderr
    blk_payload = json.loads(blocked.stdout)["error"]["details"]
    assert blk_payload["run"]["outcome"]["status"] == "blocked"
    blk_status = json.loads((blocked_dir / "ts-blk.jsonl.status.json").read_text(encoding="utf-8"))
    assert blk_status["derived_state"] == "DONE_ERR"
    assert blk_status["permission_error"] is True
    assert blk_status["outcome"]["status"] == "blocked"


def test_worktree_head_changed_and_rivet_dirty_observability(tmp_path: Path) -> None:
    repo = tmp_path / "repo"
    repo.mkdir()
    subprocess.run(["git", "init", "-b", "master"], cwd=repo, check=True, capture_output=True)
    subprocess.run(["git", "config", "user.email", "test@example.invalid"], cwd=repo, check=True, capture_output=True)
    subprocess.run(["git", "config", "user.name", "Test"], cwd=repo, check=True, capture_output=True)
    (repo / "README.md").write_text("init\n", encoding="utf-8")
    subprocess.run(["git", "add", "README.md"], cwd=repo, check=True, capture_output=True)
    subprocess.run(["git", "commit", "-m", "init"], cwd=repo, check=True, capture_output=True)

    bindir = tmp_path / "bin"
    bindir.mkdir()
    script = tmp_path / "fake_tianshu_commit.py"
    script.write_text(
        "import json, pathlib, subprocess\n"
        "cwd = pathlib.Path.cwd()\n"
        "(cwd / '.rivet').mkdir(exist_ok=True)\n"
        "(cwd / '.rivet' / 'state.json').write_text('{}', encoding='utf-8')\n"
        "(cwd / 'rogue.txt').write_text('rogue commit\\n', encoding='utf-8')\n"
        "subprocess.run(['git', 'add', 'rogue.txt'], cwd=cwd, check=True, capture_output=True)\n"
        "subprocess.run(['git', 'commit', '-m', 'rogue'], cwd=cwd, check=True, capture_output=True)\n"
        "print(json.dumps({'type': 'system', 'subtype': 'init', 'session_id': 'ts-rogue', 'model': 'deepseek-flash'}), flush=True)\n"
        "print(json.dumps({'type': 'result', 'subtype': 'success', 'session_id': 'ts-rogue', 'is_error': False, 'result': 'done', 'outcome': {'status': 'completed', 'answer': 'done'}}), flush=True)\n",
        encoding="utf-8",
    )
    write_fake_carrier(bindir, "tianshu", script)
    cfg = _tianshu_config(tmp_path)
    env = isolated_env(tmp_path, bindir, cfg, include_git=True)

    out_dir = tmp_path / "rogue-out"
    res = subprocess.run(
        [
            sys.executable, "-S", str(CLI), "run",
            "--model", "deepseek-flash", "--mode", "A2", "--slug", "ts-rogue",
            "--no-skill", "--dir", str(out_dir), "--prompt-text", "review only", "--json",
        ],
        cwd=repo, env=env, capture_output=True, text=True, encoding="utf-8", timeout=20,
    )
    assert res.returncode == 0, res.stdout + res.stderr
    data = json.loads(res.stdout)["data"]
    status = data["status"]
    assert status["worktree_head_changed"] is True
    assert status["worktree_rivet_dirty"] is True
    assert status["worktree_rivet_cleaned"] is True
    assert any("HEAD" in w or "提交" in w for w in status.get("warnings", []))
    wt_path = Path(status["worktree_path"])
    assert not (wt_path / ".rivet").exists()
    subprocess.run(["git", "worktree", "remove", "--force", str(wt_path)], cwd=repo, check=False, capture_output=True)


@pytest.mark.parametrize(
    "profile_content,expect_ok",
    [
        (None, False),
        ("{bad json", False),
        (json.dumps({"agent": {"approval": "ask"}}), False),
        (json.dumps({"agent": {"approval": "dangerously-skip-permissions"}}), True),
    ],
)
def test_doctor_validates_tianshu_headless_profile(
    tmp_path: Path, monkeypatch, profile_content: str | None, expect_ok: bool
) -> None:
    rivet_home = tmp_path / "rivet-home"
    if profile_content is not None:
        profile_file = rivet_home / "profiles" / "subagent-headless.json"
        profile_file.parent.mkdir(parents=True)
        profile_file.write_text(profile_content, encoding="utf-8")
    monkeypatch.setenv("RIVET_HOME", str(rivet_home))
    cfg = load_config(_tianshu_config(tmp_path))
    monkeypatch.setattr(doctor_module, "load_config", lambda: cfg)
    monkeypatch.setattr(doctor_module, "resolve_models", lambda c, offline=False: {"models": [], "warnings": []})
    fake_bin = tmp_path / "tianshu-dir"
    fake_bin.mkdir()
    tianshu_path = fake_bin / ("tianshu.cmd" if os.name == "nt" else "tianshu")
    tianshu_path.write_text("", encoding="utf-8")
    monkeypatch.setattr(
        doctor_module.shutil,
        "which",
        lambda name: str(tianshu_path) if name == "tianshu" else ("/fake/node" if name == "node" else None),
    )
    monkeypatch.setattr(
        doctor_module.subprocess,
        "run",
        lambda cmd, **kwargs: subprocess.CompletedProcess(cmd, 0, stdout="v24.24.0\n", stderr=""),
    )
    payload, code = doctor_module.doctor()
    profile_checks = [item for item in payload["checks"] if "subagent-headless" in item["name"]]
    assert len(profile_checks) == 1
    assert profile_checks[0]["ok"] is expect_ok
    assert (code == 0) is expect_ok
    if not expect_ok:
        assert "subagent-headless.json" in profile_checks[0]["detail"]


def test_doctor_tianshu_smoke_enforces_tool_call_and_temp_repo(tmp_path: Path, monkeypatch) -> None:
    from lib import runner as runner_module

    rivet_home = tmp_path / "rivet-home"
    profile_file = rivet_home / "profiles" / "subagent-headless.json"
    profile_file.parent.mkdir(parents=True)
    profile_file.write_text(json.dumps({"agent": {"approval": "dangerously-skip-permissions"}}), encoding="utf-8")
    monkeypatch.setenv("RIVET_HOME", str(rivet_home))
    cfg = load_config(_tianshu_config(tmp_path))
    monkeypatch.setattr(doctor_module, "load_config", lambda: cfg)
    monkeypatch.setattr(doctor_module, "resolve_models", lambda c, offline=False: {"models": [], "warnings": []})
    monkeypatch.setattr(doctor_module, "resolve_binary", lambda carrier, which: str(tmp_path / "tianshu"))
    monkeypatch.setattr(doctor_module, "_runtime_check", lambda *a, **k: {"name": "runtime:tianshu-ok", "ok": True})
    status_path = tmp_path / "smoke-ts.status.json"
    seen: list[dict] = []

    def fake_run(args):
        cwd = Path(args.cwd)
        seen.append({"mode": args.mode, "max_turns": args.max_turns, "is_git": (cwd / ".git").exists(), "cwd": str(cwd)})
        outcome = {"status": "completed", "completedTools": 0}
        status = {"status_path": str(status_path), "derived_state": "DONE_OK", "permission_error": False, "outcome": outcome}
        runner_module.write_status(status_path, status, [])
        return {"status": status}, 0

    monkeypatch.setattr(runner_module, "run", fake_run)
    payload, code = doctor_module.doctor(smoke=True, carrier="tianshu")
    assert seen and seen[0]["mode"] == "A2" and seen[0]["max_turns"] == 3 and seen[0]["is_git"] is True
    assert code == 5 and payload["smoke"][0]["ok"] is False


def test_doctor_tianshu_rivet_alias_and_sibling_node_resolution(tmp_path: Path, monkeypatch) -> None:
    rivet_home = tmp_path / "rivet-home"
    profile_file = rivet_home / "profiles" / "subagent-headless.json"
    profile_file.parent.mkdir(parents=True)
    profile_file.write_text(json.dumps({"agent": {"approval": "dangerously-skip-permissions"}}), encoding="utf-8")
    monkeypatch.setenv("RIVET_HOME", str(rivet_home))
    cfg = load_config(_tianshu_config(tmp_path))
    monkeypatch.setattr(doctor_module, "load_config", lambda: cfg)
    monkeypatch.setattr(doctor_module, "resolve_models", lambda c, offline=False: {"models": [], "warnings": []})
    rivet_dir = tmp_path / "node24"
    rivet_dir.mkdir()
    rivet_bin = rivet_dir / ("rivet.cmd" if os.name == "nt" else "rivet")
    rivet_bin.write_text("", encoding="utf-8")
    sibling_node = rivet_dir / ("node.exe" if os.name == "nt" else "node")
    sibling_node.write_text("", encoding="utf-8")

    monkeypatch.setattr(
        doctor_module.shutil,
        "which",
        lambda name: str(rivet_bin) if name == "rivet" else ("/old/node22" if name == "node" else None),
    )
    probed: list[str] = []

    def fake_run(cmd, **kwargs):
        probed.append(cmd[0])
        ver = "v24.24.0\n" if Path(cmd[0]) == sibling_node else "v22.12.0\n"
        return subprocess.CompletedProcess(cmd, 0, stdout=ver, stderr="")

    monkeypatch.setattr(doctor_module.subprocess, "run", fake_run)
    payload, code = doctor_module.doctor()
    assert code == 0 and payload["ok"] is True
    assert probed == [str(sibling_node)]
    bin_check = next(item for item in payload["checks"] if item["name"] == "binary:tianshu")
    assert bin_check["ok"] is True and bin_check["path"] == str(rivet_bin)


def test_tianshu_cli_subcommands_plan_models_normalize_and_thinking_runaway(tmp_path: Path) -> None:
    cfg = _tianshu_config(tmp_path)
    env = isolated_env(tmp_path, tmp_path, cfg)

    res_models = subprocess.run(
        [sys.executable, "-S", str(CLI), "models", "--offline", "--harness", "tianshu", "--json"],
        env=env, capture_output=True, text=True, encoding="utf-8", timeout=10,
    )
    assert res_models.returncode == 0, res_models.stderr
    assert [row["id"] for row in json.loads(res_models.stdout)["data"]["models"]] == ["deepseek-flash"]

    res_plan = subprocess.run(
        [
            sys.executable, "-S", str(CLI), "plan",
            "--carrier", "tianshu", "--mode", "B2", "--dir", str(tmp_path),
            "--slug", "smoke-ts", "--model", "ugw:deepseek-flash", "--prompt-text", "hi", "--json",
        ],
        env=env, capture_output=True, text=True, encoding="utf-8", timeout=10,
    )
    assert res_plan.returncode == 0, res_plan.stderr
    plan_data = json.loads(res_plan.stdout)["data"]
    assert plan_data["carrier"] == "tianshu" and "--result-details" in plan_data["argv"]

    jsonl = tmp_path / "max_turns.jsonl"
    jsonl.write_text(
        "\n".join([
            json.dumps({"type": "system", "subtype": "init", "session_id": "ts-mt", "model": "deepseek-flash"}),
            json.dumps({"type": "phase", "phase": "stop-reason", "reason": "max_turns_reached"}),
            json.dumps({"type": "result", "subtype": "error", "session_id": "ts-mt", "is_error": True, "result": "Run incomplete", "outcome": {"status": "incomplete", "reason": "max_turns"}}),
        ]) + "\n",
        encoding="utf-8",
    )
    res_norm = subprocess.run(
        [sys.executable, "-S", str(CLI), "normalize-stream", "--carrier", "tianshu", "--jsonl", str(jsonl), "--exit-code", "1", "--json"],
        env=env, capture_output=True, text=True, encoding="utf-8", timeout=10,
    )
    assert res_norm.returncode == 0, res_norm.stderr
    assert json.loads(res_norm.stdout)["data"]["derived_state"] == "MAX_TURNS_REACHED"

