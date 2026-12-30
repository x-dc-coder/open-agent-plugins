from __future__ import annotations

import json
import os
import subprocess
import sys
from pathlib import Path

import pytest

from lib.audit import audit_file, audit_paths, is_test_file
from lib.guard import evaluate

ROOT = Path(__file__).resolve().parents[1]
CLI = ROOT / "lib" / "cli.py"


def run_cli(*args: str, stdin: str = "", cwd: Path = ROOT) -> subprocess.CompletedProcess[str]:
    env = {"PYTHONUTF8": "1", "PYTHONPATH": str(ROOT)}
    for key in ("SYSTEMROOT", "WINDIR", "COMSPEC"):
        if key in os.environ:
            env[key] = os.environ[key]
    return subprocess.run(
        [sys.executable, "-S", str(CLI), *args], input=stdin, text=True,
        capture_output=True, encoding="utf-8", cwd=cwd, env=env, timeout=10,
    )


@pytest.mark.parametrize("name,expected", [
    ("test_x.py", True), ("x_test.py", True), ("x.test.mjs", True),
    ("x.spec.ts", True), ("x.py", False),
])
def test_test_file_names(name: str, expected: bool) -> None:
    assert is_test_file(Path(name)) is expected


@pytest.mark.parametrize("source,code", [
    ('import subprocess\ndef test_x():\n subprocess.run(["node", "--test", "tests/a.mjs"])\n', "DQ-P0-NESTED-SUITE"),
    ('import subprocess\ndef test_x():\n subprocess.run(["pytest"])\n', "DQ-P0-NESTED-SUITE"),
    ('import os\ndef test_x():\n env = os.environ.copy()\n', "DQ-P0-HOST-ENV"),
])
def test_python_p0_rules(tmp_path: Path, source: str, code: str) -> None:
    path = tmp_path / "test_bad.py"
    path.write_text(source, encoding="utf-8")
    assert [row["code"] for row in audit_file(path)["findings"]] == [code]


@pytest.mark.parametrize("source", [
    'import subprocess\ndef test_x():\n subprocess.run(["python", "script.py"])\n',
    'import subprocess\ndef test_x():\n subprocess.run(["pytest", "tests/test_other.py"])\n',
    'import subprocess\ndef test_x():\n subprocess.run(["python", "script.py"])\n',
    'import os\ndef test_x():\n env = os.environ.copy()\n env.pop("PATH", None)\n',
    'import os\ndef test_x():\n env = os.environ.copy()\n env = {"PATH": "/bin"}\n',
    'import os\ndef test_x():\n env = os.environ.copy()\n env = {"PATH": "/bin"}\n',
    'import os\ndef test_x():\n env = os.environ.copy()\n env = {"FOO": "bar"}\n',
    'import os\ndef test_x():\n env = os.environ.copy()\n env.pop(\n     "PATH", None)\n',
    'import subprocess\ndef test_x():\n note = \'["node", "--test"]\n subprocess.run(["python", "script.py"])\n',
])
def test_python_p0_zero_false_positives(tmp_path: Path, source: str) -> None:
    path = tmp_path / "test_ok.py"
    path.write_text(source, encoding="utf-8")
    assert audit_file(path)["findings"] == []


@pytest.mark.parametrize("source,name,code", [
    ("assert len(plugins) == 3", "test_count.py", "DQ-W-HARDCODED-COUNT"),
    ("import time\ntime.sleep(1)", "test_sleep.py", "DQ-W-LONG-SLEEP"),
    ("setTimeout(done, 1000)", "count.test.js", "DQ-W-LONG-SLEEP"),
    ("assert True", "test_issue45_regression.py", "DQ-W-ISSUE-FILENAME"),
])
def test_warn_rules(tmp_path: Path, source: str, name: str, code: str) -> None:
    path = tmp_path / name
    path.write_text(source, encoding="utf-8")
    assert [row["code"] for row in audit_file(path)["findings"]] == [code]


def test_single_file_pytest_and_module_setup_are_not_nested_suites(tmp_path: Path) -> None:
    sibling = tmp_path / "test_other.py"
    sibling.write_text("def test_other(): pass", encoding="utf-8")
    path = tmp_path / "test_ok.py"
    path.write_text(
        f'import subprocess\nsubprocess.run(["pytest", "{sibling.as_posix()}"])\n'
        'def test_x():\n subprocess.run(["pytest", "tests/test_other.py"])\n', encoding="utf-8",
    )
    assert audit_file(path)["findings"] == []


