"""Regression tests for 0.5.1 runtime fixes:
1. Active thinking between stall_seconds (180s) and thinking_stall_seconds (600s) stays RUNNING.
2. Tianshu A2/B2 stages external prompt files inside worktree cwd and cleans up on exit.
3. Step write/exec modes pass --non-interactive-denial continue while A1 keeps terminate.
4. Claude A1 disallowedTools blocks WebFetch and WebSearch to prevent web rabbit holes.
"""

from __future__ import annotations

import json
import os
import subprocess
import sys
import time
from datetime import datetime, timezone
from pathlib import Path

import pytest

from lib.drivers import ExecutionPlan, get_driver
from lib.monitor import status_one, wait_for_tasks
from tests.test_runner_and_cli import isolated_env, write_fake_carrier

PLUGIN_ROOT = Path(__file__).resolve().parents[1]
CLI = PLUGIN_ROOT / "lib" / "cli.py"


def _iso_ago(now: float, seconds: int) -> str:
    return datetime.fromtimestamp(now - seconds, timezone.utc).isoformat()


def test_active_thinking_between_stall_and_thinking_limit_stays_running_not_stalled(tmp_path: Path) -> None:
    """Reproduces glm-5.4 at 225s continuous thinking (heartbeat=1s, progress_idle=228s > 180s)."""
    now = float(int(time.time()))
    status_path = tmp_path / "glm.jsonl.status.json"
    status_path.write_text(
        json.dumps(
            {
                "schema_version": 2,
                "exited": False,
                "has_result": False,
                "started_at": _iso_ago(now, 600),
                "last_progress_at": _iso_ago(now, 228),
                "last_heartbeat_at": _iso_ago(now, 1),
                "thinking": {
                    "since_at": _iso_ago(now, 225),
                    "current_seconds": 225,
                    "current_chunks": 16476,
                    "max_seconds": 335,
                    "max_chunks": 24734,
                    "total_seconds": 564,
                    "total_chunks": 41706,
                    "segments": 4,
                },
            }
        ),
        encoding="utf-8",
    )
    jsonl_path = tmp_path / "glm.jsonl"
    jsonl_path.write_text('{"type":"system","subtype":"thinking_tokens"}\n', encoding="utf-8")
    os.utime(jsonl_path, (now - 1, now - 1))

    row = status_one(tmp_path, "glm", stall_seconds=180, now=now, thinking_stall_seconds=600)
    assert row["state"] == "RUNNING"
    assert row["anomaly"] is False
    assert row["idle_seconds"] == 228
    assert row["heartbeat_idle_seconds"] == 1

    payload, code = wait_for_tasks(
        tmp_path, "glm", stall_seconds=180, max_wait_seconds=0, thinking_stall_seconds=600
    )
    assert code == 4
    assert payload["exit_reason"] == "TIMEOUT"
    assert payload["anomalies"] == []

    # Once active thinking crosses thinking_stall_seconds (600s), it transitions to THINKING_RUNAWAY.
    status_path.write_text(
        json.dumps(
            {
                "schema_version": 2,
                "exited": False,
                "has_result": False,
                "started_at": _iso_ago(now, 900),
                "last_progress_at": _iso_ago(now, 610),
                "last_heartbeat_at": _iso_ago(now, 1),
                "thinking": {
                    "since_at": _iso_ago(now, 605),
                    "current_seconds": 605,
                    "current_chunks": 45000,
                },
            }
        ),
        encoding="utf-8",
    )
    row_runaway = status_one(tmp_path, "glm", stall_seconds=180, now=now, thinking_stall_seconds=600)
    assert row_runaway["state"] == "THINKING_RUNAWAY"
    assert row_runaway["anomaly"] is True


def test_non_thinking_idle_with_fresh_heartbeat_still_stalls(tmp_path: Path) -> None:
    """When thinking.since_at is None (not actively thinking), progress idle >= stall_seconds still stalls."""
    now = float(int(time.time()))
    (tmp_path / "idle.jsonl.status.json").write_text(
        json.dumps(
            {
                "schema_version": 2,
                "exited": False,
                "has_result": False,
                "last_progress_at": _iso_ago(now, 220),
                "last_heartbeat_at": _iso_ago(now, 1),
                "thinking": {"since_at": None, "current_seconds": 0, "current_chunks": 0},
            }
        ),
        encoding="utf-8",
    )
    (tmp_path / "idle.jsonl").write_text('{"type":"system"}\n', encoding="utf-8")
    os.utime(tmp_path / "idle.jsonl", (now - 1, now - 1))

    row = status_one(tmp_path, "idle", stall_seconds=180, now=now, thinking_stall_seconds=600)
    assert row["state"] == "STALLED"
    assert row["anomaly"] is True


