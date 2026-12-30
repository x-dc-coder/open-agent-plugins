"""单仓多机派发前置一致性校验、节点状态探针与分片计划生成。

边界约定：
- 只负责单实验仓库内的多机前置一致性核对与确定性分片计划生成，不建立常驻服务，
  不强耦合 SSH，不自动远程拉起训练进程（由用户或 Agent 自行决定各节点启动方式）。
- 代码提交、干净树、冻结预注册哈希与关键软件依赖（``uv_lock_sha256`` / ``python_version`` /
  ``packages_summary`` 与非节点专属公开变量）强制一致且非空；硬件差异默认告警不阻断，
  传入 ``strict_hardware=True`` 时升级为阻断。
- 计划输出与写盘前强制执行全量秘密扫描，命中即拒绝且不回显秘密值。
"""

from __future__ import annotations

import json
import re
import shlex
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Mapping, Sequence

from . import env_profile as env_mod
from . import guards as guards_mod
from . import prereg as prereg_mod
from . import run_ctx as run_ctx_mod
from . import run_id as run_id_mod
from .guards import (
    PreconditionError,
    UsageError,
    ValidationError,
    atomic_write_json,
    canonical_json_sha256,
    scan_object_for_secrets,
)

PROBE_SCHEMA_VERSION = 1
PLAN_SCHEMA_VERSION = 1

# 多机天然允许存在差异的节点专属公开环境变量。
NODE_SPECIFIC_PUBLIC_KEYS = frozenset({"EXP_NODE_ID", "CUDA_VISIBLE_DEVICES"})

# 强制跨节点存在、非空且一致的关键软件依赖字段。
STRICT_DEPENDENCY_KEYS = ("uv_lock_sha256", "python_version", "packages_summary")

GIT_COMMIT_RE = re.compile(r"^[0-9a-fA-F]{7,64}$")
VALID_SHELLS = ("pwsh", "sh")
_MISSING = object()


def _utc_iso(moment: datetime | None = None) -> str:
    ts = moment or datetime.now(timezone.utc)
    if ts.tzinfo is None:
        ts = ts.replace(tzinfo=timezone.utc)
    return ts.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def probes_dir_path(exp_root: Path) -> Path:
    return Path(exp_root) / "env" / "probes"


def _is_non_bool_int(value: Any) -> bool:
    return isinstance(value, int) and not isinstance(value, bool)


def _assert_no_secrets(payload: Any, *, root_path: str = "dispatch") -> None:
    """复用 guards.scan_object_for_secrets 对任意返回对象做秘密扫描，命中即拒绝输出。"""
    findings = scan_object_for_secrets(payload, path=root_path)
    if findings:
        raise PreconditionError(
            "派发校验或计划结果命中疑似明文密钥，已拒绝输出与落盘",
            code="SECRET_DETECTED",
            details={
                "findings": [
                    {"field": item.path, "category": item.category}
                    for item in findings[:20]
                ]
            },
        )


def probe_node(
    exp_root: Path,
    *,
    node_id: str | None = None,
    write: bool = True,
    capture_env: bool = True,
    schema_path: Path | None = None,
    environ: Mapping[str, str] | None = None,
    now: datetime | None = None,
) -> dict[str, Any]:
    """采集当前节点的无密钥 Git 状态与环境画像摘要，可选落盘至 ``env/probes/<node_id>.json``。"""
    exp_root = Path(exp_root)
    resolved_node = run_id_mod.resolve_node_id(node_id, environ=environ)
    git_state = guards_mod.collect_git_state(exp_root, exp_root=exp_root)

    if capture_env:
        target_schema_path = Path(schema_path) if schema_path else exp_root / "env.schema.yaml"
        schema = (
            env_mod.load_env_schema(target_schema_path)
            if target_schema_path.is_file()
            else env_mod.DEFAULT_ENV_SCHEMA
        )
        profile = env_mod.collect_env_profile(
            exp_root,
            resolved_node,
            schema=schema,
            environ=environ,
            now=now,
        )
        profile_path, profile_sha = env_mod.write_env_profile(exp_root, profile)
    else:
        _, profile_sha, profile_path = env_mod.load_env_profile(exp_root, resolved_node)

    probe: dict[str, Any] = {
        "schema_version": PROBE_SCHEMA_VERSION,
        "node_id": resolved_node,
        "probed_at_utc": _utc_iso(now),
        "git_commit": git_state.get("git_commit"),
        "git_dirty": bool(git_state.get("git_dirty")),
        "git_untracked_count": int(git_state.get("git_untracked_count") or 0),
        "sidecar_untracked_count": int(git_state.get("sidecar_untracked_count") or 0),
        "env_profile_sha256": profile_sha,
        "profile_path": profile_path.relative_to(exp_root).as_posix(),
    }

    probe_rel: str | None = None
    if write:
        target = probes_dir_path(exp_root) / f"{resolved_node}.json"
        target.parent.mkdir(parents=True, exist_ok=True)
        atomic_write_json(target, probe)
        probe_rel = target.relative_to(exp_root).as_posix()

    return {
        "ok": True,
        "node_id": resolved_node,
        "probe_path": probe_rel,
        "probe": probe,
    }