def test_large_unparametrized_and_skip_dirs(tmp_path: Path) -> None:
    test = tmp_path / "test_large.py"
    test.write_text("\n".join(f"def test_{i}(): pass" for i in range(6)) + "\n" * 401, encoding="utf-8")
    assert "DQ-W-LARGE-NO-PARAM" in {row["code"] for row in audit_file(test)["findings"]}
    skipped = tmp_path / "node_modules"
    skipped.mkdir()
    (skipped / "bad.test.js").write_text("setTimeout(done, 1000)", encoding="utf-8")
    assert audit_paths([tmp_path])["files_scanned"] == 1


def test_invalid_utf8_and_oversize_are_skipped(tmp_path: Path) -> None:
    (tmp_path / "bad.test.js").write_bytes(b"\xff")
    (tmp_path / "test_large.py").write_bytes(b"x" * 262145)
    assert len(audit_paths([tmp_path / "bad.test.js", tmp_path / "test_large.py"])["skipped_files"]) == 2


def test_guard_post_warns_only_p0_and_stop_reminder(tmp_path: Path, monkeypatch) -> None:
    path = tmp_path / "test_bad.py"
    path.write_text("import os\ndef test_x():\n env = os.environ.copy()\n", encoding="utf-8")
    request = {"event": "PostToolUse", "tool_args": {"file_path": str(path)}}
    result = evaluate(request)
    assert result["decision"] == "continue" and result["code"] == "TEST_QUALITY_WARNING"
    assert len(result["message"]) <= 500 and str(path) not in result["message"]
    assert evaluate({"event": "PostToolUse", "tool_args": {"file_path": str(tmp_path / "note.py")}})["decision"] == "allow"
    monkeypatch.delenv("DEV_QUALITY_VERIFY_REMINDER", raising=False)
    assert evaluate({"event": "Stop"})["decision"] == "allow"
    assert evaluate({"event": "Stop", "verify_reminder": True})["code"] == "VERIFY_BEFORE_COMPLETION_REMINDER"
    monkeypatch.setenv("DEV_QUALITY_VERIFY_REMINDER", "1")
    assert evaluate({"event": "Stop"})["decision"] == "continue"


@pytest.mark.parametrize("event", ["SessionStart", "PreToolUse"])
def test_guard_allows_early_events(event: str) -> None:
    assert evaluate({"event": event}) == {"decision": "allow"}


def test_guard_fails_open() -> None:
    assert evaluate([])["code"] == "HOOK_FAIL_OPEN"
    result = run_cli("guard", stdin="{")
    assert result.returncode == 0 and json.loads(result.stdout)["code"] == "HOOK_FAIL_OPEN"


def test_cli_help_and_json_exit_codes(tmp_path: Path) -> None:
    for args in (("--help",), ("audit-tests", "--help")):
        result = run_cli(*args)
        assert result.returncode == 0 and "退出码" in result.stdout
    good = tmp_path / "test_good.py"
    good.write_text("assert True", encoding="utf-8")
    result = run_cli("audit-tests", str(good), "--json")
    assert result.returncode == 0 and json.loads(result.stdout)["status"] == "ok"
    result = run_cli("audit-tests", str(tmp_path / "missing"), "--json")
    assert result.returncode == 2 and json.loads(result.stdout)["error"]["code"] == "INPUT_ERROR"
    bad = tmp_path / "test_bad.py"
    bad.write_text("import subprocess\ndef test_x():\n subprocess.run(['pytest'])\n", encoding="utf-8")
    result = run_cli("audit-tests", str(bad), "--json")
    payload_err = json.loads(result.stdout)
    assert result.returncode == 3 and payload_err["error"]["code"] == "TEST_QUALITY_FINDINGS"
    assert payload_err["error"]["details"]["error_count"] == 1
    warn = tmp_path / "test_warn.py"
    warn.write_text("time.sleep(1)", encoding="utf-8")
    assert run_cli("audit-tests", str(warn)).returncode == 0
    assert run_cli("audit-tests", str(warn), "--strict").returncode == 3
    assert run_cli("audit-tests", "--unknown", "--json").returncode == 2


def test_module_entry_and_event_override() -> None:
    env = {"PYTHONUTF8": "1", "PYTHONPATH": str(ROOT)}
    result = subprocess.run(
        [sys.executable, "-S", "-m", "lib.cli", "guard", "--event", "Stop", "--json"],
        input="{}", text=True, capture_output=True, encoding="utf-8", env=env, cwd=ROOT, timeout=10,
    )
    assert result.returncode == 0 and json.loads(result.stdout) == {"decision": "allow"}
