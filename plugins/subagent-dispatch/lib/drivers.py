"""Carrier-neutral execution plans, drivers, and stream normalization (stdlib-only)."""

from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
from dataclasses import dataclass, field
from lib.state import StreamAccumulator, derive_terminal_state, initial_sidecar
from pathlib import Path
from typing import Any

from lib.fs import atomic_replace

VALID_MODES = ("A1", "A2", "B1", "B2", "ResumeA1", "ResumeB")
READ_ONLY_MODES = {"A1", "ResumeA1"}
WORKTREE_MODES = {"A2", "B2"}
RESUME_MODES = {"ResumeA1", "ResumeB"}

_SECRET_ENV_KEY = re.compile(r"(?i)(api[_-]?key|token|secret|password|credential)")
_GROK_A1_TOOLS = "read_file,grep,list_dir,lsp,search_tool,use_tool"
_GROK_EXEC_TOOLS = (
    "read_file,grep,list_dir,lsp,search_replace,write,run_terminal_cmd,"
    "get_task_output,kill_task,todo_write,search_tool,use_tool"
)
_GROK_RO_DENY = "write,edit,search_replace,apply_patch,run_terminal_cmd"
_GROK_DEFAULT_MAX_TURNS: dict[str, int] = {
    "A1": 80,
    "A2": 100,
    "B1": 120,
    "B2": 160,
    "ResumeA1": 50,
    "ResumeB": 60,
}

_CLAUDE_A1_TOOLS = "Read,Grep,Glob,LS"
_CLAUDE_EXEC_TOOLS = "Read,Grep,Glob,LS,Edit,MultiEdit,Write,Bash"
_CLAUDE_RO_DENY = "Write,Edit,MultiEdit,NotebookEdit,Bash,Task,Agent,WebFetch,WebSearch"
_CLAUDE_EXEC_DENY = "Task,Agent"
_CLAUDE_EFFORTS = {"low", "medium", "high", "xhigh", "max"}

_COMMON_ENV_KEYS = {
    "HTTP_PROXY", "HTTPS_PROXY", "ALL_PROXY", "NO_PROXY",
    "http_proxy", "https_proxy", "all_proxy", "no_proxy",
}
COMMON_ENV_KEYS = _COMMON_ENV_KEYS
_ALLOWED_ENV_KEYS = _COMMON_ENV_KEYS
_TIANSHU_DEFAULT_ENV = {
    "RIVET_TELEMETRY_LITE": "0",
    "RIVET_FRAME_TELEMETRY": "0",
    "RIVET_NO_CROSS_SESSION": "1",
    "RIVET_TRUST_PROJECT": "0",
    "RIVET_COMPUTER_USE": "0",
    "RIVET_LEAN": "1",
    "RIVET_SANDBOX": "0",
    "RIVET_HOOKS_DISABLED": "dream-distill,skill-distill,anchor-break-scout",
}
_TIANSHU_DEFAULT_MAX_TURNS: dict[str, int] = {
    "A2": 60,
    "B1": 80,
    "B2": 100,
    "ResumeB": 40,
}
_TIANSHU_INLINE_PROMPT_LIMIT = 1024
_STEP_A1_TOOLS = "read,grep,find,ls"
_STEP_A1_DENY = "write,edit,bash,powershell"
_STEP_THINKING = {"off", "minimal", "low", "medium", "high", "xhigh", "max"}

_THINKING_TYPES = {
    "thinking", "thinking_delta", "thinking_tokens", "reasoning", "agentthoughtchunk",
    "agent_thought_chunk", "thought", "thought_chunk", "thinking.delta",
}


def _thinking_marker(value: Any) -> str:
    return str(value or "").strip().lower()


def is_thinking_event(payload: dict[str, Any]) -> bool:
    """识别跨载体的纯 thinking 流事件；未知形状不会被当作进展。"""
    if not isinstance(payload, dict):
        return False
    etype = _thinking_marker(payload.get("type"))
    if etype in _THINKING_TYPES:
        return True
    for key in ("chunk_type", "event", "kind", "subtype"):
        marker = _thinking_marker(payload.get(key))
        if marker in _THINKING_TYPES or marker.startswith("thinking."):
            return True
    if etype == "stream_event":
        event = payload.get("event")
        if isinstance(event, dict):
            event_type = _thinking_marker(event.get("type"))
            content_block = event.get("content_block")
            delta = event.get("delta")
            if event_type in {"content_block_start", "content_block_delta", "content_block_stop"}:
                if isinstance(content_block, dict) and _thinking_marker(content_block.get("type")) in {"thinking", "red_thinking"}:
                    return True
                if isinstance(delta, dict) and _thinking_marker(delta.get("type")) in {"thinking_delta", "thinking"}:
                    return True
    if etype in {"message_update", "message_delta"}:
        for key in ("delta", "update"):
            child = payload.get(key)
            if isinstance(child, dict):
                marker = _thinking_marker(child.get("type"))
                if "thinking" in marker or "reasoning" in marker:
                    return True
    return False


