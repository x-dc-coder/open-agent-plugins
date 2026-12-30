"""exp-contract Hook 策略事实源：纯标准库、只读、四事件协议。"""

from __future__ import annotations

import argparse
import fnmatch
import hashlib
import json
import os
import re
import shlex
import shutil
import sys
from pathlib import Path
from typing import Any, Iterable, Mapping

SECRET_PATTERNS: tuple[tuple[re.Pattern[str], str], ...] = (
    (re.compile(r"-----BEGIN [A-Z0-9 ]*PRIVATE KEY-----"), "private-key"),
    (re.compile(r"\bAKIA[0-9A-Z]{16}\b"), "aws-access-key"),
    (re.compile(r"\bASIA[0-9A-Z]{16}\b"), "aws-access-key"),
    (re.compile(r"\bgh[pousr]_[A-Za-z0-9]{20,}\b"), "github-token"),
    (re.compile(r"\bgithub_pat_[A-Za-z0-9_]{20,}\b"), "github-pat"),
    (re.compile(r"\bsk-[A-Za-z0-9_-]{16,}\b"), "api-key"),
    (re.compile(r"\bxox[abprs]-[A-Za-z0-9-]{10,}\b"), "slack-token"),
    (re.compile(r"\bBearer\s+[A-Za-z0-9._~+/-]{20,}\b"), "bearer-token"),
)
ASSIGNMENT_SECRET_PATTERN = re.compile(
    r"(?i)\b(?:api[_-]?key|secret|password|passwd|token|access[_-]?key|"
    r"auth[_-]?token|client[_-]?secret)\b[\"']?\s*[:=]\s*"
    r"(?:\"([^\"]{8,})\"|'([^']{8,})'|([A-Za-z0-9_.:/+=-]{12,}))"
)
SENSITIVE_KEY_PATTERN = re.compile(
    r"(?i)(?:^|[_-])(?:api[_-]?key|access[_-]?key|secret|token|password|passwd|credential|auth[_-]?token)(?:$|[_-])"
)
SENSITIVE_WORD_PATTERN = re.compile(r"(?i)(key|secret|token|password|passwd|credential|auth)")
SENSITIVE_ASSIGNMENT_PATTERN = re.compile(
    r"(?i)(?P<key>[A-Za-z_][A-Za-z0-9_-]*)[\"']?\s*[:=]\s*"
    r"(?:\"(?P<dq>[^\"]{8,})\"|'(?P<sq>[^']{8,})'|(?P<bare>[A-Za-z0-9_.:/+=-]{12,}))"
)
SAFE_ENV_REFERENCE_PATTERN = re.compile(r"^(Bearer\s+)?\$\{[A-Za-z0-9_]+\}$")
NODE_ID_SAFE_RE = re.compile(r"^[a-z0-9][a-z0-9-]{1,23}$")
EVENTS = {"SessionStart", "PreToolUse", "PostToolUse", "Stop"}
PATH_KEYS = ("path", "file_path", "filePath", "FilePath", "TargetFile", "AbsolutePath", "target_file", "Path", "file", "target")
CONTENT_KEYS = ("content", "Content", "code_content", "CodeContent", "contents", "text", "new_string", "newString", "ReplacementContent", "patch", "Patch", "diff", "Diff", "input")
COMMAND_KEYS = ("CommandLine", "command", "cmd", "Command", "command_line")
WRITE_TOOLS = {"write_file", "edit_file", "search_replace", "apply_patch"}
REDIRECT_TARGET_RE = re.compile(
    r"""(?<![0-9=-])>>?\s*(?!(?:&[12]\b|/dev/null\b|NUL\b))("[^"]+"|'[^']+'|[^\s;&|><]+)""",
    re.I,
)
SHELL_MUTATORS = re.compile(
    r"(?:\b(?:sed\s+-i|tee|cp|mv|rm|del|erase|ren|rename|touch|truncate|dd|"
    r"Set-Content|Add-Content|Clear-Content|Out-File|Copy-Item|Move-Item|Remove-Item|New-Item)\b|"
    r"\bgit\s+(?:checkout|restore|clean|reset)\b)",
    re.I,
)
DESTRUCTIVE_DIR_MUTATORS = re.compile(
    r"(?:\b(?:rm|del|erase|Remove-Item)\b|\bgit\s+(?:checkout|restore|clean|reset)\b)",
    re.I,
)
INLINE_INTERPRETER_RE = re.compile(
    r"\b(?:python(?:3(?:\.\d+)?)?(?:\.exe)?|py(?:\.exe)?|node(?:\.exe)?|perl|ruby|pwsh|powershell|bash|sh)\b",
    re.I,
)
INLINE_WRITE_HINT_RE = re.compile(
    r"(?:\s-(?:c|e|Command)\b|\b(?:open\s*\(|write_text|write_bytes|\.write\s*\(|WriteAllText|WriteAllLines|"
    r"writeFileSync|appendFileSync|unlink|rmtree|os\.remove|os\.replace|os\.rename|shutil\.(?:copy|move)))",
    re.I,
)
PROTECTED_PREFIXES = (
    "canonical/canonical.json",
    "canonical/events.jsonl",
    "canonical/snapshots/",
    "runs/index.jsonl",
    "runs/archive/",
    "runs/sample/gate_results.json",
    "sync/receipts.jsonl",
    "sync/sync_receipts.jsonl",
    "guards/guard_pins.jsonl",
)