def _load_probe_file(path: Path) -> dict[str, Any] | None:
    if not path.is_file():
        return None
    try:
        data = json.loads(path.read_text(encoding="utf-8-sig"))
    except (OSError, UnicodeDecodeError, json.JSONDecodeError):
        return None
    return data if isinstance(data, dict) else None


def _discover_nodes(exp_root: Path, probes_root: Path) -> list[str]:
    found: list[str] = []
    seen: set[str] = set()
    if probes_root.is_dir():
        for path in sorted(probes_root.glob("*.json")):
            candidate = path.stem
            if candidate not in seen:
                seen.add(candidate)
                found.append(candidate)
    if found:
        return found
    nodes_info = env_mod.inspect_nodes(exp_root)
    for node in nodes_info.get("registered_nodes") or []:
        if node not in seen:
            seen.add(node)
            found.append(node)
    return found


def _compare_section(
    left: Mapping[str, Any],
    right: Mapping[str, Any],
    *,
    keys: Sequence[str] | None = None,
    ignore: frozenset[str] = frozenset(),
) -> dict[str, dict[str, Any]]:
    target_keys = (
        list(keys)
        if keys is not None
        else sorted((set(left) | set(right)) - set(ignore))
    )
    diffs: dict[str, dict[str, Any]] = {}
    for key in target_keys:
        if key in ignore:
            continue
        left_val = left.get(key, _MISSING)
        right_val = right.get(key, _MISSING)
        if left_val != right_val:
            diffs[key] = {
                "baseline": None if left_val is _MISSING else left_val,
                "node": None if right_val is _MISSING else right_val,
            }
    return diffs


