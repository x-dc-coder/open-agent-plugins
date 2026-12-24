"""Contract tests for the unified diagram CLI, output lifecycle, and guard."""

from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

PLUGIN_ROOT = Path(__file__).resolve().parents[1]
if str(PLUGIN_ROOT) not in sys.path:
    sys.path.insert(0, str(PLUGIN_ROOT))

from lib import cli as core_cli  # noqa: E402
from lib import fonts as diagram_fonts  # noqa: E402
from lib import guard as diagram_guard  # noqa: E402
from lib import output as diagram_output  # noqa: E402

SCRIPTS_ROOT = PLUGIN_ROOT / "skills" / "diagram" / "scripts"
PNG_SIGNATURE = b"\x89PNG\r\n\x1a\n"
REAL_RENDER_ENABLED = os.environ.get("DIAGRAM_RUN_REAL_RENDER") == "1"


def _minimal_env(*, path: str = "", overrides: dict[str, str] | None = None) -> dict[str, str]:
    env: dict[str, str] = {}
    for key in (
        "SystemRoot", "ComSpec", "PATHEXT", "windir", "TEMP", "TMP", "USERPROFILE", "LOCALAPPDATA"
    ):
        value = os.environ.get(key)
        if value is not None:
            env[key] = value
    env["PATH"] = path
    env["PYTHONIOENCODING"] = "utf-8"
    if overrides:
        env.update(overrides)
    return env


def _dependency_path() -> str:
    directories = []
    for command in ("uv", "mmdc"):
        executable = shutil.which(command)
        if executable:
            directories.append(str(Path(executable).resolve().parent))
    return os.pathsep.join(dict.fromkeys(directories))


def _run_cli(helper_name: str, args: list[str], cwd: Path) -> subprocess.CompletedProcess[str]:
    helper_dir = SCRIPTS_ROOT / helper_name
    env = _minimal_env(path=_dependency_path(), overrides={"PYTHONPATH": str(helper_dir)})
    return subprocess.run(
        [sys.executable, "-m", "scripts.cli", *args],
        cwd=cwd,
        env=env,
        capture_output=True,
        text=True,
        encoding="utf-8",
        timeout=120,
    )


def _run_core(args: list[str], cwd: Path, stdin: str = "", env: dict[str, str] | None = None) -> subprocess.CompletedProcess[str]:
    overrides = {"PYTHONPATH": str(PLUGIN_ROOT), **(env or {})}
    process_env = _minimal_env(overrides=overrides)
    return subprocess.run(
        [sys.executable, "-m", "lib.cli", *args],
        cwd=cwd,
        input=stdin,
        env=process_env,
        capture_output=True,
        text=True,
        encoding="utf-8",
        timeout=30,
    )


def _run_guard_stdlib(request: dict) -> subprocess.CompletedProcess[str]:
    env = _minimal_env()
    return subprocess.run(
        [sys.executable, "-S", str(PLUGIN_ROOT / "lib" / "cli.py"), "guard", "--event", "PreToolUse", "--json"],
        cwd=PLUGIN_ROOT,
        input=json.dumps(request),
        env=env,
        capture_output=True,
        text=True,
        encoding="utf-8",
        timeout=30,
    )


def _json_stdout(result: subprocess.CompletedProcess[str]) -> dict:
    assert len(result.stdout.strip().splitlines()) == 1, result.stdout
    payload = json.loads(result.stdout)
    assert isinstance(payload, dict)
    return payload


def _request(event: str, **overrides: object) -> dict:
    request = {
        "schema_version": 1,
        "event": event,
        "tool_name": "",
        "tool_args": {},
        "file_path": "",
        "workspace_root": str(PLUGIN_ROOT.parent.parent),
    }
    request.update(overrides)
    return request