def _assignment_has_plain_value(value: str) -> bool:
    text = value.strip()
    if not text or SAFE_ENV_REFERENCE_PATTERN.match(text):
        return False
    if re.match(r"^(?:your|example|placeholder|changeme|change_me|redacted|none|null|todo)", text, re.I):
        return False
    if re.match(r"^[*xX._-]+$", text) or re.fullmatch(r"[A-Z0-9_]*ENV[A-Z0-9_]*", text):
        return False
    return True


def find_secret_findings(text: str, *, path: str = "<text>") -> list[dict[str, Any]]:
    findings: list[dict[str, Any]] = []
    for number, line in enumerate((text or "").splitlines(), 1):
        categories = {category for pattern, category in SECRET_PATTERNS if pattern.search(line)}
        for match in ASSIGNMENT_SECRET_PATTERN.finditer(line):
            value = next((group for group in match.groups() if group), "")
            if _assignment_has_plain_value(value):
                categories.add("secret-assignment")
        for match in SENSITIVE_ASSIGNMENT_PATTERN.finditer(line):
            if not SENSITIVE_KEY_PATTERN.search(match.group("key") or ""):
                continue
            value = match.group("dq") or match.group("sq") or match.group("bare") or ""
            if _assignment_has_plain_value(value):
                categories.add("secret-assignment")
        findings.extend({"path": path, "line": number, "category": category} for category in sorted(categories))
    return findings


def contains_secret(text: str) -> bool:
    return bool(find_secret_findings(text))


def _decision(decision: str, message: str = "", *, code: str = "", context: list[str] | None = None) -> dict[str, Any]:
    return {"status": "ok", "data": {"schema_version": 1, "decision": decision, "message": message, "context": context or [], "code": code}}


def _first(args: Mapping[str, Any], keys: Iterable[str]) -> str:
    for key in keys:
        value = args.get(key)
        if isinstance(value, str) and value.strip():
            return value.strip()
    return ""


def _strings(value: Any, keys: tuple[str, ...] | None = None, depth: int = 0) -> list[str]:
    if depth > 8:
        return []
    if isinstance(value, str):
        return [value]
    if isinstance(value, list):
        return [text for item in value[:200] for text in _strings(item, depth=depth + 1)]
    if isinstance(value, Mapping):
        result: list[str] = []
        for key, item in value.items():
            if keys is not None and key not in keys:
                continue
            if keys is None and str(key).lower() in {"file_path", "filepath", "path", "targetfile", "absolutepath", "target_file", "workspace_root", "workspaceroot", "cwd", "project_dir", "projectdir", "notebook_path"}:
                continue
            result.extend(_strings(item, depth=depth + 1))
        return result[:500]
    return []


def _normal_path(value: str) -> str:
    return os.path.normpath(value).replace("\\", "/")


def _environment_root() -> Path | None:
    value = os.environ.get("EXP_CONTRACT_ROOT", "").strip()
    if not value or re.fullmatch(r"\$\{[^}]+\}", value):
        return None
    return Path(value).expanduser().resolve()


