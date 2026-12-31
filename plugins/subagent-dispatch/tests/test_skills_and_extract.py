from __future__ import annotations

import json
import os
import subprocess
import sys
from pathlib import Path

import pytest

from lib.extract import ExtractError, extract
from lib.skills import SkillError, discover_skill_files, list_skills, merge_skills_into_prompt, resolve_skills, validate_skill


def make_skill(root: Path, name: str, text: str | None = None) -> Path:
    path = root / name / "SKILL.md"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text if text is not None else f"---\nname: {name}\ndescription: fixture\n---\n# {name}\nBody\n", encoding="utf-8")
    return path


def test_skill_pool_discovery_and_explicit_plugin_resolution(tmp_path):
    cwd = tmp_path / "project"
    home = tmp_path / "home"
    make_skill(cwd / ".grok" / "skills", "local")
    plugin = home / ".claude" / "plugins" / "market" / "demo-plugin"
    make_skill(plugin / "skills", "remote")
    (plugin / "plugin.json").write_text('{"name":"demo-plugin"}', encoding="utf-8")
    bundled = make_skill(home / ".grok" / "bundled" / "skills", "bundled")
    files = discover_skill_files(cwd, home_dir=home)
    assert len(files) == 3 and bundled in files
    skill = resolve_skills(["demo-plugin/remote"], cwd, home_dir=home)[0]
    assert skill.path.parent.name == "remote"
    assert {row["name"] for row in list_skills(cwd)} >= {"local"}
    explicit = resolve_skills([str(plugin / "skills" / "remote" / "SKILL.md")], cwd, home_dir=home)[0]
    assert explicit.path == skill.path
    directory_skill = resolve_skills([str(plugin / "skills" / "remote")], cwd, home_dir=home)[0]
    assert directory_skill.name == "remote"


def test_project_plugin_skill_discovery_and_cli_listing(tmp_path):
    cwd = tmp_path / "project"
    home = tmp_path / "home"
    agents_skill = make_skill(cwd / ".agents" / "plugins" / "sample-plugin" / "skills", "alpha-skill")
    claude_skill = make_skill(cwd / ".claude" / "plugins" / "demo" / "skills", "claude-only")
    files = {path.resolve() for path in discover_skill_files(cwd, home_dir=home)}
    assert {agents_skill.resolve(), claude_skill.resolve()} <= files
    rows = {row["path"] for row in list_skills(cwd)}
    assert {str(agents_skill.resolve()), str(claude_skill.resolve())} <= rows

    cli = Path(__file__).resolve().parents[1] / "lib" / "cli.py"
    result = subprocess.run(
        [sys.executable, "-S", str(cli), "run", "--list-skills", "--cwd", str(cwd), "--json"],
        capture_output=True, text=True, encoding="utf-8", timeout=30,
    )
    assert result.returncode == 0, result.stdout + result.stderr
    listed = {row["path"] for row in json.loads(result.stdout)["data"]["skills"]}
    assert str(agents_skill.resolve()) in listed and str(claude_skill.resolve()) in listed


def test_project_plugin_skill_bare_and_qualified_resolution(tmp_path):
    cwd = tmp_path / "project"
    home = tmp_path / "home"
    plugin_skill = make_skill(cwd / ".agents" / "plugins" / "sample-plugin" / "skills", "alpha-skill")
    bare = resolve_skills(["alpha-skill"], cwd, home_dir=home)
    qualified = resolve_skills(["sample-plugin/alpha-skill"], cwd, home_dir=home)
    assert [skill.path for skill in bare] == [plugin_skill.resolve()]
    assert [skill.path for skill in qualified] == [plugin_skill.resolve()]


def test_project_plugin_skill_bare_name_ambiguity_and_qualified_override(tmp_path):
    cwd = tmp_path / "project"
    home = tmp_path / "home"
    direct_skill = make_skill(cwd / ".agents" / "skills", "alpha-skill")
    plugin_skill = make_skill(cwd / ".agents" / "plugins" / "sample-plugin" / "skills", "alpha-skill")
    with pytest.raises(SkillError, match="歧义"):
        resolve_skills(["alpha-skill"], cwd, home_dir=home)
    resolved = resolve_skills(["sample-plugin/alpha-skill"], cwd, home_dir=home)
    assert [skill.path for skill in resolved] == [plugin_skill.resolve()]
    explicit = resolve_skills([str(direct_skill)], cwd, home_dir=home)
    assert [skill.path for skill in explicit] == [direct_skill.resolve()]