def test_default_output_path_follows_registered_tree(tmp_path: Path) -> None:
    plan = diagram_output.plan_output(
        "diagram-er", "er-diagram.png", cwd=tmp_path, timestamp="20261215-120000"
    )
    expected = (
        tmp_path.resolve() / "skills-output" / "drawing" / "20261215-120000"
        / "diagram-er" / "er-diagram.png"
    )
    assert plan.primary == expected
    assert plan.commit() == expected


def test_default_output_path_shares_process_timestamp(tmp_path: Path) -> None:
    diagram_output.reset_timestamp()
    try:
        er_plan = diagram_output.plan_output("diagram-er", "er-diagram.png", cwd=tmp_path)
        module_plan = diagram_output.plan_output("diagram-module", "module-diagram.png", cwd=tmp_path)
        timestamp = diagram_output.run_timestamp()
        assert er_plan.primary.parts[-3:] == (timestamp, "diagram-er", "er-diagram.png")
        assert module_plan.primary.parts[-3:] == (timestamp, "diagram-module", "module-diagram.png")
    finally:
        diagram_output.reset_timestamp()


def test_explicit_output_file_takes_priority(tmp_path: Path) -> None:
    explicit = tmp_path / "custom" / "my-er.png"
    plan = diagram_output.plan_output(
        "diagram-er", "er-diagram.png", explicit=str(explicit), cwd=tmp_path
    )
    assert plan.primary == explicit
    assert "skills-output" not in plan.primary.parts


def test_explicit_output_directory_appends_default_name(tmp_path: Path) -> None:
    target_dir = tmp_path / "out"
    plan = diagram_output.plan_output(
        "diagram-usecase", "usecase-diagram.png", explicit=str(target_dir), cwd=tmp_path
    )
    assert plan.primary == target_dir / "usecase-diagram.png"


def test_explicit_relative_output_resolves_against_cwd(tmp_path: Path) -> None:
    plan = diagram_output.plan_output(
        "diagram-module", "module-diagram.png", explicit="nested/output", cwd=tmp_path
    )
    assert plan.primary == tmp_path / "nested" / "output" / "module-diagram.png"


@pytest.mark.parametrize("diagram_type", ["", "../escape", "nested/type"])
def test_invalid_diagram_types_are_rejected(diagram_type: str, tmp_path: Path) -> None:
    with pytest.raises(ValueError):
        diagram_output.plan_output(diagram_type, "diagram.png", cwd=tmp_path)


def test_plugin_directory_outputs_are_rejected(tmp_path: Path) -> None:
    with pytest.raises(diagram_output.OutputError):
        diagram_output.plan_output("diagram-er", "er.png", explicit=str(PLUGIN_ROOT / "er.png"))
    with pytest.raises(diagram_output.OutputError):
        diagram_output.work_dir(cwd=PLUGIN_ROOT)


def test_atomic_write_bytes_and_text_replace_existing_files(tmp_path: Path) -> None:
    byte_target = tmp_path / "diagram.bin"
    text_target = tmp_path / "diagram.mmd"
    byte_target.write_bytes(b"old")
    text_target.write_text("old", encoding="utf-8")
    diagram_output.atomic_write_bytes(byte_target, b"new")
    diagram_output.atomic_write_text(text_target, "新内容")
    assert byte_target.read_bytes() == b"new"
    assert text_target.read_text(encoding="utf-8") == "新内容"
    assert not list(tmp_path.glob(".*.tmp"))