def _domain_root(request: Mapping[str, Any]) -> Path | None:
    env_root = _environment_root()
    candidates: list[Path] = []
    workspace = request.get("workspace_root")
    tool_args = request.get("tool_args") if isinstance(request.get("tool_args"), Mapping) else {}
    target = request.get("file_path") or _first(tool_args, PATH_KEYS)
    if not target:
        patch_files = _patch_targets("\n".join(_strings(tool_args, CONTENT_KEYS)))
        target = patch_files[0] if patch_files else ""
    for raw in (workspace, target):
        if not isinstance(raw, str) or not raw.strip() or re.fullmatch(r"\$\{[^}]+\}", raw.strip()):
            continue
        path = Path(raw).expanduser()
        if not path.is_absolute():
            base = Path(workspace).expanduser() if workspace and Path(str(workspace)).expanduser().is_absolute() else Path.cwd()
            path = base / path
        path = path.resolve()
        candidates.append(path if path.is_dir() else path.parent)
        candidates.extend(candidates[-1].parents)
    if env_root:
        candidates.insert(0, env_root)
    for candidate in candidates:
        prereg_dir = candidate / "prereg"
        has_frozen = (prereg_dir / "prereg.frozen.json").is_file() or (
            prereg_dir.is_dir() and any(prereg_dir.glob("*/*/prereg.frozen.json"))
        )
        if (candidate / ".exp-contract.yaml").is_file() or has_frozen or (candidate / "canonical" / "CANONICAL.json").is_file():
            return candidate
    return None


def _split_command_segments(command: str) -> list[list[str]]:
    if not command or not command.strip():
        return []
    segments: list[list[str]] = []
    for raw_seg in re.split(r"(?:\r?\n|;|&&|\|\||\|)", command):
        seg = raw_seg.strip()
        if not seg:
            continue
        try:
            words = [w.strip("\"'") for w in shlex.split(seg, posix=False)]
        except ValueError:
            words = [w.strip("\"'") for w in seg.split()]
        words = [w for w in words if w]
        if words:
            segments.append(words)
    return segments


def _prog_base(word: str) -> str:
    name = word.replace("\\", "/").rsplit("/", 1)[-1].lower()
    for suffix in (".exe", ".cmd", ".bat", ".py"):
        if name.endswith(suffix):
            name = name[: -len(suffix)]
            break
    return name


def _explicit_contract_command(command: str) -> bool:
    unquoted = re.sub(r"""["']""", "", command or "")
    return bool(re.search(r"\b(?:exp[-_]contract|run[_-]?ctx)\b", unquoted, re.I))


def _swanlab_segment(words: list[str]) -> list[str] | None:
    """返回实际 SwanLab 调用的参数；不匹配 swanlab-* 连字符命令。"""
    for index, word in enumerate(words):
        base = _prog_base(word)
        if base in {"exp-contract", "exp_contract", "run_ctx", "run-ctx"}:
            return None
        if base == "swanlab":
            return words[index + 1 :]
        if base in {"python", "python3", "py"} and index + 2 < len(words):
            if words[index + 1] == "-m" and words[index + 2].lower() == "swanlab":
                return words[index + 3 :]
    return None


def _swanlab_policy_violation(command: str, root: Path) -> tuple[str, str] | None:
    def allowed_save_target(raw: str) -> bool:
        target = Path(raw)
        resolved = target if target.is_absolute() else root / target
        try:
            relative = resolved.resolve().relative_to(root.resolve())
        except (OSError, ValueError):
            return False
        return bool(relative.parts) and (
            relative.parts[0] in {"outputs", "skills-output", ".work"}
            or relative.parts[:2] == ("runs", "inbox")
        )

    message = "实验契约工作区内调用 swanlab api --save 请显式指定 outputs/ 或 skills-output/ 下的文件路径，避免在工作区根目录生成未跟踪文件污染干净工作树。"
    for words in _split_command_segments(command):
        args = _swanlab_segment(words)
        if not args:
            continue
        lowered = [word.lower() for word in args]
        if lowered and lowered[0] == "sync":
            return (
                "USE_CONTRACT_SYNC",
                "实验契约工作区内请使用 exp-contract sync push 替代裸 swanlab sync，以自动执行秘密扫描并同步更新 sync/receipts.jsonl 与台账状态。",
            )
        if not lowered or lowered[0] != "api":
            continue
        for index, word in enumerate(args):
            if word == "--save" and index + 1 < len(args) and not args[index + 1].startswith("-"):
                if not allowed_save_target(args[index + 1]):
                    return "SWANLAB_SAVE_UNTRACKED_GUARD", message
            if word.startswith("--save="):
                if not allowed_save_target(word.partition("=")[2]):
                    return "SWANLAB_SAVE_UNTRACKED_GUARD", message
        if any(word == "--save" and index + 1 == len(args) for index, word in enumerate(args)):
            return "SWANLAB_SAVE_UNTRACKED_GUARD", message
        save_indexes = [index for index, word in enumerate(args) if word == "--save"]
        if any(index + 1 < len(args) and args[index + 1].startswith("-") for index in save_indexes):
            return "SWANLAB_SAVE_UNTRACKED_GUARD", message
    return None