def _is_progress_event_type(etype: Any) -> bool:
    name = _thinking_marker(etype)
    return name in {
        "user", "result", "agent_end", "system", "session", "tool_call",
        "tool_use", "tool_result", "phase", "worker", "turn_complete",
    } or name.startswith(("tool_call_", "tool_execution_"))


class DriverError(ValueError):
    """Raised when an execution plan or carrier configuration is invalid."""


class DependencyError(DriverError):
    """An external carrier executable is unavailable."""


def escape_cmd_argument(argument: str) -> str:
    """Quote one cmd.exe argument and neutralize its second-pass metacharacters."""
    # Double quotes keep cmd operators literal; %% blocks percent expansion and
    # /v:off blocks delayed ! expansion. Doubled quotes preserve embedded quotes.
    escaped = str(argument).replace("%", "%%").replace('"', '""')
    return f'"{escaped}"'


def resolve_executable(binary: str, *arguments: str) -> list[str]:
    from lib.baselines import load_baselines
    baseline = load_baselines()["carriers"].get(binary, {})
    driver = DRIVERS.get(binary)
    binary_name = getattr(driver, "binary", "") or baseline.get("binary", binary)
    aliases = getattr(driver, "binary_aliases", ()) or tuple(baseline.get("aliases", []))
    candidates = [binary_name, *aliases]
    resolved = next((path for candidate in candidates if (path := shutil.which(candidate))), None)
    if not resolved:
        aliases = "/".join(str(item) for item in candidates[1:])
        suffix = f"（或兼容别名 {aliases}）" if aliases else ""
        raise DependencyError(f"缺少载体二进制 {binary!r}{suffix}；请先安装对应 CLI 并确认已加入 PATH")
    if os.name == "nt" and Path(resolved).suffix.lower() in {".cmd", ".bat"}:
        command = " ".join(escape_cmd_argument(item) for item in (resolved, *arguments))
        # /s strips this outer quote pair, leaving each original argument quoted.
        return [os.environ.get("COMSPEC", "cmd.exe"), "/d", "/v:off", "/s", "/c", f'"{command}"']
    return [resolved, *arguments]


def command_line(argv: list[str]) -> str | list[str]:
    """Preserve a cmd /c command tail without list2cmdline re-quoting it."""
    if len(argv) == 6 and Path(argv[0]).name.lower() in {"cmd.exe", "comspec.exe"} and argv[4] == "/c":
        return subprocess.list2cmdline(argv[:5]) + " " + argv[5]
    return argv


class UnsafeModeError(DriverError):
    """Raised when a carrier cannot enforce a requested read-only/safety boundary."""


@dataclass(slots=True)
class ExecutionPlan:
    carrier: str
    mode: str
    slug: str
    out_dir: str
    model: str
    prompt_file: str = ""
    prompt_text: str = ""
    cwd: str = ""
    reasoning_effort: str = ""
    max_turns: int | None = None
    resume_session_id: str = ""
    json_schema: str = ""
    timeout_seconds: int = 1800
    extra_env: dict[str, str] = field(default_factory=dict)
    permission_mode: str = ""
    add_dir: str = ""

    def validate(self) -> None:
        if self.mode not in VALID_MODES:
            raise DriverError(f"无效模式 {self.mode!r}，允许: {', '.join(VALID_MODES)}")
        if not self.slug or "/" in self.slug or "\\" in self.slug or self.slug in {".", ".."}:
            raise DriverError(f"非法 slug: {self.slug!r}")
        if not self.out_dir:
            raise DriverError("必须指定 out_dir")
        if not self.model:
            raise DriverError("必须指定 model")
        if self.mode in RESUME_MODES and not self.resume_session_id:
            raise DriverError(f"{self.mode} 必须指定 resume_session_id")
        if not self.prompt_file and not self.prompt_text:
            raise DriverError("必须指定 prompt_file 或 prompt_text")
        if self.prompt_file and self.prompt_text:
            raise DriverError("prompt_file 与 prompt_text 不能同时指定")
        if self.permission_mode == "plan":
            raise UnsafeModeError("无头模式下无条件禁止 permission_mode=plan，请改用 A1 或 A2")
        if self.timeout_seconds <= 0:
            raise DriverError("timeout_seconds 必须为正整数")
        for key in self.extra_env:
            if _SECRET_ENV_KEY.search(key):
                raise UnsafeModeError(f"禁止在执行计划中嵌入凭据环境变量: {key}")
            allowed = _COMMON_ENV_KEYS | DRIVERS.get(self.carrier, CarrierDriver).allowed_env_keys
            if key not in allowed:
                raise DriverError(f"未登记的执行计划环境变量: {key}")


def _derived_paths(plan: ExecutionPlan) -> dict[str, str]:
    root = Path(plan.out_dir)
    jsonl = root / f"{plan.slug}.jsonl"
    return {
        "jsonl_path": str(jsonl),
        "debug_path": str(root / f"{plan.slug}.debug.log"),
        "status_path": str(root / f"{plan.slug}.jsonl.status.json"),
        "result_path": str(root / f"{plan.slug}.result.md"),
        "stderr_path": str(root / f"{plan.slug}.jsonl.stderr.log"),
    }