def test_atomic_write_failure_cleans_temporary_and_preserves_target(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    target = tmp_path / "diagram.png"
    target.write_bytes(b"old")

    def fail_replace(source: object, destination: object) -> None:
        raise OSError("simulated replace failure")

    monkeypatch.setattr(diagram_output.os, "replace", fail_replace)
    with pytest.raises(OSError, match="simulated"):
        diagram_output.atomic_write_bytes(target, b"new")
    assert target.read_bytes() == b"old"
    assert not list(tmp_path.glob(".*.tmp"))


def test_work_session_cleans_by_default_and_keep_work_retains(tmp_path: Path) -> None:
    timestamp = "20261215-120000"
    with diagram_output.work_session(tmp_path, timestamp) as directory:
        (directory / "render.mmd").write_text("flowchart TD", encoding="utf-8")
    assert not directory.exists()
    with diagram_output.work_session(tmp_path, timestamp, keep_work=True) as kept:
        (kept / "render.mmd").write_text("flowchart TD", encoding="utf-8")
    assert (kept / "render.mmd").is_file()


def test_font_lookup_honors_diagram_font_path_override(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    custom_font = tmp_path / "custom.ttf"
    custom_font.write_bytes(b"placeholder")
    monkeypatch.setenv("DIAGRAM_FONT_PATH", str(custom_font))
    assert diagram_fonts.candidate_font_paths()[0] == custom_font
    assert diagram_fonts.find_font_path() == custom_font


# Real mmdc rendering is opt-in so routine unit tests stay fast and host-independent.
@pytest.mark.skipif(
    not REAL_RENDER_ENABLED,
    reason="设置 DIAGRAM_RUN_REAL_RENDER=1 后运行真实 PNG 渲染回归",
)
def test_er_cli_generates_png_in_default_tree(tmp_path: Path) -> None:
    sql_file = tmp_path / "users.sql"
    sql_file.write_text("CREATE TABLE users (id INT PRIMARY KEY, name VARCHAR(50));\n", encoding="utf-8")
    result = _run_cli("diagram-er", ["--sql-file", str(sql_file), "--scale", "1", "--downsample"], tmp_path)
    assert result.returncode == 0, result.stderr
    outputs = list((tmp_path / "skills-output" / "drawing").glob("*/diagram-er/er-diagram.png"))
    assert len(outputs) == 1
    assert outputs[0].read_bytes().startswith(PNG_SIGNATURE)


@pytest.mark.skipif(
    not REAL_RENDER_ENABLED,
    reason="设置 DIAGRAM_RUN_REAL_RENDER=1 后运行真实 PNG 渲染回归",
)
def test_module_cli_generates_png_in_default_tree(tmp_path: Path) -> None:
    data_file = tmp_path / "module.json"
    data_file.write_text(json.dumps({"tree": {"name": "System", "children": [{"name": "Users"}]}}), encoding="utf-8")
    result = _run_cli("diagram-module", ["--json-file", str(data_file), "--scale", "4", "--downsample"], tmp_path)
    assert result.returncode == 0, result.stderr
    outputs = list((tmp_path / "skills-output" / "drawing").glob("*/diagram-module/module-diagram.png"))
    assert len(outputs) == 1
    assert outputs[0].read_bytes().startswith(PNG_SIGNATURE)


@pytest.mark.skipif(
    not REAL_RENDER_ENABLED,
    reason="设置 DIAGRAM_RUN_REAL_RENDER=1 后运行真实 PNG 渲染回归",
)
def test_usecase_cli_generates_png_in_default_tree(tmp_path: Path) -> None:
    data_file = tmp_path / "usecase.json"
    data_file.write_text(json.dumps({"actor": "User", "usecases": ["Login", "Logout", "Reset Password"]}), encoding="utf-8")
    result = _run_cli("diagram-usecase", ["--json-file", str(data_file), "--scale", "1", "--downsample"], tmp_path)
    assert result.returncode == 0, result.stderr
    outputs = list((tmp_path / "skills-output" / "drawing").glob("*/diagram-usecase/usecase-diagram.png"))
    assert len(outputs) == 1
    assert outputs[0].read_bytes().startswith(PNG_SIGNATURE)


@pytest.mark.parametrize("args", [[], ["er"], ["module"], ["sequence"], ["usecase"], ["env-check"], ["guard"]])
def test_help_exits_zero_and_lists_stable_exit_codes(args: list[str]) -> None:
    result = _run_core([*args, "--help"], PLUGIN_ROOT)
    assert result.returncode == 0, result.stderr
    assert "稳定退出码" in result.stdout


def test_json_mode_success_envelope(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    source = tmp_path / "input.mmd"
    source.write_text("sequenceDiagram\nA->>B: hello\n", encoding="utf-8")

    def fake_render(mmd_text, output_path, work_directory, bg="white", scale=2, fmt="png"):
        # Stub only the external renderer; argument parsing, lifecycle, and JSON stay real.
        Path(output_path).write_bytes(PNG_SIGNATURE)

    monkeypatch.setattr(core_cli, "_render_mmd", fake_render)
    monkeypatch.chdir(tmp_path)
    assert core_cli.main(["sequence", "--mmd-file", str(source), "--json"]) == 0
    payload = json.loads(capsys.readouterr().out)
    assert payload["status"] == "ok"
    assert payload["data"]["lifecycle"] == "final"
    assert Path(payload["data"]["output"]).read_bytes() == PNG_SIGNATURE


def test_json_mode_input_error_envelope(tmp_path: Path) -> None:
    result = _run_core(["er", "--json"], tmp_path)
    assert result.returncode == 2
    payload = _json_stdout(result)
    assert payload["status"] == "error"
    assert payload["data"] is None
    assert payload["error"]["code"] == "INPUT_ERROR"
    assert isinstance(payload["error"]["message"], str)
    assert payload["error"]["message"]


def test_validation_failure_exits_three(tmp_path: Path) -> None:
    source = tmp_path / "invalid.json"
    source.write_text("[]", encoding="utf-8")
    result = _run_core(["module", "--json-file", str(source), "--json"], tmp_path)
    assert result.returncode == 3
    payload = _json_stdout(result)
    assert payload["status"] == "error"
    assert payload["data"] is None
    assert payload["error"]["code"] == "VALIDATION_FAILED"
    assert isinstance(payload["error"]["message"], str)
    assert payload["error"]["message"]


def test_missing_mmdc_exits_five_with_install_hint(tmp_path: Path) -> None:
    source = tmp_path / "input.mmd"
    source.write_text("sequenceDiagram\nA->>B: hello\n", encoding="utf-8")
    result = _run_core(
        ["sequence", "--mmd-file", str(source), "--json"],
        tmp_path,
        env={"PATH": str(tmp_path / "empty-bin")},
    )
    assert result.returncode == 5
    payload = _json_stdout(result)
    assert payload["status"] == "error"
    assert payload["data"] is None
    assert payload["error"]["code"] == "DEPENDENCY_ERROR"
    assert "mmdc" in payload["error"]["message"]
    assert "npm install -g @mermaid-js/mermaid-cli" in payload["error"]["message"]


def test_env_check_uses_single_dependency_list(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    available = {"uv", "mmdc"}
    monkeypatch.setattr(core_cli.shutil, "which", lambda command: command if command in available else None)
    assert core_cli.main(["env-check", "--json"]) == 0
    payload = json.loads(capsys.readouterr().out)
    assert payload == {
        "status": "ok",
        "data": {"ok": True, "required_bins": ["uv", "mmdc"], "missing": []},
    }


@pytest.mark.parametrize("missing", [["mmdc"], ["uv", "mmdc"]])
def test_env_check_json_error_envelope(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str], missing: list[str]
) -> None:
    available = {"uv", "mmdc"} - set(missing)
    monkeypatch.setattr(core_cli.shutil, "which", lambda command: command if command in available else None)
    assert core_cli.main(["env-check", "--json"]) == 5
    payload = json.loads(capsys.readouterr().out)
    assert payload == {
        "status": "error",
        "data": {
            "ok": False,
            "required_bins": ["uv", "mmdc"],
            "missing": missing,
        },
        "error": {
            "code": "DEPENDENCY_MISSING",
            "message": "缺少外部依赖: " + ", ".join(missing),
        },
    }


def test_sequence_mermaid_conversion_companion_and_work_cleanup(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    sequence_data = {
        "title": "Login Sequence",
        "participants": [{"name": "User", "type": "actor"}, {"name": "DB", "type": "database"}],
        "messages": [{"from": "User", "to": "DB", "text": "SELECT user", "dashed": True}],
    }
    mermaid = core_cli._json_to_mermaid(sequence_data)
    assert "sequenceDiagram" in mermaid
    assert "actor User" in mermaid
    assert "title: Login Sequence" in mermaid
    source = tmp_path / "sequence.json"
    source.write_text(json.dumps(sequence_data), encoding="utf-8")

    def fake_render(mmd_text, output_path, work_directory, bg="white", scale=2, fmt="png"):
        Path(output_path).write_bytes(PNG_SIGNATURE + b"fake")
        (Path(work_directory) / "marker.txt").write_text("work", encoding="utf-8")

    monkeypatch.setattr(core_cli, "_render_mmd", fake_render)
    monkeypatch.chdir(tmp_path)
    assert core_cli.main(["sequence", "--json-file", str(source), "--json"]) == 0
    outputs = list((tmp_path / "skills-output" / "drawing").glob("*/diagram-sequence/sequence-diagram.png"))
    assert len(outputs) == 1
    assert outputs[0].read_bytes().startswith(PNG_SIGNATURE)
    assert outputs[0].with_suffix(".mmd").is_file()
    timestamp_dir = outputs[0].parents[2]
    assert not (timestamp_dir / ".work").exists()


def test_sequence_keep_work_retains_render_files(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    source = tmp_path / "sequence.json"
    source.write_text(json.dumps({"participants": [], "messages": []}), encoding="utf-8")

    def fake_render(mmd_text, output_path, work_directory, bg="white", scale=2, fmt="png"):
        Path(output_path).write_bytes(PNG_SIGNATURE)
        (Path(work_directory) / "render-source.mmd").write_text(mmd_text, encoding="utf-8")

    monkeypatch.setattr(core_cli, "_render_mmd", fake_render)
    monkeypatch.chdir(tmp_path)
    assert core_cli.main(["sequence", "--json-file", str(source), "--keep-work"]) == 0
    work_dirs = list((tmp_path / "skills-output" / "drawing").glob("*/.work"))
    assert len(work_dirs) == 1
    assert (work_dirs[0] / "render-source.mmd").is_file()


@pytest.mark.parametrize(
    ("event", "payload", "decision", "code"),
    [
        ("PreToolUse", _request("PreToolUse", tool_name="write_file", file_path="docs/assets/logo.png"), "allow", "WRITE_TARGET_ALLOWED"),
        ("PreToolUse", _request("PreToolUse", tool_name="write_file", file_path="diagrams/out.mmd"), "deny", "DIAGRAM_OUTPUT_UNSAFE"),
        ("PreToolUse", _request("PreToolUse", tool_name="write_file", file_path="diagrams/out.mmd", tool_args={"safe_path": "custom/out.mmd"}), "allow", "WRITE_TARGET_ALLOWED"),
        ("PreToolUse", _request("PreToolUse", tool_name="run_command", tool_args={"command": "mmdc -i in.mmd -o custom/out.png"}), "allow", "COMMAND_ALLOWED"),
        ("PreToolUse", _request("PreToolUse", tool_name="run_command", tool_args={"command": "mmdc -i in.mmd -o diagrams/out.png"}), "allow", "COMMAND_ALLOWED"),
        ("PreToolUse", _request("PreToolUse", tool_name="run_command", tool_args={"command": "mmdc -i in.mmd > diagrams/out.png"}), "deny", "DIAGRAM_OUTPUT_UNSAFE"),
        ("PreToolUse", _request("PreToolUse", tool_name="write_file", file_path="plugins/diagram-drawing/out.mmd"), "deny", "PLUGIN_OUTPUT_FORBIDDEN"),
        ("PostToolUse", _request("PostToolUse", file_path="diagram.mmd", tool_args={"content": "flowchart TD\nA-->B"}), "allow", "DIAGRAM_SYNTAX_OK"),
        ("PostToolUse", _request("PostToolUse", file_path="diagram.mmd", tool_args={"content": "broken"}), "continue", "DIAGRAM_SYNTAX_INVALID"),
        ("Stop", _request("Stop", tool_args={"incomplete": True}), "continue", "COMPLETION_REQUIRED"),
        ("Stop", _request("Stop", tool_args={"check_requested": True}), "continue", "COMPLETION_REQUIRED"),
        ("Stop", _request("Stop"), "allow", "STOP_ALLOWED"),
    ],
)
def test_guard_event_policies(event: str, payload: dict, decision: str, code: str) -> None:
    result = diagram_guard.evaluate_policy(payload)
    assert result["decision"] == decision
    assert result["code"] == code


@pytest.mark.parametrize(
    ("missing", "decision", "code"),
    [
        ([], "allow", "ENV_OK"),
        (["mmdc"], "continue", "ENV_MISSING"),
        (["uv", "mmdc"], "continue", "ENV_MISSING"),
    ],
)
def test_session_start_reports_injected_dependency_state(
    monkeypatch: pytest.MonkeyPatch, missing: list[str], decision: str, code: str
) -> None:
    monkeypatch.setattr(
        diagram_guard.shutil,
        "which",
        lambda command: None if command in missing else command,
    )
    result = diagram_guard.evaluate_policy(_request("SessionStart"))
    assert result["decision"] == decision
    assert result["code"] == code


@pytest.mark.parametrize(
    ("command", "decision", "code"),
    [
        ("mmdc -i in.mmd -o custom/a.png > diagrams/b.png", "deny", "DIAGRAM_OUTPUT_UNSAFE"),
        ('mmdc -i in.mmd -o "custom/a b.png"', "allow", "COMMAND_ALLOWED"),
        ("mmdc -i in.mmd -o 'custom/a b.png'", "allow", "COMMAND_ALLOWED"),
        ('mmdc -i in.mmd -o custom/a.png > "diagrams/a b.png"', "deny", "DIAGRAM_OUTPUT_UNSAFE"),
        ("mmdc -i in.mmd -o custom/a.png > 'diagrams/a b.png'", "deny", "DIAGRAM_OUTPUT_UNSAFE"),
        ('mmdc -i in.mmd > "skills-output/drawing/a b.png"', "allow", "COMMAND_ALLOWED"),
    ],
)
def test_guard_checks_each_command_output_independently(
    command: str, decision: str, code: str
) -> None:
    result = diagram_guard.evaluate_policy(_request(
        "PreToolUse", tool_name="run_command", tool_args={"command": command}
    ))
    assert result["decision"] == decision
    assert result["code"] == code


@pytest.mark.parametrize(
    "personal",
    [
        "/".join(["", "us" + "ers", "someone", "notes.txt"]),
        "/".join(["", "Us" + "ers", "someone", "notes.txt"]),
        "/".join(["", "ro" + "ot", "notes.txt"]),
    ],
)
def test_guard_blocks_macos_root_and_plugin_command_personal_paths(personal: str) -> None:
    result = diagram_guard.evaluate_policy(_request(
        "PreToolUse",
        tool_name="run_command",
        tool_args={"command": f"mmdc -i in.mmd -o plugins/diagram-drawing/lib/out.mmd --notes {personal}"},
    ))
    assert result["decision"] == "deny"
    assert result["code"] == "PERSONAL_PATH_DETECTED"
    assert personal not in result["message"]

    write_result = diagram_guard.evaluate_policy(_request(
        "PreToolUse",
        tool_name="write_file",
        file_path="skills-output/drawing/example.mmd",
        tool_args={"content": f"flowchart TD\nA-->B\n% {personal}\n"},
    ))
    assert write_result["decision"] == "deny"
    assert write_result["code"] == "PERSONAL_PATH_DETECTED"


def test_guard_blocks_runtime_secret_and_personal_path_without_leaking() -> None:
    secret = "".join(["s", "k", "-", *("test1234567890abcdef")])
    personal = "/".join(["", "ho" + "me", "someone", "notes.txt"])
    token_keyword = "".join(["to", "ken"])
    secret_result = diagram_guard.evaluate_policy(_request(
        "PreToolUse", tool_name="write_file", file_path="safe.mmd", tool_args={"content": f"{token_keyword} = '{secret}'"}
    ))
    assert secret_result["decision"] == "deny"
    assert secret not in secret_result["message"]
    path_result = diagram_guard.evaluate_policy(_request(
        "PreToolUse", tool_name="write_file", file_path="safe.mmd", tool_args={"content": personal}
    ))
    assert path_result["decision"] == "deny"


def test_guard_hot_path_runs_under_python_no_site_packages() -> None:
    legal = _run_guard_stdlib(_request(
        "PreToolUse",
        tool_name="write_file",
        file_path=str(PLUGIN_ROOT.parent.parent / "skills-output/drawing/example.mmd"),
        tool_args={"content": "flowchart TD\nA-->B\n"},
    ))
    assert legal.returncode == 0, legal.stderr
    assert legal.stderr == ""
    assert _json_stdout(legal)["data"]["decision"] == "allow"

    secret = "".join(["s", "k", "-", "test1234567890abcdef"])
    token_keyword = "".join(["to", "ken"])
    blocked = _run_guard_stdlib(_request(
        "PreToolUse",
        tool_name="write_file",
        file_path=str(PLUGIN_ROOT.parent.parent / "skills-output/drawing/example.mmd"),
        tool_args={"content": f"{token_keyword} = '{secret}'\nflowchart TD\nA-->B\n"},
    ))
    assert blocked.returncode == 0, blocked.stderr
    assert blocked.stderr == ""
    assert _json_stdout(blocked)["data"]["decision"] == "deny"
    assert _json_stdout(blocked)["data"]["code"] == "SECRET_DETECTED"
    assert secret not in blocked.stdout


def test_guard_personal_path_scope_allows_host_artifact_and_home_workspace() -> None:
    workspace_root = Path.home() / "business-workspace"
    artifact = Path.home() / "ArtifactDir" / "task.md"
    tilde_note = "".join(["任务记录：~", "/notes/task.md\n"])
    ordinary = diagram_guard.evaluate_policy(_request(
        "PreToolUse",
        tool_name="write_file",
        workspace_root=str(Path.home()),
        file_path=str(artifact),
        tool_args={"content": tilde_note},
    ))
    assert ordinary["decision"] == "allow"
    assert ordinary["code"] == "WRITE_TARGET_ALLOWED"

    diagram = workspace_root / "skills-output/drawing/20261219-120000/diagram-sequence/a.mmd"
    legal = diagram_guard.evaluate_policy(_request(
        "PreToolUse",
        tool_name="write_file",
        workspace_root=str(workspace_root),
        file_path=str(diagram),
        tool_args={"content": "sequenceDiagram\nA->>B: hello\n"},
    ))
    assert legal["decision"] == "allow"
    assert legal["code"] == "WRITE_TARGET_ALLOWED"


@pytest.mark.parametrize("scope", ["diagram", "plugin"])
def test_guard_personal_path_scope_still_denies_in_scope_content(scope: str) -> None:
    if scope == "diagram":
        target = str(Path.home() / "project/skills-output/drawing/example.mmd")
    else:
        target = str(PLUGIN_ROOT / "lib/example.py")
    personal = "/".join(["", "ho" + "me", "someone", "notes.txt"])
    result = diagram_guard.evaluate_policy(_request(
        "PreToolUse",
        tool_name="write_file",
        workspace_root=str(Path.home()),
        file_path=target,
        tool_args={"content": f"{personal}\nflowchart TD\nA-->B\n"},
    ))
    assert result["decision"] == "deny"
    assert result["code"] == "PERSONAL_PATH_DETECTED"


@pytest.mark.parametrize("scope", ["diagram", "plugin"])
def test_guard_still_denies_wsl_unc_targets_in_scope(scope: str) -> None:
    wsl_prefix = "/" + "/wsl.localhost/"
    if scope == "diagram":
        target = wsl_prefix + "Ubuntu/project/skills-output/drawing/example.mmd"
    else:
        target = wsl_prefix + "Ubuntu/repo/plugins/diagram-drawing/lib/example.py"
    result = diagram_guard.evaluate_policy(_request(
        "PreToolUse",
        tool_name="write_file",
        file_path=target,
        tool_args={"content": "flowchart TD\nA-->B\n"},
    ))
    assert result["decision"] == "deny"
    assert result["code"] == "PERSONAL_PATH_DETECTED"


def test_guard_unrelated_command_ignores_personal_path_text() -> None:
    personal = "/".join(["", "ho" + "me", "someone", "notes.txt"])
    result = diagram_guard.evaluate_policy(_request(
        "PreToolUse",
        tool_name="run_command",
        workspace_root=str(Path.home()),
        tool_args={"command": f"cat {personal}"},
    ))
    assert result["decision"] == "allow"


def test_guard_cli_emits_one_envelope_and_policy_deny_exits_zero() -> None:
    request = _request("PreToolUse", tool_name="write_file", file_path="diagrams/out.mmd")
    result = _run_core(["guard", "--event", "PreToolUse", "--json"], PLUGIN_ROOT, json.dumps(request))
    # Policy evaluation succeeded (deny is encoded in the envelope so runner.mjs
    # forwards it instead of treating a nonzero exit as a crashed CLI).
    assert result.returncode == 0
    payload = _json_stdout(result)
    assert payload["status"] == "ok"
    assert payload["data"]["decision"] == "deny"


def test_guard_allows_editing_plugin_source_but_blocks_plugin_artifacts() -> None:
    src_edit = diagram_guard.evaluate_policy(_request(
        "PreToolUse", tool_name="edit_file", file_path="plugins/diagram-drawing/tests/test_hooks.mjs"
    ))
    assert src_edit["decision"] == "allow"
    artifact_write = diagram_guard.evaluate_policy(_request(
        "PreToolUse", tool_name="write_file", file_path="plugins/diagram-drawing/out.mmd"
    ))
    assert artifact_write["decision"] == "deny"
    assert artifact_write["code"] == "PLUGIN_OUTPUT_FORBIDDEN"
    work_write = diagram_guard.evaluate_policy(_request(
        "PreToolUse", tool_name="write_file", file_path="plugins/diagram-drawing/.work/tmp.txt"
    ))
    assert work_write["decision"] == "deny"
    assert work_write["code"] == "PLUGIN_OUTPUT_FORBIDDEN"


def test_guard_cli_malformed_json_is_input_error() -> None:
    result = _run_core(["guard", "--event", "Stop", "--json"], PLUGIN_ROOT, "{broken")
    assert result.returncode == 2
    assert _json_stdout(result)["data"]["code"] == "INVALID_GUARD_REQUEST"


def test_guard_cold_start_does_not_load_rendering_dependencies() -> None:
    request = json.dumps(_request("Stop"))
    code = (
        "import json,sys; from lib.cli import main; "
        f"rc=main(['guard','--event','Stop','--json']); "
        "print(json.dumps([name for name in ('PIL','sqlglot') if name in sys.modules]), file=sys.stderr); "
        "raise SystemExit(rc)"
    )
    result = subprocess.run(
        [sys.executable, "-c", code],
        cwd=PLUGIN_ROOT,
        input=request,
        capture_output=True,
        text=True,
        encoding="utf-8",
        timeout=30,
    )
    assert result.returncode == 0, result.stderr
    assert _json_stdout(result)["data"]["decision"] == "allow"
    assert json.loads(result.stderr.strip()) == []