def check_dispatch(
    exp_root: Path,
    prereg_path: Path,
    *,
    nodes: Sequence[str] | None = None,
    kind: str = "official",
    strict_hardware: bool = False,
    require_registered: bool = False,
    probe_local: bool = False,
    local_node_id: str | None = None,
    probes_dir: Path | None = None,
) -> dict[str, Any]:
    """执行单仓多机派发前置一致性校验。"""
    exp_root = Path(exp_root)
    if kind not in run_ctx_mod.RUN_KINDS:
        raise UsageError(f"不支持的运行级别: {kind}")

    bundle = prereg_mod.load_frozen_bundle(exp_root, Path(prereg_path))
    frozen = bundle["frozen"]
    prereg_sha = bundle["prereg_sha256"]
    raw_expected_commit = frozen.get("git_commit")
    expected_commit = (
        raw_expected_commit.strip().lower()
        if isinstance(raw_expected_commit, str) and GIT_COMMIT_RE.fullmatch(raw_expected_commit.strip())
        else None
    )

    errors: list[dict[str, Any]] = []
    warnings: list[dict[str, Any]] = []

    # 1. official 级别强制校验冻结提交有效与签名 Tag 锚点
    if kind == "official":
        if expected_commit is None:
            errors.append(
                {
                    "code": "FROZEN_GIT_COMMIT_INVALID",
                    "node_id": None,
                    "message": "official 派发要求 prereg.frozen.json 包含合法的 git_commit",
                }
            )
        anchor_tag = frozen.get("anchor_tag")
        if frozen.get("tag_signature_verified") is not True or not isinstance(anchor_tag, str) or not anchor_tag:
            errors.append(
                {
                    "code": "OFFICIAL_TAG_UNVERIFIED",
                    "node_id": None,
                    "message": "official 派发要求冻结记录具备已验证的签名 Tag 锚点",
                }
            )
        elif expected_commit is not None:
            try:
                guards_mod.verify_signed_tag(
                    exp_root,
                    anchor_tag,
                    expected_commit=expected_commit,
                )
            except PreconditionError as exc:
                errors.append(
                    {
                        "code": exc.code,
                        "node_id": None,
                        "message": str(exc),
                    }
                )

    probes_root = Path(probes_dir) if probes_dir is not None else probes_dir_path(exp_root)
    if not probes_root.is_absolute():
        probes_root = exp_root / probes_root

    if probe_local:
        probed = probe_node(exp_root, node_id=local_node_id, write=True, capture_env=True)
        local_resolved = probed["node_id"]
    else:
        local_resolved = None

    # 2. 解析参与节点列表
    target_nodes: list[str] = []
    seen_nodes: set[str] = set()
    raw_nodes = list(nodes or [])
    if not raw_nodes:
        raw_nodes = _discover_nodes(exp_root, probes_root)
        if local_resolved and local_resolved not in raw_nodes:
            raw_nodes.append(local_resolved)
    for item in raw_nodes:
        node = str(item).strip()
        if not node or node in seen_nodes:
            continue
        run_id_mod.validate_node_id(node)
        seen_nodes.add(node)
        target_nodes.append(node)

    if not target_nodes:
        raise PreconditionError(
            "未指定参与节点，且 env/probes 与 env/nodes.yaml 中未发现任何节点",
            code="DISPATCH_NO_NODES",
        )

    # 3. 检查节点登记与指纹冲突
    nodes_inspection = env_mod.inspect_nodes(exp_root)
    registered_set = set(nodes_inspection.get("registered_nodes") or [])
    nodes_yaml_exists = (exp_root / "env" / "nodes.yaml").is_file()
    conflict_by_node: dict[str, list[dict[str, Any]]] = {}
    for conflict in nodes_inspection.get("conflicts") or []:
        cid = conflict.get("node_id")
        if isinstance(cid, str):
            conflict_by_node.setdefault(cid, []).append(conflict)

    # 4. 逐节点核对探针、Git 状态、环境画像与必填软件依赖
    node_summaries: list[dict[str, Any]] = []
    loaded_profiles: list[tuple[str, dict[str, Any], str]] = []
    observed_commits: dict[str, str] = {}

    for node in target_nodes:
        summary: dict[str, Any] = {
            "node_id": node,
            "ok": True,
            "git_commit": None,
            "git_dirty": None,
            "git_untracked_count": None,
            "env_profile_sha256": None,
            "probe_path": None,
            "profile_path": None,
        }

        if node in conflict_by_node:
            summary["ok"] = False
            errors.append(
                {
                    "code": "NODE_FINGERPRINT_CONFLICT",
                    "node_id": node,
                    "message": f"节点 {node} 存在多机硬件/OS 指纹冲突或损坏画像",
                    "details": conflict_by_node[node],
                }
            )

        if node not in registered_set:
            if require_registered or nodes_yaml_exists:
                summary["ok"] = False
                errors.append(
                    {
                        "code": "NODE_UNREGISTERED",
                        "node_id": node,
                        "message": f"节点 {node} 未在 env/nodes.yaml 中登记",
                    }
                )
            else:
                warnings.append(
                    {
                        "code": "NODE_UNREGISTERED",
                        "node_id": node,
                        "message": f"未配置 env/nodes.yaml，节点 {node} 尚未登记",
                    }
                )

        probe_file = probes_root / f"{node}.json"
        probe = _load_probe_file(probe_file)
        if probe is None:
            summary["ok"] = False
            errors.append(
                {
                    "code": "NODE_PROBE_MISSING",
                    "node_id": node,
                    "message": f"缺少节点 {node} 的状态探针（请先在该节点执行 exp-contract dispatch probe）",
                }
            )
            node_summaries.append(summary)
            continue

        try:
            summary["probe_path"] = probe_file.relative_to(exp_root).as_posix()
        except ValueError:
            summary["probe_path"] = probe_file.name

        if probe.get("node_id") != node:
            summary["ok"] = False
            errors.append(
                {
                    "code": "NODE_PROBE_MISMATCH",
                    "node_id": node,
                    "message": f"探针文件内 node_id={probe.get('node_id')!r} 与目标节点 {node} 不一致",
                }
            )

        git_commit = probe.get("git_commit")
        git_dirty = probe.get("git_dirty")
        git_untracked = probe.get("git_untracked_count")
        summary["git_commit"] = git_commit
        summary["git_dirty"] = git_dirty
        summary["git_untracked_count"] = git_untracked

        if git_dirty is not False or not _is_non_bool_int(git_untracked) or git_untracked != 0:
            summary["ok"] = False
            errors.append(
                {
                    "code": "NODE_GIT_DIRTY",
                    "node_id": node,
                    "message": f"节点 {node} 工作树不干净或探针计数非法（git_dirty={git_dirty!r}, git_untracked_count={git_untracked!r}）",
                }
            )

        if not isinstance(git_commit, str) or not GIT_COMMIT_RE.fullmatch(git_commit.strip()):
            summary["ok"] = False
            errors.append(
                {
                    "code": "NODE_GIT_COMMIT_MISSING",
                    "node_id": node,
                    "message": f"节点 {node} 缺少合法 git_commit",
                }
            )
        else:
            clean_commit = git_commit.strip().lower()
            observed_commits[node] = clean_commit
            if kind == "official" and expected_commit is not None and clean_commit != expected_commit:
                summary["ok"] = False
                errors.append(
                    {
                        "code": "NODE_GIT_COMMIT_MISMATCH",
                        "node_id": node,
                        "message": f"节点 {node} 的 git_commit ({clean_commit[:12]}) 与冻结提交 ({expected_commit[:12]}) 不一致",
                        "details": {"expected": expected_commit, "actual": clean_commit},
                    }
                )

        expected_profile_sha = probe.get("env_profile_sha256")
        if not isinstance(expected_profile_sha, str) or not expected_profile_sha.strip():
            summary["ok"] = False
            errors.append(
                {
                    "code": "NODE_ENV_PROFILE_MISSING",
                    "node_id": node,
                    "message": f"节点 {node} 探针缺少 env_profile_sha256",
                }
            )
        else:
            try:
                profile, digest, profile_path = env_mod.load_env_profile(
                    exp_root, node, sha256=expected_profile_sha
                )
            except PreconditionError as exc:
                summary["ok"] = False
                errors.append(
                    {
                        "code": exc.code,
                        "node_id": node,
                        "message": f"节点 {node} 环境画像校验失败: {exc}",
                    }
                )
            else:
                summary["env_profile_sha256"] = digest
                summary["profile_path"] = profile_path.relative_to(exp_root).as_posix()
                if profile.get("node_id") != node:
                    summary["ok"] = False
                    errors.append(
                        {
                            "code": "NODE_ENV_PROFILE_MISMATCH",
                            "node_id": node,
                            "message": f"节点 {node} 环境画像内部 node_id={profile.get('node_id')!r} 与目标节点不一致",
                        }
                    )
                else:
                    deps = profile.get("dependencies")
                    pub = profile.get("public")
                    hw = profile.get("hardware")
                    if not isinstance(deps, Mapping) or not isinstance(pub, Mapping) or not isinstance(hw, Mapping):
                        summary["ok"] = False
                        errors.append(
                            {
                                "code": "NODE_ENV_PROFILE_INVALID",
                                "node_id": node,
                                "message": f"节点 {node} 环境画像缺少合法的 dependencies/public/hardware 对象",
                            }
                        )
                    else:
                        missing_deps = [
                            key
                            for key in STRICT_DEPENDENCY_KEYS
                            if not isinstance(deps.get(key), str) or not str(deps.get(key)).strip()
                        ]
                        if missing_deps:
                            summary["ok"] = False
                            errors.append(
                                {
                                    "code": "NODE_DEPENDENCY_MISSING",
                                    "node_id": node,
                                    "message": f"节点 {node} 缺少必填软件依赖字段: {', '.join(missing_deps)}",
                                    "details": {"missing": missing_deps},
                                }
                            )
                        loaded_profiles.append((node, profile, digest))

        node_summaries.append(summary)

    # 5. 跨节点代码提交一致性（非 official 场景下同样要求各节点跑同一 commit）
    unique_commits = sorted(set(observed_commits.values()))
    if len(unique_commits) > 1:
        errors.append(
            {
                "code": "CROSS_NODE_GIT_COMMIT_DRIFT",
                "node_id": None,
                "message": "参与多机派发的节点之间 git_commit 不一致",
                "details": observed_commits,
            }
        )

    # 6. 跨节点软件依赖、公开变量与硬件差异比对
    baseline_node: str | None = None
    summary_by_node = {item["node_id"]: item for item in node_summaries}
    if loaded_profiles:
        baseline_node, base_profile, _ = loaded_profiles[0]
        base_deps = base_profile["dependencies"]
        base_pub = base_profile["public"]
        base_hw = base_profile["hardware"]

        for node, profile, _ in loaded_profiles[1:]:
            node_deps = profile["dependencies"]
            node_pub = profile["public"]
            node_hw = profile["hardware"]

            dep_diff = _compare_section(base_deps, node_deps, keys=STRICT_DEPENDENCY_KEYS)
            if dep_diff:
                summary_by_node[node]["ok"] = False
                errors.append(
                    {
                        "code": "NODE_DEPENDENCY_MISMATCH",
                        "node_id": node,
                        "message": f"节点 {node} 与基线节点 {baseline_node} 的关键软件依赖不一致: {', '.join(sorted(dep_diff))}",
                        "details": dep_diff,
                    }
                )

            pub_diff = _compare_section(base_pub, node_pub, ignore=NODE_SPECIFIC_PUBLIC_KEYS)
            if pub_diff:
                summary_by_node[node]["ok"] = False
                errors.append(
                    {
                        "code": "NODE_PUBLIC_ENV_MISMATCH",
                        "node_id": node,
                        "message": f"节点 {node} 与基线节点 {baseline_node} 的公开环境变量不一致: {', '.join(sorted(pub_diff))}",
                        "details": pub_diff,
                    }
                )

            hw_diff = _compare_section(base_hw, node_hw)
            if hw_diff:
                entry = {
                    "code": "NODE_HARDWARE_DIFF",
                    "node_id": node,
                    "message": f"节点 {node} 与基线节点 {baseline_node} 存在硬件差异: {', '.join(sorted(hw_diff))}",
                    "details": hw_diff,
                }
                if strict_hardware:
                    summary_by_node[node]["ok"] = False
                    errors.append(entry)
                else:
                    warnings.append(entry)

    try:
        prereg_rel = bundle["frozen_path"].relative_to(exp_root).as_posix()
    except ValueError:
        prereg_rel = str(bundle["frozen_path"].name)

    report = {
        "ok": not errors,
        "kind": kind,
        "strict_hardware": bool(strict_hardware),
        "prereg_path": prereg_rel,
        "prereg_sha256": prereg_sha,
        "expected_git_commit": expected_commit,
        "baseline_node": baseline_node,
        "nodes": node_summaries,
        "errors": errors,
        "warnings": warnings,
    }
    _assert_no_secrets(report, root_path="check")
    return report