def _worktree_slug(plan: ExecutionPlan) -> str | None:
    if plan.mode == "A2":
        return f"verify-{plan.slug}"
    if plan.mode == "B2":
        return plan.slug
    return None


def _base_status(plan: ExecutionPlan, paths: dict[str, str]) -> dict[str, Any]:
    return initial_sidecar(plan, paths)


class CarrierDriver:
    """Base contract for external CLI carriers."""

    name: str = ""
    binary: str = ""
    binary_aliases: tuple[str, ...] = ()
    allowed_env_keys: set[str] = set()
    max_inline_prompt_bytes: int | None = None
    supports_native_worktree: bool = False
    supports_max_turns: bool = False
    supports_live_request: bool = False
    result_event_types: tuple[str, ...] = ("result",)

    def runtime_checks(self) -> list[dict[str, Any]]:
        from lib.baselines import load_baselines
        return list(load_baselines()["carriers"][self.name].get("runtime_checks", []))

    def stderr_patterns(self) -> tuple[str, ...]:
        from lib.baselines import load_baselines
        return tuple(load_baselines()["carriers"][self.name].get("stderr_patterns", []))

    def update_suppression_env(self) -> dict[str, str]:
        from lib.baselines import load_baselines
        suppression = load_baselines()["carriers"][self.name].get("update_suppression")
        return dict(suppression.get("env", {})) if suppression else {}

    def update_suppression_flag(self) -> str:
        from lib.baselines import load_baselines
        suppression = load_baselines()["carriers"][self.name].get("update_suppression")
        return str(suppression.get("flag", "")) if suppression else ""

    def is_result_event(self, event_type: Any) -> bool:
        from lib.baselines import load_baselines
        return event_type in load_baselines()["carriers"][self.name].get("result_event_types", [])

    def sniff(self, payload: dict[str, Any]) -> bool:
        from lib.baselines import load_baselines
        rule = load_baselines()["carriers"][self.name].get("sniff", {})
        return any(payload.get("type") in rule.get("any_type", []) for _ in [0]) or (
            bool(rule.get("any_key")) and rule["any_key"] in payload
        )

    def request_wrap_up(self, plan: ExecutionPlan, status: dict[str, Any] | None = None) -> bool:
        return False

    @staticmethod
    def _assistant_event(payload: dict[str, Any], out: dict[str, Any], *, pi_like: bool = False) -> None:
        message = payload.get("message")
        if not isinstance(message, dict) or message.get("role") != "assistant":
            return
        content = message.get("content")
        texts: list[str] = []
        has_thinking = False
        has_tool_use = False
        if isinstance(content, list):
            for block in content:
                if not isinstance(block, dict):
                    continue
                block_type = _thinking_marker(block.get("type"))
                if block_type == "text":
                    text = str(block.get("text", ""))
                    if text.strip():
                        texts.append(text)
                elif block_type in {"thinking", "red_thinking"}:
                    has_thinking = True
                elif block_type == "tool_use" or (pi_like and block_type == "toolcall"):
                    has_tool_use = True
        out["assistant_turn"] = True
        out["assistant_has_thinking"] = has_thinking
        out["assistant_has_tool_use"] = has_tool_use
        if texts:
            out["assistant_text"] = "\n".join(texts)
        if message.get("model"):
            out["model"] = message["model"]

    def build_spec(self, plan: ExecutionPlan) -> dict[str, Any]:
        raise NotImplementedError

    def normalize_event(self, payload: dict[str, Any]) -> dict[str, Any]:
        raise NotImplementedError

    def derive_status(self, plan: ExecutionPlan, lines: list[str], exit_code: int | None = None) -> dict[str, Any]:
        status = initial_sidecar(plan)
        accumulator = StreamAccumulator(self)
        for raw in lines:
            accumulator.apply(status, accumulator.consume(raw))
        state, updates = derive_terminal_state({
            **status, "process_exited": True, "raw_exit_code": exit_code,
        })
        status.update(updates)
        status["derived_state"] = state or "RUNNING"
        return status