@pytest.mark.skipif(os.name != "nt", reason="Windows 反斜杠显式路径仅在 Windows 上有意义")
def test_windows_backslash_explicit_skill_path_resolution(tmp_path):
    cwd = tmp_path / "project"
    home = tmp_path / "home"
    skill_path = make_skill(cwd / ".agents" / "plugins" / "sample-plugin" / "skills", "alpha-skill")
    spec = str(skill_path).replace("/", "\\")
    resolved = resolve_skills([spec], cwd, home_dir=home)
    assert [skill.path for skill in resolved] == [skill_path.resolve()]


def test_cli_repeated_skill_flag_parses_in_order():
    from lib.cli import build_parser
    args = build_parser().parse_args(["run", "--model", "m", "--mode", "A1", "--slug", "s", "--skill", "a", "--skill", "b"])
    assert args.skill == ["a", "b"]
    assert args.no_skill is False


def test_merge_skills_in_passed_order_and_deduplicate_by_path(tmp_path):
    cwd = tmp_path / "project"
    make_skill(cwd / ".grok" / "skills", "alpha", "---\nname: alpha\ndescription: fixture\n---\n# ALPHA_BODY\n")
    make_skill(cwd / ".grok" / "skills", "beta", "---\nname: beta\ndescription: fixture\n---\n# BETA_BODY\n")
    skills = resolve_skills(["alpha", "beta"], cwd)
    assert [skill.name for skill in skills] == ["alpha", "beta"]
    destination = tmp_path / "out" / ".work" / "task.merged.prompt.md"
    merge_skills_into_prompt("TASK", skills, destination)
    text = destination.read_text(encoding="utf-8")
    assert text.index("# ALPHA_BODY") < text.index("# BETA_BODY")
    assert text.count("Skill: alpha") == 1 and text.count("Skill: beta") == 1


def test_resolve_skills_dedupes_same_path_across_spellings(tmp_path):
    cwd = tmp_path / "project"
    home = tmp_path / "home"
    beta = make_skill(cwd / ".agents" / "plugins" / "sample-plugin" / "skills", "beta")
    specs = ["sample-plugin/beta", str(beta), str(beta.parent), "beta", "sample-plugin/beta"]
    skills = resolve_skills(specs, cwd, home_dir=home)
    assert [skill.path for skill in skills] == [beta.resolve()]
    destination = tmp_path / "out" / ".work" / "task.merged.prompt.md"
    merge_skills_into_prompt("TASK", skills, destination)
    assert destination.read_text(encoding="utf-8").count("Skill: beta") == 1


def test_cli_run_rejects_skill_and_no_skill_together(tmp_path):
    cli = Path(__file__).resolve().parents[1] / "lib" / "cli.py"
    env = {
        **os.environ,
        "HOME": str(tmp_path / "empty-home"),
        "USERPROFILE": str(tmp_path / "empty-home"),
        "SUBAGENT_DISPATCH_CONFIG": str(tmp_path / "missing-config.toml"),
    }
    result = subprocess.run(
        [sys.executable, "-S", str(cli), "run", "--model", "fake", "--mode", "A1", "--slug", "x",
         "--dir", str(tmp_path), "--skill", "x", "--no-skill", "--prompt-text", "hi"],
        env=env, capture_output=True, text=True, encoding="utf-8", timeout=30,
    )
    assert result.returncode == 2
    assert "--skill 与 --no-skill" in result.stderr


def test_skill_ambiguity_and_strong_validation(tmp_path):
    home = tmp_path / "home"
    make_skill(tmp_path / ".agents" / "skills", "same")
    make_skill(home / ".cursor" / "skills", "same")
    with pytest.raises(SkillError, match="歧义"):
        resolve_skills(["same"], tmp_path, home_dir=home)
    with pytest.raises(SkillError, match="未找到"):
        resolve_skills(["missing"], tmp_path, home_dir=home)
    for index, text in enumerate(("", "body", "---\ndescription: no-name\n---\nbody", "---\nname: \n---\nbody")):
        path = tmp_path / f"bad{index}" / "SKILL.md"
        path.parent.mkdir()
        path.write_text(text, encoding="utf-8")
        with pytest.raises(SkillError):
            validate_skill(path)
    bad_leaf = tmp_path / "OTHER.md"
    bad_leaf.write_text("---\nname: x\n---\n", encoding="utf-8")
    with pytest.raises(SkillError, match="SKILL.md"):
        validate_skill(bad_leaf)


