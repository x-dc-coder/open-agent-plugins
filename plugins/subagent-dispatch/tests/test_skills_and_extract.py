from __future__ import annotations

import json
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