class GrokDriver(CarrierDriver):
    """Reference driver targeting Grok Build headless CLI."""

    name = "grok"
    binary = "grok"
    supports_native_worktree = True
    supports_max_turns = True

    def build_spec(self, plan: ExecutionPlan) -> dict[str, Any]:
        plan.validate()
        if plan.add_dir:
            raise DriverError("无头 grok CLI 不支持 --add-dir，请改用 cwd")
        paths = _derived_paths(plan)
        argv: list[str] = ["grok", "-m", plan.model, "--output-format", "stream-json", "--include-partial-messages"]
        argv += ["--debug-file", paths["debug_path"]]
        if plan.mode in READ_ONLY_MODES:
            argv += [
                "--permission-mode", "bypassPermissions",
                "--tools", _GROK_A1_TOOLS,
                "--disallowed-tools", _GROK_RO_DENY,
                "--no-plan", "--no-memory", "--no-subagents",
            ]
        else:
            argv += ["--always-approve", "--tools", _GROK_EXEC_TOOLS, "--no-memory"]
            if plan.mode == "A2":
                argv += ["--no-plan", "--no-subagents"]
        argv += ["--disable-web-search"]
        wt = _worktree_slug(plan)
        if wt:
            argv += ["-w", wt]
        if plan.cwd:
            argv += ["--cwd", plan.cwd]
        if plan.reasoning_effort:
            argv += ["--reasoning-effort", plan.reasoning_effort]
        default_turns = _GROK_DEFAULT_MAX_TURNS[plan.mode]
        argv += ["--max-turns", str(plan.max_turns or default_turns)]
        if plan.resume_session_id:
            argv += ["-r", plan.resume_session_id]
        if plan.json_schema:
            argv += ["--json-schema", plan.json_schema]
        if plan.prompt_file:
            argv += ["--prompt-file", plan.prompt_file]
        else:
            argv += ["-p", plan.prompt_text]
        return {
            "carrier": self.name,
            "mode": plan.mode,
            "argv": argv,
            "env": dict(plan.extra_env),
            "pre_commands": [],
            "worktree_slug": wt,
            "paths": paths,
            "timeout_seconds": plan.timeout_seconds,
            "warnings": [],
            "stdin_mode": "devnull",
            "model_id": plan.model,
        }

    def normalize_event(self, payload: dict[str, Any]) -> dict[str, Any]:
        etype = payload.get("type")
        subtype = payload.get("subtype")
        out: dict[str, Any] = {
            "event_type": etype,
            "session_id": payload.get("session_id"),
            "model": payload.get("model"),
            "progress": False,
            "thinking": is_thinking_event(payload),
        }
        if self.is_result_event(etype):
            text = payload.get("result")
            is_err = bool(payload.get("is_error"))
            max_turns = (isinstance(subtype, str) and "max_turns" in subtype) or (
                is_err and isinstance(text, str) and bool(re.search(r"(?i)max.?turns", text))
            )
            out.update({
                "has_result": True,
                "progress": True,
                "is_error": is_err,
                "subtype": subtype,
                "num_turns": payload.get("num_turns"),
                "duration_ms": payload.get("duration_ms"),
                "max_turns_reached": max_turns,
                "result_text": text if isinstance(text, str) else "",
            })
        elif etype == "assistant":
            self._assistant_event(payload, out)
            out["progress"] = bool(out.get("assistant_has_tool_use") or out.get("assistant_text"))
            if not out["progress"]:
                out["thinking"] = bool(out["thinking"] or out.get("assistant_has_thinking"))
        elif etype == "error":
            msg = payload.get("message") or payload.get("error") or ""
            out["error_text"] = str(msg)
            if "permission" in str(msg).lower():
                out["permission_error"] = True
        if _is_progress_event_type(etype) and not out["thinking"]:
            out["progress"] = True
        return out


class ClaudeDriver(CarrierDriver):
    """Driver targeting Claude Code CLI (e.g., GLM via ANTHROPIC_BASE_URL)."""

    name = "claude"
    binary = "claude"
    allowed_env_keys = {"ANTHROPIC_BASE_URL", "ANTHROPIC_MODEL", "CLAUDE_CODE_USE_BEDROCK"}
    supports_native_worktree = True
    supports_max_turns = False

    def build_spec(self, plan: ExecutionPlan) -> dict[str, Any]:
        plan.validate()
        paths = _derived_paths(plan)
        warnings: list[str] = []
        argv: list[str] = [
            "claude", "-p",
            "--model", plan.model,
            "--output-format", "stream-json",
            "--verbose",
        ]
        if plan.mode in READ_ONLY_MODES:
            argv += [
                "--permission-mode", "bypassPermissions",
                "--tools", _CLAUDE_A1_TOOLS,
                "--allowedTools", _CLAUDE_A1_TOOLS,
                "--disallowedTools", _CLAUDE_RO_DENY,
            ]
        else:
            argv += [
                "--dangerously-skip-permissions",
                "--tools", _CLAUDE_EXEC_TOOLS,
                "--disallowedTools", _CLAUDE_EXEC_DENY,
            ]
        wt = _worktree_slug(plan)
        if wt:
            argv += ["-w", wt]
        if plan.reasoning_effort:
            effort = plan.reasoning_effort.lower()
            if effort in _CLAUDE_EFFORTS:
                argv += ["--effort", effort]
            else:
                warnings.append(f"claude 未支持 reasoning_effort={plan.reasoning_effort!r}，已忽略")
        if plan.max_turns:
            warnings.append("claude 无原生 --max-turns，需通过外层 lib/cli.py wait 与 timeout_seconds 兜底")
        if plan.resume_session_id:
            argv += ["-r", plan.resume_session_id]
        if plan.json_schema:
            argv += ["--json-schema", plan.json_schema]
        return {
            "carrier": self.name,
            "mode": plan.mode,
            "argv": argv,
            "cwd": plan.cwd or "",
            "env": dict(plan.extra_env),
            "pre_commands": [],
            "worktree_slug": wt,
            "paths": paths,
            "timeout_seconds": plan.timeout_seconds,
            "warnings": warnings,
            "stdin_mode": "prompt",
            "model_id": plan.model,
        }

    def normalize_event(self, payload: dict[str, Any]) -> dict[str, Any]:
        etype = payload.get("type")
        subtype = payload.get("subtype")
        out: dict[str, Any] = {
            "event_type": etype,
            "session_id": payload.get("session_id"),
            "model": payload.get("model"),
            "progress": False,
            "thinking": is_thinking_event(payload),
        }
        if self.is_result_event(etype):
            text = payload.get("result")
            is_err = bool(payload.get("is_error"))
            out.update({
                "has_result": True,
                "progress": True,
                "is_error": is_err,
                "subtype": subtype,
                "num_turns": payload.get("num_turns"),
                "duration_ms": payload.get("duration_ms"),
                "max_turns_reached": isinstance(subtype, str) and "max_turns" in subtype,
                "result_text": text if isinstance(text, str) else "",
            })
        elif etype == "assistant":
            self._assistant_event(payload, out)
            out["progress"] = bool(out.get("assistant_has_tool_use") or out.get("assistant_text"))
            if not out["progress"]:
                out["thinking"] = bool(out["thinking"] or out.get("assistant_has_thinking"))
        elif etype == "error":
            out["error_text"] = str(payload.get("error") or payload.get("message") or "")
        if _is_progress_event_type(etype) and not out["thinking"]:
            out["progress"] = True
        return out


