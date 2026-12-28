"""Discover, validate, resolve, and merge SKILL.md prompt fragments."""

from __future__ import annotations

import os
import re
import tempfile
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Iterable

MAX_SKILL_BYTES = 1024 * 1024
_FRONTMATTER = re.compile(r"\A---\r?\n(.*?)\r?\n---(?:\r?\n|\Z)", re.S)
_NAME = re.compile(r"(?m)^name\s*:\s*[^\s#][^\n]*$")


class SkillError(ValueError):
    """A skill specification is missing, ambiguous, or malformed (exit 2)."""


@dataclass(frozen=True)
class ResolvedSkill:
    name: str
    path: Path
    text: str


def discover_skill_files(cwd: str | Path, *, extra_roots: Iterable[str | Path] = (), home_dir: str | Path | None = None) -> list[Path]:
    cwd_path = Path(cwd)
    home = Path(home_dir).expanduser() if home_dir is not None else Path.home()
    roots = [cwd_path / host / "skills" for host in (".grok", ".agents", ".claude", ".cursor")]
    roots += [home / host / "skills" for host in (".grok", ".agents", ".claude", ".cursor")]
    roots.append(home / ".grok" / "bundled" / "skills")
    roots.extend(Path(root).expanduser() for root in extra_roots)
    for plugin_parent in (home / ".grok" / "installed-plugins", home / ".grok" / "plugins", home / ".claude" / "plugins"):
        if plugin_parent.is_dir():
            roots.extend(manifest.parent / "skills" for manifest in plugin_parent.rglob("plugin.json"))
    for host in (".agents", ".claude"):
        project_plugins = cwd_path / host / "plugins"
        if project_plugins.is_dir():
            roots.extend(entry / "skills" for entry in project_plugins.iterdir() if entry.is_dir())
    found: dict[str, Path] = {}
    for root in roots:
        candidate = root / "SKILL.md" if root.name == "SKILL.md" else None
        paths = [candidate] if candidate else sorted(root.rglob("SKILL.md")) if root.is_dir() else []
        for path in paths:
            if path.is_file():
                found.setdefault(str(path.resolve()), path.resolve())
    return sorted(found.values(), key=lambda path: str(path).casefold())


def validate_skill(path: str | Path) -> ResolvedSkill:
    source = Path(path).expanduser()
    if source.is_dir():
        source = source / "SKILL.md"
    if source.name != "SKILL.md":
        raise SkillError(f"技能文件必须名为 SKILL.md: {source}")
    try:
        raw = source.read_bytes()
    except OSError as exc:
        raise SkillError(f"技能不存在或无法读取: {source}") from exc
    if not raw.strip():
        raise SkillError(f"技能文件为空: {source}")
    if len(raw) > MAX_SKILL_BYTES:
        raise SkillError(f"技能文件超过 1MiB: {source}")
    try:
        text = raw.decode("utf-8")
    except UnicodeError as exc:
        raise SkillError(f"技能文件必须是 UTF-8: {source}") from exc
    match = _FRONTMATTER.match(text)
    if not match or not _NAME.search(match.group(1)):
        raise SkillError(f"技能必须以含非空 name: 的 YAML frontmatter 开头: {source}")
    name_match = _NAME.search(match.group(1))
    return ResolvedSkill(name_match.group(0).split(":", 1)[1].strip().strip("\"'"), source.resolve(), text)


def resolve_skills(specs: Iterable[str], cwd: str | Path, *, extra_roots: Iterable[str | Path] = (), home_dir: str | Path | None = None) -> list[ResolvedSkill]:
    pool = discover_skill_files(cwd, extra_roots=extra_roots, home_dir=home_dir)
    results: dict[str, ResolvedSkill] = {}
    for spec in specs:
        spec = spec.strip()
        if not spec:
            continue
        expanded = Path(spec).expanduser()
        plugin_spec = "/" in spec and "\\" not in spec and not spec.startswith((".", "~")) and not Path(spec).is_absolute() and not (Path(cwd) / spec).exists()
        explicit = (any(sep in spec for sep in ("/", "\\")) and not plugin_spec) or spec.startswith((".", "~"))
        if explicit:
            candidate = expanded if expanded.is_absolute() else Path(cwd) / expanded
            resolved = validate_skill(candidate)
        else:
            matches = [path for path in pool if path.parent.name == spec]
            if "/" in spec:
                plugin, skill_name = spec.split("/", 1)
                matches = [path for path in pool if path.parent.name == skill_name and any(parent.name == plugin or path.parent.parent.parent.name == plugin for parent in path.parents)]
            physical = {str(path): path for path in matches}
            if len(physical) > 1:
                raise SkillError(f"技能名存在歧义，请改用显式路径: {spec}")
            if not physical:
                raise SkillError(f"技能池中未找到技能: {spec}")
            resolved = validate_skill(next(iter(physical.values())))
        results[str(resolved.path)] = resolved
    return list(results.values())


def list_skills(cwd: str | Path) -> list[dict[str, str]]:
    rows = []
    for path in discover_skill_files(cwd):
        try:
            skill = validate_skill(path)
            rows.append({"name": skill.name, "path": str(skill.path)})
        except SkillError:
            continue
    return rows


def atomic_write_text(destination: str | Path, text: str) -> Path:
    target = Path(destination)
    target.parent.mkdir(parents=True, exist_ok=True)
    temp_path: Path | None = None
    try:
        with tempfile.NamedTemporaryFile(prefix=f".{target.name}.", suffix=".tmp", dir=target.parent, delete=False) as handle:
            temp_path = Path(handle.name)
            handle.write(text.encode("utf-8"))
            handle.flush()
            os.fsync(handle.fileno())
        for attempt in range(4):
            try:
                os.replace(temp_path, target)
                break
            except PermissionError:
                if attempt == 3:
                    raise
                time.sleep(0.02 * (attempt + 1))
    finally:
        if temp_path is not None:
            temp_path.unlink(missing_ok=True)
    return target


def merge_skills_into_prompt(prompt_text: str, resolved_skills: Iterable[ResolvedSkill], dest_path: str | Path) -> Path:
    sections = [prompt_text.rstrip(), "\n\n# Injected Skills\n"]
    for skill in resolved_skills:
        sections.append(f"\n## Skill: {skill.name}\n\nSource: `{skill.path}`\n\n{skill.text.rstrip()}\n")
    return atomic_write_text(dest_path, "\n".join(sections) + "\n")