def test_tianshu_a2_stages_external_prompt_inside_worktree_and_cleans_up(tmp_path: Path) -> None:
    """Reproduces tianshu A2 out-of-workspace read_file block when --dir/--prompt-file is outside worktree."""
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
    # Fake tianshu enforcing strict in-cwd read boundary like real tianshu-harness v3.37.10 headless mode.
    script = tmp_path / "fake_tianshu_sandbox.py"
    script.write_text(
        "import json, pathlib, re, sys\n"
        "args = sys.argv[1:]\n"
        "p_val = args[args.index('-p') + 1]\n"
        "matched = re.search(r'Read and follow all instructions in (.+)\\.$', p_val)\n"
        "cwd = pathlib.Path.cwd().resolve()\n"
        "print(json.dumps({'type': 'system', 'subtype': 'init', 'session_id': 'ts-a2', 'model': 'deepseek-flash', 'cwd': str(cwd)}), flush=True)\n"
        "if not matched:\n"
        "    sys.exit(2)\n"
        "target = (cwd / pathlib.Path(matched.group(1))).resolve() if not pathlib.Path(matched.group(1)).is_absolute() else pathlib.Path(matched.group(1)).resolve()\n"
        "if not target.is_relative_to(cwd) or not target.is_file():\n"
        "    msg = f'Path outside project directory: {target} (workspace root: {cwd})'\n"
        "    print(json.dumps({'type': 'result', 'subtype': 'error', 'session_id': 'ts-a2', 'is_error': True, 'result': msg, 'outcome': {'status': 'blocked', 'reason': 'out_of_workspace'}}), flush=True)\n"
        "    sys.exit(1)\n"
        "body = target.read_text(encoding='utf-8')\n"
        "ans = 'READ_OK:' + ('CANARY_TOKEN_051' if 'CANARY_TOKEN_051' in body else 'MISSING')\n"
        "print(json.dumps({'type': 'result', 'subtype': 'success', 'session_id': 'ts-a2', 'is_error': False, 'result': ans, 'outcome': {'status': 'completed', 'answer': ans}}), flush=True)\n",
        encoding="utf-8",
    )
    write_fake_carrier(bindir, "tianshu", script)

    cfg = tmp_path / "config.toml"
    cfg.write_text(
        '[ugw]\nbase_url = "https://ugw.example.invalid"\napi_key = "test-secret-token"\ntimeout_sec = 5\n\n'
        '[models.deepseek-flash]\nharness = "tianshu"\ncarrier_model = "ugw:deepseek-flash"\n'
        'source = "ugw"\ntags = ["review"]\ntimeout_sec = 30\n',
        encoding="utf-8",
    )
    env = isolated_env(tmp_path, bindir, cfg, include_git=True)

    ext_prompt = tmp_path / "external.prompt.md"
    ext_prompt.write_text("Verify CANARY_TOKEN_051 inside worktree.\nLine 2.\n", encoding="utf-8")
    out_dir = tmp_path / "out-dir"

    res = subprocess.run(
        [
            sys.executable, "-S", str(CLI), "run",
            "--model", "deepseek-flash", "--mode", "A2", "--slug", "ts-a2-stage",
            "--no-skill", "--dir", str(out_dir), "--prompt-file", str(ext_prompt), "--json",
        ],
        cwd=repo, env=env, capture_output=True, text=True, encoding="utf-8", timeout=20,
    )
    assert res.returncode == 0, res.stdout + res.stderr
    data = json.loads(res.stdout)["data"]
    assert data["run"]["state"] == "DONE_OK"
    result_text = Path(data["run"]["result_path"]).read_text(encoding="utf-8")
    assert "READ_OK:CANARY_TOKEN_051" in result_text

    wt_path = Path(data["status"]["worktree_path"])
    assert wt_path.is_dir()
    # Staged prompt file and directory must be cleaned up after process exit so worktree git status is clean.
    assert not (wt_path / ".subagent-dispatch").exists()
    porcelain = subprocess.run(
        ["git", "status", "--porcelain"], cwd=wt_path, check=True, capture_output=True, text=True
    )
    assert porcelain.stdout.strip() == ""
    subprocess.run(["git", "worktree", "remove", "--force", str(wt_path)], cwd=repo, check=False, capture_output=True)


@pytest.mark.parametrize(
    "mode,expected_denial",
    [
        ("A1", "terminate"),
        ("ResumeA1", "terminate"),
        ("A2", "continue"),
        ("B1", "continue"),
        ("B2", "continue"),
        ("ResumeB", "continue"),
    ],
)
def test_step_exec_modes_continue_on_noninteractive_denial_while_a1_terminates(
    tmp_path: Path, mode: str, expected_denial: str
) -> None:
    plan = ExecutionPlan(
        carrier="step",
        mode=mode,
        slug="step-denial",
        out_dir=str(tmp_path),
        model="ugw/step-5",
        prompt_text="check",
        cwd=str(tmp_path),
        resume_session_id="sess-1" if mode.startswith("Resume") else "",
    )
    argv = get_driver("step").build_spec(plan)["argv"]
    assert "--non-interactive-denial" in argv
    assert argv[argv.index("--non-interactive-denial") + 1] == expected_denial


def test_claude_a1_denies_webfetch_and_websearch(tmp_path: Path) -> None:
    plan = ExecutionPlan(
        carrier="claude",
        mode="A1",
        slug="claude-ro",
        out_dir=str(tmp_path),
        model="glm-5.4",
        prompt_text="review",
        cwd=str(tmp_path),
    )
    argv = get_driver("claude").build_spec(plan)["argv"]
    denied = argv[argv.index("--disallowedTools") + 1]
    assert "WebFetch" in denied
    assert "WebSearch" in denied