class PiLikeDriver(CarrierDriver):
    """Shared base for pi-coding-agent compatible CLIs (Step-Code and future pi in #44)."""

    binary: str = ""
    supports_native_worktree = False
    supports_max_turns = False

    def build_spec(self, plan: ExecutionPlan) -> dict[str, Any]:
        plan.validate()
        paths = _derived_paths(plan)
        warnings: list[str] = []
        pre_commands: list[list[str]] = []
        wt = _worktree_slug(plan)
        effective_cwd = plan.cwd
        if wt:
            wt_dir = str(Path(plan.cwd or ".") / ".worktrees" / wt)
            pre_commands.append(["git", "worktree", "add", "--detach", wt_dir, "HEAD"])
            effective_cwd = wt_dir
            warnings.append(f"{self.name} 无原生 -w 参数；已生成外置 git worktree add pre_commands，协调器需在结束后清理")
        argv: list[str] = [self.binary, "-p", "--mode", "json", "--model", plan.model]
        if plan.mode in READ_ONLY_MODES:
            argv += ["--tools", _STEP_A1_TOOLS, "--exclude-tools", _STEP_A1_DENY]
            for tool in _STEP_A1_DENY.split(","):
                argv += ["--tool-override", f"{tool}=deny"]
            argv += ["--non-interactive-approval", "deny", "--non-interactive-denial", "terminate"]
        elif plan.mode in WORKTREE_MODES:
            # 隔离 worktree 中不传 --approval-mode auto，避免覆盖 STEP_PERMISSION_PRESET。
            argv += ["--non-interactive-approval", "allow", "--non-interactive-denial", "continue"]
        else:
            argv += ["--approval-mode", "auto", "--non-interactive-approval", "allow", "--non-interactive-denial", "continue"]
        if plan.reasoning_effort:
            level = plan.reasoning_effort.lower()
            if level in _STEP_THINKING:
                argv += ["--thinking", level]
            else:
                warnings.append(f"{self.name} 未支持 thinking={plan.reasoning_effort!r}，已忽略")
        if plan.max_turns:
            warnings.append(f"{self.name} 无原生 --max-turns，需通过外层 lib/cli.py wait 与 timeout_seconds 兜底")
        if plan.resume_session_id:
            argv += ["--resume", plan.resume_session_id]
        else:
            argv += ["--no-session"]
        if effective_cwd:
            argv += ["--cwd", effective_cwd]
        prompt = plan.prompt_text
        if plan.prompt_file:
            prompt = f"Read and follow all instructions in {plan.prompt_file}."
        argv += [prompt]
        return {
            "carrier": self.name,
            "mode": plan.mode,
            "argv": argv,
            "cwd": effective_cwd or "",
            "env": dict(plan.extra_env),
            "pre_commands": pre_commands,
            "worktree_slug": wt,
            "paths": paths,
            "timeout_seconds": plan.timeout_seconds,
            "warnings": warnings,
            "stdin_mode": "devnull",
            "model_id": plan.model,
        }

    def normalize_event(self, payload: dict[str, Any]) -> dict[str, Any]:
        etype = payload.get("type")
        out: dict[str, Any] = {
            "event_type": etype,
            "session_id": payload.get("session_id") or payload.get("sessionId"),
            "model": payload.get("model"),
            "progress": False,
            "thinking": is_thinking_event(payload),
        }
        if etype == "session":
            out["session_id"] = payload.get("id") or out["session_id"]
            out["progress"] = True
        elif etype == "message_end":
            msg = payload.get("message")
            if isinstance(msg, dict) and msg.get("role") == "assistant":
                self._assistant_event(payload, out, pi_like=True)
                out["progress"] = bool(out.get("assistant_has_tool_use") or out.get("assistant_text"))
                if not out["progress"]:
                    out["thinking"] = bool(out["thinking"] or out.get("assistant_has_thinking"))
        elif self.is_result_event(etype):
            status = str(payload.get("status") or "").lower()
            is_err = bool(payload.get("is_error")) or status in {"error", "failed", "aborted"}
            text = payload.get("result") or payload.get("output") or ""
            out.update({
                "has_result": True,
                "progress": True,
                "is_error": is_err,
                "subtype": payload.get("subtype") or status or etype,
                "num_turns": payload.get("num_turns"),
                "duration_ms": payload.get("duration_ms"),
                "max_turns_reached": "max_turns" in str(payload.get("subtype") or "").lower(),
                "result_text": text if isinstance(text, str) else "",
            })
        elif etype == "error":
            msg = str(payload.get("error") or payload.get("message") or "")
            out["error_text"] = msg
            if "denied" in msg.lower() or "permission" in msg.lower():
                out["permission_error"] = True
        elif etype == "tool_execution_end":
            not_executed = payload.get("notExecuted")
            result = payload.get("result")
            blocked = isinstance(not_executed, dict) and _thinking_marker(not_executed.get("kind")) == "blocked"
            terminated = isinstance(result, dict) and bool(result.get("terminate"))
            if blocked and terminated:
                out["blocked_terminated"] = True
                out["permission_error"] = True
                out["error_text"] = f"tool blocked ({not_executed.get('by') or 'sandbox'}): {payload.get('toolName') or ''}".strip()
        if _is_progress_event_type(etype) and not out["thinking"]:
            out["progress"] = True
        return out