def _quote_arg(value: str, *, shell: str = "pwsh") -> str:
    if shell == "sh":
        return shlex.quote(value)
    # PowerShell 单引号安全转义：仅对不需要转义的安全词保持原样，其余用单引号包裹并双写单引号。
    if re.fullmatch(r"[A-Za-z0-9._/:=-]+", value):
        return value
    return "'" + value.replace("'", "''") + "'"


def _format_command(argv: Sequence[str], *, shell: str = "pwsh") -> str:
    return " ".join(_quote_arg(part, shell=shell) for part in argv)


def build_dispatch_plan(
    exp_root: Path,
    prereg_path: Path,
    *,
    nodes: Sequence[str] | None = None,
    shards: int | None = None,
    shard_keys: Sequence[str] | None = None,
    stage: str = "train",
    kind: str = "official",
    command_template: str | None = None,
    shell: str = "pwsh",
    strict_hardware: bool = False,
    require_registered: bool = False,
    probe_local: bool = False,
    local_node_id: str | None = None,
    project: str | None = None,
    seed: int | None = None,
    tags: Sequence[str] | None = None,
    swanlab_mode: str | None = None,
    write_path: Path | None = None,
    now: datetime | None = None,
) -> dict[str, Any]:
    """在前置一致性校验通过后，生成确定性的多机分片派发计划（不自动拉起进程，零密钥输出）。"""
    exp_root = Path(exp_root)
    if shell not in VALID_SHELLS:
        raise UsageError(f"不支持的目标 shell: {shell}（仅支持 {', '.join(VALID_SHELLS)}）")

    check = check_dispatch(
        exp_root,
        prereg_path,
        nodes=nodes,
        kind=kind,
        strict_hardware=strict_hardware,
        require_registered=require_registered,
        probe_local=probe_local,
        local_node_id=local_node_id,
    )
    if not check["ok"]:
        failed_result = {
            "ok": False,
            "schema_version": PLAN_SCHEMA_VERSION,
            "shell": shell,
            "check": check,
            "assignments": [],
        }
        _assert_no_secrets(failed_result, root_path="plan")
        return failed_result

    resolved_nodes = [item["node_id"] for item in check["nodes"]]
    if shard_keys:
        resolved_shards = [str(item).strip() for item in shard_keys if str(item).strip()]
        if not resolved_shards:
            raise UsageError("shard_keys 不能为空")
        if len(set(resolved_shards)) != len(resolved_shards):
            raise ValidationError("shard_keys 存在重复项", code="DUPLICATE_SHARD_KEY")
    else:
        shard_count = shards if shards is not None else len(resolved_nodes)
        if shard_count < 1:
            raise UsageError("shards 必须为正整数")
        resolved_shards = [f"shard-{idx:03d}" for idx in range(shard_count)]

    prereg_rel = check["prereg_path"]
    extra_tags = [str(tag).strip() for tag in (tags or []) if str(tag).strip()]
    assignments: list[dict[str, Any]] = []
    for idx, segment_key in enumerate(resolved_shards):
        node_id = resolved_nodes[idx % len(resolved_nodes)]
        run_argv = [
            "exp-contract",
            "run",
            "--prereg",
            prereg_rel,
            "--kind",
            kind,
            "--node-id",
            node_id,
            "--tag",
            f"shard:{segment_key}",
        ]
        for tag in extra_tags:
            run_argv.extend(["--tag", tag])
        if project:
            run_argv.extend(["--project", project])
        if seed is not None:
            run_argv.extend(["--seed", str(seed)])
        if swanlab_mode:
            run_argv.extend(["--swanlab-mode", swanlab_mode])

        exec_command: str | None = None
        if command_template:
            try:
                rendered = command_template.format(
                    node_id=_quote_arg(node_id, shell=shell),
                    segment_key=_quote_arg(segment_key, shell=shell),
                    shard_index=idx,
                    shard_total=len(resolved_shards),
                    stage=_quote_arg(stage, shell=shell),
                    prereg=_quote_arg(prereg_rel, shell=shell),
                )
            except (KeyError, ValueError, IndexError) as exc:
                raise UsageError(f"command 模板占位符非法: {exc}") from exc
            exec_command = f"exp-contract exec --run-id <RUN_ID> -- {rendered}"

        resume_argv = [
            "exp-contract",
            "resume",
            "--run-id",
            "<RUN_ID>",
            "--stage",
            stage,
            "--segment-key",
            segment_key,
        ]
        export_argv = ["exp-contract", "ledger", "export-inbox", "--node-id", node_id]
        merge_argv = ["exp-contract", "merge", "--inbox", f"runs/inbox/{node_id}.jsonl"]

        assignments.append(
            {
                "shard_index": idx,
                "shard_total": len(resolved_shards),
                "node_id": node_id,
                "stage": stage,
                "segment_key": segment_key,
                "run_argv": run_argv,
                "run_command": _format_command(run_argv, shell=shell),
                "exec_command": exec_command,
                "resume_argv": resume_argv,
                "resume_command": _format_command(resume_argv, shell=shell),
                "export_inbox_command": _format_command(export_argv, shell=shell),
                "merge_command": _format_command(merge_argv, shell=shell),
            }
        )

    plan_core = {
        "schema_version": PLAN_SCHEMA_VERSION,
        "generated_at_utc": _utc_iso(now),
        "shell": shell,
        "kind": kind,
        "prereg_path": prereg_rel,
        "prereg_sha256": check["prereg_sha256"],
        "expected_git_commit": check["expected_git_commit"],
        "stage": stage,
        "nodes": resolved_nodes,
        "assignments": assignments,
    }
    plan_core["plan_sha256"] = canonical_json_sha256(
        {k: v for k, v in plan_core.items() if k != "generated_at_utc"}
    )

    result: dict[str, Any] = {
        "ok": True,
        **plan_core,
        "check": check,
    }

    _assert_no_secrets(result, root_path="plan")

    if write_path is not None:
        target = Path(write_path)
        if not target.is_absolute():
            target = exp_root / target
        target.parent.mkdir(parents=True, exist_ok=True)
        atomic_write_json(target, result)
        try:
            result["plan_path"] = target.relative_to(exp_root).as_posix()
        except ValueError:
            result["plan_path"] = target.name

    return result