def _sanitize_node_id(raw: Any, *, default: str = "") -> str:
    if not isinstance(raw, str) or not raw.strip():
        return default
    text = raw.strip()
    if contains_secret(text) or SENSITIVE_KEY_PATTERN.search(text):
        return "<redacted>"
    if not NODE_ID_SAFE_RE.fullmatch(text):
        return "<invalid>"
    return text


def _relative(path: Path, root: Path) -> str:
    try:
        return _normal_path(str(path.resolve().relative_to(root.resolve())))
    except (ValueError, OSError):
        return _normal_path(str(path))


def _read_json(path: Path) -> Any:
    try:
        return json.loads(path.read_text(encoding="utf-8-sig"))
    except (OSError, ValueError, UnicodeError):
        return None


def _canonical_sha(value: Any) -> str:
    return hashlib.sha256(json.dumps(value, sort_keys=True, ensure_ascii=False, separators=(",", ":")).encode("utf-8")).hexdigest()


def _file_sha(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def _patch_targets(text: str) -> list[str]:
    patterns = (r"^\*\*\*\s+(?:Add|Update|Delete)\s+File:\s*(.+?)\s*$", r"^\+\+\+\s+(?:b/)?(.+?)\s*$", r"^diff\s+--git\s+a/.+?\s+b/(.+?)\s*$")
    return list(dict.fromkeys(match.strip() for pattern in patterns for match in re.findall(pattern, text, re.M) if match.strip() and match.strip() != "/dev/null"))


def _command_targets(command: str, root: Path) -> tuple[list[Path], bool]:
    redirect_raw = [match.strip("\"'") for match in REDIRECT_TARGET_RE.findall(command or "")]
    is_shell_mutator = bool(SHELL_MUTATORS.search(command or ""))
    is_inline_mutator = bool(INLINE_INTERPRETER_RE.search(command or "") and INLINE_WRITE_HINT_RE.search(command or ""))
    is_destructive_dir = bool(DESTRUCTIVE_DIR_MUTATORS.search(command or ""))
    if not (redirect_raw or is_shell_mutator or is_inline_mutator):
        return [], False

    effective_cwd = root
    raw_candidates: list[str] = list(redirect_raw)
    if is_shell_mutator or is_inline_mutator:
        for seg_words in _split_command_segments(command):
            lower_head = seg_words[0].lower()
            if lower_head in {"cd", "pushd", "set-location", "sl"} and len(seg_words) >= 2:
                dest = Path(seg_words[1])
                effective_cwd = dest if dest.is_absolute() else (effective_cwd / dest)
                continue
            for arg_item in seg_words[1:]:
                cleaned = arg_item.lstrip("><").strip("\"'")
                if not cleaned or cleaned.startswith(("-", "|", "&", ";", "$")):
                    continue
                if (
                    "/" in cleaned
                    or "\\" in cleaned
                    or "*" in cleaned
                    or "?" in cleaned
                    or re.search(r"\.(?:jsonl?|ya?ml)$", cleaned, re.I)
                    or (is_destructive_dir and cleaned.lower() in {".", "canonical", "runs", "sync", "guards", "prereg", "outputs"})
                ):
                    raw_candidates.append(cleaned)
    if is_inline_mutator:
        for quote_pattern in (r'"([^"\r\n]+)"', r"'([^'\r\n]+)'"):
            for literal in re.findall(quote_pattern, command or ""):
                lit = literal.strip()
                if (
                    "/" in lit
                    or "\\" in lit
                    or "*" in lit
                    or "?" in lit
                    or re.search(r"\.(?:jsonl?|ya?ml)$", lit, re.I)
                ):
                    raw_candidates.append(lit)

    resolved_targets: list[Path] = []
    seen: set[str] = set()
    for item in raw_candidates:
        candidate_path = Path(item)
        paths = [candidate_path] if candidate_path.is_absolute() else [effective_cwd / candidate_path]
        if not candidate_path.is_absolute() and effective_cwd != root:
            paths.append(root / candidate_path)
        for p in paths:
            key = str(p)
            if key not in seen:
                seen.add(key)
                resolved_targets.append(p)
    return resolved_targets, is_destructive_dir


def _wildcard_hits_protected(rel_key: str, root: Path, finalized: dict[Path, set[Path]]) -> str:
    pattern = rel_key.lstrip("./")
    normalized_pattern = pattern.replace("\\", "/")
    if fnmatch.fnmatch("runs/sample/run_record.json", normalized_pattern) or fnmatch.fnmatch(
        "runs/sample/RUN.voided-20260101T000000Z.json", normalized_pattern
    ) or fnmatch.fnmatch(
        "runs/sample/gate_results.json", normalized_pattern
    ):
        return "禁止通过通配路径改写或删除受保护契约文件；请使用 exp-contract 受控命令。"
    stem_prefix = pattern.split("*", 1)[0].split("?", 1)[0].rstrip("/")
    for protected in PROTECTED_PREFIXES:
        probe = protected.rstrip("/")
        if (
            fnmatch.fnmatch(probe, pattern)
            or fnmatch.fnmatch(protected + "sample.json", pattern)
            or (
                probe.startswith(stem_prefix)
                and stem_prefix in {
                    "canonical",
                    "canonical/snapshots",
                    "runs",
                    "runs/index",
                    "runs/archive",
                    "sync",
                    "sync/receipts",
                    "sync/sync_receipts",
                    "guards",
                    "guards/guard_pins",
                }
            )
        ):
            return "禁止通过通配路径改写或删除受保护契约文件；请使用 exp-contract 受控命令。"
    for frozen in (root / "prereg").glob("**/prereg.frozen.json"):
        for sibling in (frozen, *frozen.parent.glob("prereg*.json")):
            sib_rel = _relative(sibling, root).lower()
            if fnmatch.fnmatch(sib_rel, pattern):
                return "预注册已冻结，禁止直接改写；请使用 exp-contract prereg freeze 或 exp-contract prereg upgrade。"
    for protected_set in finalized.values():
        for artifact in protected_set:
            art_rel = _relative(artifact, root).lower()
            if fnmatch.fnmatch(art_rel, pattern):
                return "已最终化 manifest 及其登记产物不可改写；请创建新的受控运行。"
    return ""


def _protected_write(
    path: Path,
    root: Path,
    *,
    finalized: dict[Path, set[Path]],
    destructive_dir: bool = False,
) -> str:
    raw_norm = _normal_path(str(path))
    try:
        rel = _normal_path(os.path.relpath(str(path), str(root)))
    except ValueError:
        rel = _relative(path, root)
    if rel.startswith(".."):
        rel = raw_norm
    rel_key = rel.lower()
    parts = [part.lower() for part in rel.split("/") if part and part != "."]
    base = parts[-1] if parts else ""
    if "*" in rel_key or "?" in rel_key:
        hit = _wildcard_hits_protected(rel_key, root, finalized)
        if hit:
            return hit
    if destructive_dir and (
        rel_key in {".", "canonical", "runs", "sync", "guards"}
        or any(rel_key.startswith(prefix) for prefix in ("canonical/", "runs/", "sync/", "guards/"))
    ):
        return "禁止批量删除或回滚受保护实验契约目录；请使用 exp-contract 受控命令。"
    if rel_key.startswith("runs/") and path.is_dir() and any(
        (path / name).exists() for name in ("run_record.json", "gate_results.json")
    ):
        return "禁止直接覆盖或删除包含受保护运行记录的目录；请使用 exp-contract 受控命令。"
    if rel_key in {"canonical/canonical.json", "canonical/events.jsonl", "canonical/snapshots"} or rel_key.startswith("canonical/snapshots/"):
        return "禁止直接改写 CANONICAL 指针、快照或事件流；请使用 exp-contract canonical promote。"
    if rel_key in {"runs/index.jsonl", "runs/archive"} or rel_key.startswith("runs/archive/") or (base in {"run_record.json", "gate_results.json"} and rel_key.startswith("runs/")) or bool(re.search(r"(?:^|/)RUN\.voided-.*\.json$", rel, re.I)):
        return "禁止直接改写运行台账、归档、运行记录或作废标记；请使用 exp-contract 受控命令。"
    if base == "prereg.frozen.json" or (base.startswith("prereg") and base.endswith(".json") and (path.parent / "prereg.frozen.json").is_file()):
        return "预注册已冻结，禁止直接改写；请使用 exp-contract prereg freeze 或 exp-contract prereg upgrade。"
    if rel_key in {"sync/receipts.jsonl", "sync/sync_receipts.jsonl"}:
        return "禁止伪造或改写同步回执；请使用 exp-contract exec 或 exp-contract sync push。"
    if rel_key == "guards/guard_pins.jsonl" or (base == "guard_pins.jsonl" and (root / "guards" / "guard_pins.jsonl").exists()):
        return "禁止直接改写守卫钉哈希链；请使用 exp-contract guard pin。"
    try:
        resolved = path.resolve()
    except OSError:
        resolved = path
    if any(resolved in protected for protected in finalized.values()):
        return "已最终化 manifest 登记的产物不可改写；请创建新的受控运行。"
    if base == "manifest.json" and rel_key.startswith("outputs/"):
        try:
            manifest = _read_json(path)
        except OSError:
            manifest = None
        if isinstance(manifest, Mapping) and manifest.get("finalized") is True:
            return "产物 manifest 已最终化，禁止改写；请创建新的受控运行。"
    return ""


def _finalized_artifacts(root: Path) -> dict[Path, set[Path]]:
    result: dict[Path, set[Path]] = {}
    for manifest_path in (root / "outputs").glob("**/manifest.json"):
        manifest = _read_json(manifest_path)
        if not isinstance(manifest, Mapping) or manifest.get("finalized") is not True:
            continue
        protected = {manifest_path.resolve()}
        for entry in manifest.get("files") or []:
            if isinstance(entry, Mapping) and isinstance(entry.get("path"), str):
                try:
                    protected.add((manifest_path.parent / entry["path"]).resolve())
                except OSError:
                    pass
        result[manifest_path.resolve()] = protected
    return result


def _index_events(root: Path) -> list[dict[str, Any]]:
    files = sorted((root / "runs" / "archive").glob("index-*.jsonl"))
    if (root / "runs" / "index.jsonl").is_file():
        files.append(root / "runs" / "index.jsonl")
    events: list[dict[str, Any]] = []
    for path in files:
        try:
            lines = path.read_text(encoding="utf-8-sig").splitlines()
        except (OSError, UnicodeError):
            continue
        for line in lines:
            try:
                event = json.loads(line)
            except ValueError:
                continue
            if isinstance(event, dict):
                events.append(event)
    events.sort(key=lambda event: str(event.get("ts_utc") or ""))
    return events


def _session_start(root: Path | None, request: Mapping[str, Any]) -> dict[str, Any]:
    raw_node = request.get("node_id") or os.environ.get("EXP_NODE_ID")
    if root is None:
        safe_node = _sanitize_node_id(raw_node, default="")
        if safe_node:
            context = [f"exp-contract node_id={safe_node}; marker=absent; prereg=absent; canonical=absent"]
            return _decision("continue", context[0], code="SESSION_CONTEXT", context=context)
        return _decision("allow")
    node_id = _sanitize_node_id(raw_node, default="unset")
    marker = "present" if (root / ".exp-contract.yaml").is_file() else "absent"
    prereg_state = "present" if (root / "prereg").is_dir() else "absent"
    pointer = _read_json(root / "canonical" / "CANONICAL.json")
    version = pointer.get("current_version") if isinstance(pointer, Mapping) else None
    context = [
        f"exp-contract node_id={node_id}; marker={marker}; uv={'available' if shutil.which('uv') else 'missing'}; git={'available' if shutil.which('git') else 'missing'}",
        f"prereg={prereg_state}; canonical={version or 'absent'}",
    ]
    return _decision("continue", "；".join(context), code="SESSION_CONTEXT", context=context)


def _pre_tool_use(request: Mapping[str, Any], root: Path | None) -> dict[str, Any]:
    tool = str(request.get("tool_name") or "")
    args = request.get("tool_args") if isinstance(request.get("tool_args"), Mapping) else {}
    command = _first(args, COMMAND_KEYS)
    if root is None and not _explicit_contract_command(command):
        return _decision("allow")
    if root is not None and tool == "run_command":
        violation = _swanlab_policy_violation(command, root)
        if violation:
            return _decision("deny", violation[1], code=violation[0])
    texts = _strings(args)
    if isinstance(request.get("content"), str):
        texts.append(request["content"])
    if contains_secret("\n".join(texts)):
        return _decision(
            "deny",
            "检测到正文或命令中的明文秘密模式；请移除秘密并使用环境变量引用（详见 exp-contract 环境分级）。",
            code="SECRET_DETECTED",
        )
    if tool not in WRITE_TOOLS | {"run_command"}:
        return _decision("allow")
    if root is None:
        return _decision("allow")
    target_text = request.get("file_path") or _first(args, PATH_KEYS)
    targets = [Path(target_text)] if target_text else []
    patch_text = "\n".join(_strings(args, CONTENT_KEYS))
    if tool in {"apply_patch", "edit_file"} and patch_text:
        targets.extend(Path(value) for value in _patch_targets(patch_text))
    destructive_dir = False
    if tool == "run_command":
        cmd_targets, destructive_dir = _command_targets(command, root)
        targets.extend(cmd_targets)
    if not targets:
        return _decision("allow")
    finalized = _finalized_artifacts(root)
    for target in targets:
        if not target.is_absolute():
            target = root / target
        message = _protected_write(target, root, finalized=finalized, destructive_dir=destructive_dir)
        if message:
            return _decision("deny", message, code="PROTECTED_PATH")
    return _decision("allow")


def _post_tool_use(request: Mapping[str, Any], root: Path | None) -> dict[str, Any]:
    args = request.get("tool_args") if isinstance(request.get("tool_args"), Mapping) else {}
    target_text = request.get("file_path") or _first(args, PATH_KEYS)
    if not target_text:
        patch_files = _patch_targets("\n".join(_strings(args, CONTENT_KEYS)))
        target_text = patch_files[0] if patch_files else ""
    if not target_text:
        return _decision("allow")
    target = Path(target_text)
    if not target.is_absolute():
        target = (root or Path(request.get("workspace_root") or os.getcwd())) / target
    base = target.name.lower()
    rel = _relative(target, root) if root else _normal_path(str(target))
    contract = (
        (rel.startswith("prereg/") and base.startswith("prereg") and base.endswith(".json"))
        or rel in {"canonical/CANONICAL.json", "canonical/events.jsonl", "env.schema.yaml", "env.schema.yml", "runs/index.jsonl"}
        or rel.startswith("canonical/snapshots/")
    )
    if not contract:
        return _decision("allow")
    try:
        text = target.read_text(encoding="utf-8-sig")
    except (OSError, UnicodeError):
        text = "\n".join(_strings(args, CONTENT_KEYS))
    if not text.strip():
        return _decision("allow")
    if base in {"env.schema.yaml", "env.schema.yml"}:
        if re.search(r"(?m)^schema_version\s*:\s*1\s*(?:#.*)?$", text):
            return _decision("allow")
        return _decision("continue", f"{base} 缺少 schema_version: 1。", code="POST_INVALID")
    lines = [line for line in text.splitlines() if line.strip()]
    try:
        values = [json.loads(line) for line in lines] if base in {"index.jsonl", "events.jsonl"} else [json.loads(text)]
    except ValueError:
        return _decision("continue", f"{base} 不是合法 JSON/JSONL，请检查语法。", code="POST_INVALID")
    if any(not isinstance(value, dict) for value in values):
        return _decision("continue", f"{base} 顶层或每行必须为 JSON 对象。", code="POST_INVALID")
    value = values[0] if len(values) == 1 else values
    if base == "prereg.frozen.json":
        prereg = _read_json(target.parent / "prereg.json")
        if not isinstance(prereg, Mapping):
            return _decision("continue", "无法读取同目录 prereg.json 校验哈希。", code="POST_HASH_DRIFT")
        if value.get("prereg_sha256") != _canonical_sha(prereg):
            return _decision("continue", "prereg.frozen.json 与 prereg.json 存在哈希漂移。", code="POST_HASH_DRIFT")
    if base == "canonical.json":
        snapshot = value.get("snapshot_path")
        declared = value.get("snapshot_sha256")
        if snapshot:
            snapshot_path = target.parent / str(snapshot)
            if not snapshot_path.is_file() or not declared or _file_sha(snapshot_path) != str(declared).lower():
                return _decision("continue", "CANONICAL.json snapshot_sha256 不匹配或快照缺失。", code="POST_HASH_DRIFT")
    return _decision("allow")


def _flag(value: Any) -> bool:
    return value is True or (isinstance(value, (int, float)) and value > 0) or (isinstance(value, str) and value.strip().lower() not in {"", "0", "false", "no"})


def _stop(root: Path | None, request: Mapping[str, Any]) -> dict[str, Any]:
    args = request.get("tool_args") if isinstance(request.get("tool_args"), Mapping) else {}
    issues: list[str] = []
    if any(_flag(args.get(key)) for key in ("incomplete", "incomplete_artifact", "incompleteArtifact", "incompleteArtifacts", "incomplete_artifacts")):
        issues.append("存在未完成实验产物")
    if any(_flag(args.get(key)) for key in ("check_requested", "checkRequested", "requires_check", "requiresCheck", "check")):
        issues.append("停止前需要执行校验")
    if root:
        latest: dict[str, dict[str, Any]] = {}
        verified: set[str] = set()
        for event in _index_events(root):
            run_id = event.get("run_id")
            if isinstance(run_id, str):
                latest[run_id] = event
                if event.get("event_type") == "run_verified" and event.get("verification_ok") is True:
                    verified.add(run_id)
        active = sorted(run_id for run_id, event in latest.items() if event.get("status") in {"created", "running"})
        if active:
            issues.append("未终态运行: " + ", ".join(active[:5]))
        for record in (root / "runs").glob("**/run_record.json"):
            run_id = record.parent.name
            event = latest.get(run_id) or {}
            if event.get("status") != "succeeded":
                continue
            output_dir = root / "outputs" / record.parent.parent.name / run_id
            manifest = _read_json(output_dir / "manifest.json")
            if not isinstance(manifest, Mapping) or manifest.get("finalized") is not True:
                issues.append(f"运行 {run_id} 已成功但缺少 finalized manifest.json")
            record_data = _read_json(record) or {}
            if run_id not in verified and not record_data.get("run_verified"):
                issues.append(f"运行 {run_id} 尚未 run_verified，请执行 exp-contract verify")
        for frozen in (root / "prereg").glob("**/prereg.frozen.json"):
            prereg = _read_json(frozen.parent / "prereg.json")
            frozen_data = _read_json(frozen)
            if not isinstance(prereg, Mapping) or not isinstance(frozen_data, Mapping) or frozen_data.get("prereg_sha256") != _canonical_sha(prereg):
                issues.append(f"预注册哈希漂移: {frozen.parent.relative_to(root).as_posix()}")
    if issues:
        return _decision("continue", "Stop: 存在未收尾项（" + "；".join(dict.fromkeys(issues)) + "）；请执行 exp-contract verify 或完成运行收尾。", code="STOP_UNFINISHED")
    return _decision("allow")


def evaluate_policy(request: Mapping[str, Any], *, environ: Mapping[str, str] | None = None) -> dict[str, Any]:
    """求值规范化请求；协议错误由 main 转为退出码 2。"""
    if not isinstance(request, Mapping) or request.get("schema_version") != 1 or request.get("event") not in EVENTS:
        return _decision("allow")
    original = os.environ
    if environ is not None:
        os.environ = environ  # type: ignore[assignment]
    try:
        event = str(request["event"])
        command = _first(request.get("tool_args") or {}, COMMAND_KEYS)
        root = _domain_root(request)
        if event == "SessionStart":
            return _session_start(root, request)
        if root is None:
            if event == "Stop" and any(_flag((request.get("tool_args") or {}).get(key)) for key in ("incomplete", "check_requested", "checkRequested")):
                return _stop(None, request)
            return _decision("allow")
        if event == "PreToolUse":
            return _pre_tool_use(request, root)
        if event == "PostToolUse":
            return _post_tool_use(request, root)
        return _stop(root, request)
    except (OSError, ValueError, TypeError):
        return _decision("continue", "Hook 只读检查遇到异常；请执行 exp-contract verify 复核。", code="HOOK_DIAGNOSTIC")
    finally:
        if environ is not None:
            os.environ = original


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="exp-contract hook-guard")
    parser.add_argument("action", nargs="?", choices=["guard"], default="guard")
    parser.add_argument("--event", required=True, choices=sorted(EVENTS))
    parser.add_argument("--json", action="store_true", required=True)
    args = parser.parse_args(argv)
    try:
        request = json.loads(sys.stdin.read() or "{}")
        if not isinstance(request, Mapping) or request.get("schema_version") != 1:
            raise ValueError("schema_version must be 1")
        request = dict(request)
        request["event"] = args.event
        if request["event"] not in EVENTS:
            raise ValueError("unsupported event")
    except (ValueError, TypeError) as exc:
        print(json.dumps({"status": "error", "error": {"code": "INVALID_HOOK_REQUEST", "message": str(exc)}}, ensure_ascii=False, separators=(",", ":")))
        return 2
    print(json.dumps(evaluate_policy(request), ensure_ascii=False, sort_keys=True, separators=(",", ":")))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