class StepDriver(PiLikeDriver):
    """Driver targeting official Step-Code CLI (`step`)."""

    name = "step"
    binary = "step"
    allowed_env_keys = {"STEP_BASE_URL", "STEPCODE_DISABLE_PI_SERVICES", "STEP_PERMISSION_PRESET"}
    result_event_types = ("result", "agent_end")

    def build_spec(self, plan: ExecutionPlan) -> dict[str, Any]:
        spec = super().build_spec(plan)
        suppression_flag = self.update_suppression_flag()
        if suppression_flag:
            spec["argv"].insert(-1, suppression_flag)
        for key, value in self.update_suppression_env().items():
            spec["env"].setdefault(key, value)
        if plan.mode in WORKTREE_MODES:
            spec["env"].setdefault("STEP_PERMISSION_PRESET", "full-access")
        provider = plan.model.split("/", 1)[0] if "/" in plan.model else "step"
        spec["warnings"].append(
            f"运行前可执行只读鉴权探测: step auth check --provider {provider} --json --no-refresh"
        )
        spec["warnings"].append(
            "Windows 非交互调用 step -p 必须关闭 stdin (stdin=DEVNULL)，否则可能等待 EOF 挂起"
        )
        spec["stdin_mode"] = "devnull"
        return spec


class TianshuDriver(CarrierDriver):
    """Driver targeting tianshu-harness (`tianshu` / `rivet` CLI)."""

    name = "tianshu"
    binary = "tianshu"
    binary_aliases = ("rivet",)
    max_inline_prompt_bytes = _TIANSHU_INLINE_PROMPT_LIMIT
    allowed_env_keys = {
        "RIVET_HOME", "RIVET_CONFIG_PATH", "RIVET_TOOL_PRESET", "RIVET_HEADLESS_MAX_TURNS",
        "RIVET_STREAM_RESULT_MAX", "RIVET_TELEMETRY_LITE", "RIVET_FRAME_TELEMETRY",
        "RIVET_NO_CROSS_SESSION", "RIVET_TRUST_PROJECT", "RIVET_NO_UPDATE_CHECK",
        "RIVET_COMPUTER_USE", "RIVET_LEAN", "RIVET_SANDBOX", "RIVET_HOOKS_DISABLED",
    }
    supports_native_worktree = False
    supports_max_turns = True
    supports_live_request = False

    def build_spec(self, plan: ExecutionPlan) -> dict[str, Any]:
        plan.validate()
        if plan.mode in READ_ONLY_MODES:
            raise UnsafeModeError(
                "tianshu 无头 CLI 缺乏强制只读工具隔离参数，无法保证 A1/ResumeA1 只读硬边界；"
                "请改用隔离 worktree 模式 A2 或支持硬只读的载体（grok/claude/step）"
            )
        if plan.add_dir:
            raise DriverError("无头 tianshu CLI 不支持 --add-dir，请改用 cwd")
        paths = _derived_paths(plan)
        warnings: list[str] = []
        pre_commands: list[list[str]] = []
        wt = _worktree_slug(plan)
        effective_cwd = plan.cwd
        if wt:
            wt_dir = str(Path(plan.cwd or ".") / ".worktrees" / wt)
            pre_commands.append(["git", "worktree", "add", "--detach", wt_dir, "HEAD"])
            effective_cwd = wt_dir
            warnings.append("tianshu 无原生 -w 参数；已生成外置 git worktree add pre_commands，协调器需在结束后清理")

        argv: list[str] = [self.binary]
        if ":" in plan.model:
            provider, model_id = plan.model.split(":", 1)
            if provider.strip() and model_id.strip():
                argv += ["--provider", provider.strip(), "--model", model_id.strip()]
            else:
                argv += ["--model", plan.model]
        else:
            argv += ["--model", plan.model]

        profile = "subagent-headless" if plan.mode in WORKTREE_MODES else "lean"
        argv += ["--profile", profile, "--stream-json", "--result-details"]
        if plan.mode in WORKTREE_MODES:
            argv += ["--dangerously-skip-permissions"]
        else:
            warnings.append(
                f"{plan.mode} 未透传 --dangerously-skip-permissions；无头模式下触发审批将直接拦截并返回 blocked"
            )

        if plan.resume_session_id:
            argv += ["-r", plan.resume_session_id]
        else:
            argv += ["--new"]

        if plan.reasoning_effort:
            warnings.append(
                f"tianshu CLI 不支持 --reasoning-effort={plan.reasoning_effort!r}，推理档位由 provider/model 配置决定，已忽略"
            )
        if plan.json_schema:
            warnings.append("tianshu CLI 不支持 --json-schema，已忽略")

        stage_prompt_file: dict[str, str] | None = None
        if plan.prompt_file:
            base_cwd = Path(plan.cwd or ".").resolve()
            target_cwd = Path(effective_cwd).resolve() if effective_cwd else base_cwd
            raw_prompt = Path(plan.prompt_file)
            resolved_prompt = (base_cwd / raw_prompt).resolve() if not raw_prompt.is_absolute() else raw_prompt.resolve()
            if resolved_prompt.is_relative_to(target_cwd):
                rel_prompt = resolved_prompt.relative_to(target_cwd).as_posix()
                prompt = f"Read and follow all instructions in {rel_prompt}."
            else:
                staged_rel = f".subagent-dispatch/{raw_prompt.name}"
                stage_prompt_file = {
                    "src": str(resolved_prompt),
                    "dst": str(target_cwd / ".subagent-dispatch" / raw_prompt.name),
                }
                prompt = f"Read and follow all instructions in {staged_rel}."
        else:
            prompt = plan.prompt_text
            if len(prompt) > _TIANSHU_INLINE_PROMPT_LIMIT or "\n" in prompt or "\r" in prompt:
                warnings.append(
                    "tianshu -p 仅接受 argv 字符串；正式 run 将把长/多行 prompt 落盘到 .work/<slug>.merged.prompt.md 并以短引导语传递"
                )
        argv += ["-p", prompt]

        env = dict(plan.extra_env)
        for key, value in _TIANSHU_DEFAULT_ENV.items():
            env.setdefault(key, value)
        for key, value in self.update_suppression_env().items():
            env.setdefault(key, value)
        if "RIVET_HEADLESS_MAX_TURNS" not in env:
            default_turns = _TIANSHU_DEFAULT_MAX_TURNS.get(plan.mode, 60)
            env["RIVET_HEADLESS_MAX_TURNS"] = str(plan.max_turns or default_turns)

        result_spec: dict[str, Any] = {
            "carrier": self.name,
            "mode": plan.mode,
            "argv": argv,
            "cwd": effective_cwd or "",
            "env": env,
            "pre_commands": pre_commands,
            "worktree_slug": wt,
            "paths": paths,
            "timeout_seconds": plan.timeout_seconds,
            "warnings": warnings,
            "stdin_mode": "devnull",
            "model_id": plan.model,
        }
        if stage_prompt_file is not None:
            result_spec["stage_prompt_file"] = stage_prompt_file
        return result_spec

    @staticmethod
    def _compact_outcome(outcome: dict[str, Any]) -> dict[str, Any]:
        fields = (
            "status", "verification", "completedTools", "failedTools",
            "partialTools", "modelRetries", "reason",
        )
        return {key: outcome[key] for key in fields if key in outcome and outcome[key] is not None}

    def normalize_event(self, payload: dict[str, Any]) -> dict[str, Any]:
        etype = payload.get("type")
        subtype = payload.get("subtype")
        out: dict[str, Any] = {
            "event_type": etype,
            "session_id": payload.get("session_id"),
            "model": payload.get("model"),
            "progress": False,
            "thinking": is_thinking_event(payload),
        }
        if etype == "system":
            if subtype == "init" or payload.get("session_id"):
                out["progress"] = True
        elif etype == "text_delta":
            text = payload.get("text")
            if isinstance(text, str) and text:
                out["text_delta"] = text
                out["progress"] = True
        elif etype == "thinking_delta":
            out["thinking"] = True
            out["progress"] = False
        elif etype == "tool_use":
            out["progress"] = True
        elif etype == "tool_result":
            out["progress"] = True
            if payload.get("isError"):
                msg = str(payload.get("result") or "")
                if msg:
                    out["error_text"] = msg
                if any(token in msg.lower() for token in ("permission", "approval", "blocked", "denied")):
                    out["permission_error"] = True
        elif etype == "phase":
            out["progress"] = True
            reason = str(payload.get("reason") or "")
            if payload.get("phase") == "stop-reason" and re.search(r"(?i)max[_ -]?turns|turn[_ -]?limit", reason):
                out["max_turns_reached"] = True
        elif etype == "worker":
            out["progress"] = True
            worker_status = _thinking_marker(payload.get("status"))
            if worker_status == "blocked":
                out["permission_error"] = True
                out["error_text"] = str(payload.get("failure_reason") or "worker blocked")
        elif etype == "turn_complete":
            out["assistant_turn"] = True
            out["progress"] = True
            turn = payload.get("turn")
            if isinstance(turn, int) and not isinstance(turn, bool) and turn > 0:
                out["turn"] = turn
        elif etype == "error":
            msg = str(payload.get("error") or payload.get("message") or "")
            out["error_text"] = msg
            if any(token in msg.lower() for token in ("permission", "approval", "blocked", "denied")):
                out["permission_error"] = True
        elif self.is_result_event(etype):
            raw_outcome = payload.get("outcome")
            outcome = raw_outcome if isinstance(raw_outcome, dict) else None
            outcome_status = _thinking_marker(outcome.get("status")) if outcome else ""
            raw_result = payload.get("result") if isinstance(payload.get("result"), str) else ""
            outcome_answer = str(outcome.get("answer") or "") if outcome else ""
            reason_text = str(outcome.get("reason") or "") if outcome else ""
            is_err = bool(payload.get("is_error")) or _thinking_marker(subtype) == "error"
            if outcome_status:
                is_err = is_err or outcome_status != "completed"
            max_turns = ("max_turns" in _thinking_marker(subtype)) or bool(
                re.search(r"(?i)max[_ -]?turns|turn[_ -]?limit", reason_text or raw_result)
            )
            result_text = raw_result
            if outcome_answer.strip() and (not result_text.strip() or result_text.strip() == f"Run {outcome_status}"):
                result_text = outcome_answer
            out.update({
                "has_result": True,
                "progress": True,
                "is_error": is_err,
                "subtype": outcome_status or subtype,
                "num_turns": payload.get("num_turns"),
                "duration_ms": payload.get("duration_ms"),
                "max_turns_reached": max_turns,
                "result_text": result_text,
            })
            if outcome is not None:
                out["outcome"] = self._compact_outcome(outcome)
            if outcome_status == "blocked":
                out["permission_error"] = True
                out["blocked_terminated"] = True
                out["error_text"] = reason_text or raw_result or "Run blocked"
            elif is_err:
                out["error_text"] = reason_text or raw_result or (f"Run {outcome_status}" if outcome_status else "Run error")
        if _is_progress_event_type(etype) and not out["thinking"]:
            out["progress"] = True
        return out