def test_atomic_write_retries_windows_replace_lock(tmp_path, monkeypatch):
    from lib import skills as skills_module
    target = tmp_path / "status.json"
    original = skills_module.os.replace
    calls = []

    def flaky_replace(source, destination):
        calls.append(1)
        if len(calls) == 1:
            raise PermissionError("reader lock")
        return original(source, destination)

    monkeypatch.setattr(skills_module.os, "replace", flaky_replace)
    skills_module.atomic_write_text(target, "complete")
    assert target.read_text(encoding="utf-8") == "complete" and len(calls) == 2


def test_merge_skills_atomic_output(tmp_path):
    skill_path = make_skill(tmp_path / ".grok" / "skills", "demo")
    skills = resolve_skills(["demo"], tmp_path)
    destination = tmp_path / "out" / ".work" / "task.merged.prompt.md"
    merge_skills_into_prompt("TASK", skills, destination)
    text = destination.read_text(encoding="utf-8")
    assert "TASK" in text and "Skill: demo" in text and str(skill_path) in text and "Body" in text
    merge_skills_into_prompt("TASK2", skills, destination)
    assert "TASK2" in destination.read_text(encoding="utf-8")
    assert list(destination.parent.glob("*.tmp")) == []


@pytest.mark.parametrize("carrier,events", [
    ("grok", [{"type": "system", "subtype": "init", "session_id": "g1", "model": "gm"}, {"type": "assistant", "message": {"role": "assistant", "content": [{"type": "text", "text": "partial"}]}}, {"type": "result", "subtype": "success", "result": "GROK_RESULT", "duration_ms": 1200}]),
    ("claude", [{"type": "system", "subtype": "init", "session_id": "c1", "model": "cm"}, {"type": "assistant", "message": {"role": "assistant", "content": [{"type": "text", "text": "partial"}]}}, {"type": "result", "subtype": "success", "result": "CLAUDE_RESULT", "num_turns": 2, "duration_ms": 1500}]),
    ("step", [{"type": "session", "id": "s1"}, {"type": "message_end", "message": {"role": "assistant", "content": [{"type": "text", "text": "STEP_RESULT"}]}}, {"type": "agent_end", "status": "completed"}]),
])
def test_cross_carrier_extract(tmp_path, carrier, events):
    jsonl = tmp_path / f"{carrier}.jsonl"
    jsonl.write_text("\n".join(json.dumps(event) for event in events) + "\n", encoding="utf-8")
    (tmp_path / f"{carrier}.jsonl.status.json").write_text(json.dumps({"carrier": carrier, "exit_code": 0}), encoding="utf-8")
    result = extract(directory=tmp_path, slug=carrier)
    text = Path(result["result_path"]).read_text(encoding="utf-8")
    assert f"Carrier: {carrier}" in text and "- DurationSec:" in text and "- NumTurns:" in text
    assert "RESULT" in text


def test_extract_missing_and_fallback(tmp_path):
    with pytest.raises(ExtractError) as error:
        extract(directory=tmp_path, slug="missing")
    assert error.value.code == 2
    jsonl = tmp_path / "partial.jsonl"
    jsonl.write_text(json.dumps({"type": "assistant", "message": {"role": "assistant", "content": [{"type": "text", "text": "LAST_ASSISTANT"}]}}) + "\n", encoding="utf-8")
    result = extract(jsonl, out=tmp_path / "custom.md")
    assert result["state"] == "INCOMPLETE_ASSISTANT_FALLBACK"
    assert "LAST_ASSISTANT" in (tmp_path / "custom.md").read_text(encoding="utf-8")
    empty = tmp_path / "empty.jsonl"
    empty.write_text('{"type":"system"}\n', encoding="utf-8")
    with pytest.raises(ExtractError) as error:
        extract(empty)
    assert error.value.code == 3