DRIVERS: dict[str, CarrierDriver] = {
    "grok": GrokDriver(),
    "claude": ClaudeDriver(),
    "step": StepDriver(),
    "tianshu": TianshuDriver(),
}


def get_driver(carrier: str) -> CarrierDriver:
    driver = DRIVERS.get(carrier)
    if driver is None:
        raise DriverError(f"不支持的载体 {carrier!r}，允许: {', '.join(sorted(DRIVERS))}")
    return driver


def normalize_jsonl_file(
    carrier: str,
    jsonl_path: str | Path,
    *,
    slug: str = "",
    mode: str = "A1",
    model: str = "unknown",
    exit_code: int | None = None,
    out_status_path: str | Path | None = None,
) -> dict[str, Any]:
    path = Path(jsonl_path)
    lines = path.read_text(encoding="utf-8", errors="replace").splitlines() if path.is_file() else []
    derived_slug = slug or path.name.removesuffix(".jsonl")
    plan = ExecutionPlan(
        carrier=carrier,
        mode=mode if mode in VALID_MODES else "A1",
        slug=derived_slug,
        out_dir=str(path.parent),
        model=model,
        prompt_text="(normalize-only)",
    )
    status = get_driver(carrier).derive_status(plan, lines, exit_code=exit_code)
    status["jsonl_path"] = str(path)
    if out_status_path:
        dest = Path(out_status_path)
        dest.parent.mkdir(parents=True, exist_ok=True)
        tmp = dest.with_suffix(dest.suffix + ".tmp")
        try:
            tmp.write_text(json.dumps(status, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
            atomic_replace(tmp, dest)
        finally:
            tmp.unlink(missing_ok=True)
    return status
