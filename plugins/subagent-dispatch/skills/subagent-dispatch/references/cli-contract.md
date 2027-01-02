# CLI 契约

入口：`python -S <PLUGIN_ROOT>/lib/cli.py`。Python 3.11+ 标准库；`guard` 热路径不加载 `tomllib`、`urllib` 或 `subprocess`。业务子命令均支持 `--json`。

## 输出与退出码

`--json` 成功输出 `{"status":"ok","data":...}`；失败输出 `{"status":"error","error":{"code":"...","message":"...","details":...}}`，`stdout` 始终只有一个 JSON 对象（调用方解析 JSON 时仅读取 `stdout`）。`run` 默认向 `stderr` 输出脱敏的低频进度摘要行（启动、首事件、每 15 秒、`result`/`error`、终态各一行，可用 `--quiet` 关闭）；`--dry-run` 不输出进度行。非 JSON 模式输出简要文本，错误写 stderr。`guard` 例外：始终向 stdout 输出裸决策 JSON 并退出 0。

| 退出码 | 含义 |
| --- | --- |
| 0 | 成功、全部终态、guard 正常完成 |
| 2 | 用法、配置、输入、技能歧义或前置条件错误 |
| 3 | 执行终态异常、无有效提取内容、契约校验失败 |
| 4 | 等待或执行超时 |
| 5 | 外部依赖、UGW、鉴权或内部错误 |

## 子命令

| 命令 | 关键参数 | 行为 |
| --- | --- | --- |
| `models` | `--offline`、`--capability`、`--tag`、`--harness`、`--available-only` | 合并本地与 UGW profiles |
| `doctor` | `--check-drift`、`--smoke`、可选 `--carrier` / `--model` | 默认只读检查配置、UGW、主/兜底载体与鉴权；显式选项启用本地版本快照或无头契约探针 |
| `run` | `--model`、可选 `--harness`、`--mode`、`--slug`、`--dir`、`--task-summary`、`--skill`（可重复）/ `--no-skill`、`--prompt-file` / `--prompt-text`、`--dry-run`、`--allow-dirty`、`--allow-drift`、`--resume`、`--timeout-seconds`、`--soft-timeout-ratio`、`--quiet`、thinking/日志阈值 | 唯一执行入口；技能参数必须二选一；默认向 stderr 输出低频进度行 |
| `plan` | `--model`、可选 `--carrier` / `--harness`、模式与 prompt 参数 | 构建纯数据 ExecutionPlan；未传 `--carrier` 时按模型配置与 `--harness` 推导载体与载体模型 |
| `extract` | `--jsonl` 或 `--dir` + `--slug`、`--out` | 写 Markdown 元数据与最终结果 |
| `status` | `--dir`、`--names`、`--stall-seconds`、thinking/日志阈值 | 只读状态快照 |
| `report` | `--dir`、可选 `--names`、`--format markdown/json`、可选 `--out`、`--stall-seconds`、thinking/日志阈值 | 只读汇总载体、模型、协作任务与验收风险；默认 Markdown，支持 JSON 与原子落盘 |
| `wait` | `status` 参数 + `--poll-seconds`、`--max-wait-seconds`、`--tail-lines` | 并发等待；0/3/4 对应全部终态/部分异常/超时 |
| `audit-stop` | 可选 `--dir`、`--names`、thinking/日志阈值 | 审计活跃任务；默认扫描 `.work` 与默认产物运行目录 |
| `validate-handoff` | `--kind`、`--file`、可选 `--write-atomic` | 四类结构化交接校验与受控原子落盘 |
| `normalize-stream` | `--carrier`、`--jsonl`、`--exit-code`、`--out-status` | 跨载体状态归一化 |
| `guard` | 可选 `--event`、兼容 `--json` | stdin 读取规范化 Hook 请求，输出裸决策 |

`run --list-skills --json` 仅列出技能池。模式为 `A1`、`A2`、`B1`、`B2`、`ResumeA1`、`ResumeB`；恢复模式要求 `--resume`。

`--skill` 支持重复传入多个值，按传入顺序依次解析并拼接注入到 `.work/<slug>.merged.prompt.md`；多个写法解析到同一技能路径时按路径去重，仅注入一次。不支持逗号分隔：`--skill A,B` 会被解析为单个名为 `A,B` 的技能并通常报未找到（退出码 2）。`--skill` 与 `--no-skill` 必须二选一，同时传入返回退出码 2。

`run --task-summary` 记录该子任务协作主会话承担的简短描述，不替代完整 prompt；落盘前统一脱敏并截断为 300 字符。

```powershell
python -S <PLUGIN_ROOT>/lib/cli.py run --model <model-id> --mode A2 --slug <slug> `
  --skill alpha --skill sample-plugin/beta --prompt-file <prompt.md> --json
```

默认产物为 `<cwd>/skills-output/subagent-dispatch/subagent-dispatch/<YYYYMMDD-HHMMSS>/`。侧车为 `<slug>.jsonl.status.json`，原始流为 `<slug>.jsonl`，stderr 为 `<slug>.jsonl.stderr.log`，结果为 `<slug>.result.md`，合并 prompt 为 `.work/<slug>.merged.prompt.md`。

状态：`MISSING`、`STARTING`、`RUNNING`、`STALLED`、`THINKING_RUNAWAY`、`DONE_OK`、`DONE_ERR`、`DONE_UNVERIFIED`、`MAX_TURNS_REACHED`、`PROMPT_ACK_TIMEOUT`、`ABORTED_NO_RESULT`。`THINKING_RUNAWAY` 是活跃异常态，不是终态；`wait` 遇到它返回 `PARTIAL_ANOMALY`（3）。提取回退状态为 `INCOMPLETE_ASSISTANT_FALLBACK`。

## 派发完成汇报

`report --dir <run-dir>` 自动发现 `*.jsonl.status.json`；可用 `--names a,b` 限定任务。它复用 `monitor.status_one()` 的状态、告警与耗时事实源，只读侧车并聚合任务数、终态/活跃/异常数、载体与模型分布、兜底切换、漂移放行、耗时、告警和 worktree 风险。目录不存在、无匹配任务或侧车损坏时返回空任务或兼容默认值；显式非法任务名返回退出码 2。

默认输出简体中文 Markdown，注明 harness 指外部执行载体而非 Hook 宿主适配器。`--format json` 输出纯 JSON 对象；`--json` 输出标准信封并在 `data.markdown` 附带 Markdown。`--out <path>` 使用原子写入（禁止写入 `*.jsonl.status.json` 侧车文件）：默认写 Markdown，`--format json` 或 `--json` 时写 JSON，返回数据的 `out_path` 记录目标路径。有效汇报始终退出 0，不因任务异常或未核验终态改变退出码。

汇报不读取或输出原始 JSONL、prompt 全文或 thinking 内容；所有字符串统一脱敏。`has_incomplete_or_unverified=true` 表示存在 `DONE_UNVERIFIED`、`DONE_ERR`、`ABORTED_NO_RESULT`、`MAX_TURNS_REACHED`、`PROMPT_ACK_TIMEOUT`、`MISSING` 或 `INCOMPLETE_FALLBACK`，不能据此宣称已完成验收。

新侧车新增可选追溯字段：`reasoning_effort`、`primary_harness`、`fallback_used`、`task_summary`、`skills` 与 `malformed_lines`（记录 JSONL 事件流中损坏且未计入 `event_count` 的行数；终态非 `DONE_OK` 且 `malformed_lines > 0`、`last_error` 为空时自动写入可读诊断提示）。旧侧车缺少这些字段时兼容为 `null` / 空列表 / `0`；当主载体与实际载体均存在时，可推导 `fallback_used = carrier != primary_harness`。`audit-stop --dir` 额外返回只读的 `terminal_count`（未发现可审计任务时为 `null`；统计含视为无活跃进程的 `MISSING`），不改变 `active_tasks` 结构或 `guard` 的 Stop 决策契约。

## 心跳、进展与 thinking 阈值

`run`、`status`、`wait`、`audit-stop` 均接受以下正数参数（chunk 与字节阈值必须为整数）；非正数返回退出码 2：

| 参数 | 默认值 | 含义 |
| --- | --- | --- |
| `--thinking-stall-seconds` | `600` | 当前连续 thinking 时长达到该秒数时报告 `THINKING_RUNAWAY` |
| `--thinking-stall-chunks` | `100000` | 当前连续 thinking chunk 数达到该值时报告 `THINKING_RUNAWAY` |
| `--log-bytes-limit` | `268435456` | JSONL 与 stderr 实际/侧车累计字节总和超过 256 MiB 时追加 `LOG_BLOAT` 告警 |

新侧车包含 `last_heartbeat_at`（任意 stdout 行到达时间）与 `last_progress_at`（仅有效语义进展刷新）。`status.idle_seconds` 按 `last_progress_at` 计算，`heartbeat_idle_seconds` 按 JSONL/debug mtime 与 `last_heartbeat_at` 的最大值计算；纯 thinking 或未知心跳不会重置进展 idle。当 `heartbeat_idle_seconds < stall_seconds` 且当前处于活跃 thinking 段（`thinking.since_at` 非空且未达 `--thinking-stall-seconds` / `--thinking-stall-chunks`）时，`status` / `wait` 保持 `RUNNING` 而不会在 180 秒提前误报 `STALLED`；跨越 thinking 阈值后直接转为 `THINKING_RUNAWAY`。旧侧车没有 `last_heartbeat_at`，继续沿用历史 `max(all activity)` 行为。

侧车 `thinking` 记录当前/最大/累计 thinking 时长与 chunk 数、分段数和 `since_at`；`log_bytes` 分别记录 JSONL 与 stderr 字节数。`status` / `wait` 返回 `alerts`、`thinking`、`log_bytes`、`runtime_seconds`，新侧车还返回 `heartbeat_idle_seconds`。其中 `alerts` 中的 `THINKING_RUNAWAY` 为高水位标记（一旦单段跨过阈值，后续恢复进展仍保留以留存证据，而活跃态 `state` 仅在当前段超限且心跳未停滞时报告 `THINKING_RUNAWAY`）。`run` 进度行追加 `think=<秒>s/<chunk>c`，`--quiet` 仍完全关闭进度行。wall-clock `--timeout-seconds` 始终优先生效，超时退出 4 并写 `ABORTED_NO_RESULT`。

## 两段式超时（80% 软阈值告警）

`run` 接受 `--soft-timeout-ratio`（默认 `0.8`，必须满足 `0 <= x < 1`，`0` 表示禁用；越界或 `nan` 返回退出码 2）。未传 `--timeout-seconds` 时沿用模型配置 `timeout_sec`（缺省 1800）。

侧车新增字段：`timeout_seconds`、`soft_timeout_ratio`、`soft_timeout_warned`（默认 `false`）、`soft_timeout_at`（默认 `null`，UTC ISO 时间戳）、`soft_timeout_delivery`（启用时为 `sidecar+stderr+wait-alert`，禁用时为 `disabled`）。

软阈值在轮询循环中与 thinking 阈值检测正交执行：当 `soft_timeout_ratio > 0`、子进程仍在运行、尚未收到 result 且 `elapsed >= timeout_seconds * soft_timeout_ratio` 时，仅一次性置 `soft_timeout_warned=true` 并记录 `soft_timeout_at`，立即刷新侧车；非 `--quiet` 时向 stderr 输出含 `SOFT_TIMEOUT` 的进度告警行。软阈值不终止进程、不重复触发；只有到达硬上限才终止进程树并写 `ABORTED_NO_RESULT` / `timed_out=true`，退出 4，同时保留 `soft_timeout_*` 字段以区分是否曾触发软阈值。

诚实约束：当前 `grok`、`claude`、`step`、`tianshu` 四个载体的 `CarrierDriver.supports_live_request` 均为 `false`，不支持运行中实时注入指令；软阈值仅做侧车记录、stderr 告警与 `status` / `wait` 的 `SOFT_TIMEOUT` 告警，不会向子代理注入任何指令。驱动基类预留 `request_wrap_up()` 扩展点供后续支持实时注入的载体实现。

`alerts` 中的 `SOFT_TIMEOUT` 为高水位证据留存标记：活跃任务携带该告警时 `wait` 返回 `PARTIAL_ANOMALY`（3）；任务已终态 `DONE_OK` 时 `wait` 仍返回 `ALL_TERMINAL`（0），并在结果任务行的 `alerts` 中保留 `SOFT_TIMEOUT`。

## 配置 Schema

路径：`SUBAGENT_DISPATCH_CONFIG` > `~/.config/subagent-dispatch/config.toml`。未知顶层键、未知模型子键均拒绝；密钥不出现在对象序列化或错误消息中。

```toml
[ugw]
base_url = "https://ugw.example.invalid"
api_key = "${UGW_API_KEY}"
# api_key_file = "${UGW_API_KEY_FILE}"
timeout_sec = 10

[models.coding]
harness = "grok"
carrier_model = "coding-model"
# fallback_harness = "grok"
# fallback_carrier_model = "coding-model"
source = "ugw"
tags = ["coding", "review"]
default_effort = "high"
timeout_sec = 1800
efforts = { medium = ["coding"], high = ["review", "arch"] }
# auth_check = ["step", "auth", "check", "--json"]
notes = "Local binding and fallback capabilities."
```

`ugw.base_url` 必填且仅接受 HTTP(S)，尾部斜杠去除。`api_key` 与 `api_key_file` 可并存，非空 `api_key` 优先；文件支持 `~`、读取后 strip、上限 64KB。`timeout_sec` 默认 10 秒。

每个 `[models.<id>]` 必须提供 `harness: grok|claude|step|tianshu`。`carrier_model` 缺省为模型 ID（`tianshu` 支持 `provider:model` 形式并自动拆分为 `--provider` 与 `--model`）；可选配置 `fallback_harness: grok|claude|step|tianshu` 与 `fallback_carrier_model`（未显式给定时默认等于 `carrier_model`；仅配置 `fallback_carrier_model` 而未配置 `fallback_harness` 报配置错误退出 2）。`run` 与未传 `--carrier` 的 `plan` 接受 `--harness <h>` 显式覆写：命中主 `harness` 使用 `carrier_model`，命中 `fallback_harness` 使用 `fallback_carrier_model` 并加载对应 `[harnesses.<effective_harness>.env]`，否则退出 2 并列出允许的主/兜底载体。`source` 缺省 `ugw`，`direct` 表示直连本机 Harness。`tags` 与 `efforts` 为离线能力兜底；`default_effort` 与正整数 `timeout_sec`（默认 1800）提供本地兜底；`auth_check` 是只读探活命令数组；`notes` 为说明。可选 `[harnesses.<harness>.env]` 允许按载体注入非密钥白名单环境变量（如 `HTTPS_PROXY`、`NO_PROXY`、`ANTHROPIC_BASE_URL`、`RIVET_HOME`、`RIVET_CONFIG_PATH`、`RIVET_TOOL_PRESET`、`RIVET_HEADLESS_MAX_TURNS`、`RIVET_STREAM_RESULT_MAX`、`RIVET_TELEMETRY_LITE`、`RIVET_FRAME_TELEMETRY`、`RIVET_NO_CROSS_SESSION`、`RIVET_TRUST_PROJECT`、`RIVET_NO_UPDATE_CHECK`、`RIVET_COMPUTER_USE`、`RIVET_LEAN`、`RIVET_SANDBOX`、`RIVET_HOOKS_DISABLED`、`STEP_PERMISSION_PRESET`），命令行 `--env` 优先级更高，密钥类键名被硬拒绝。

### `tianshu` 载体契约与平台边界

- **依赖与健康检查**：`doctor` 同时收集所有模型的主 `harness` 与 `fallback_harness`（去重排序）；涉及 `tianshu` 时探测 `tianshu`（缺失时回退兼容别名 `rivet`）可执行文件，强制校验 `Node.js ^24.22.1 || ^26.12.1`（优先探测与 `tianshu` 同目录的 sibling `node.exe`/`node`），并只读检查 `<RIVET_HOME>/profiles/subagent-headless.json` 是否存在且 `agent.approval == "dangerously-skip-permissions"`（`RIVET_HOME` 优先取 `[harnesses.tianshu.env].RIVET_HOME`，其次环境变量 `RIVET_HOME`，否则 Windows `%LOCALAPPDATA%\.rivet` / 非 Windows `~/.rivet`；不自动写盘，不合规退出码 5）。
- **精简配置与副作用隔离**：`TianshuDriver.build_spec()` 在 `A2` / `B2` 模式注入 `--profile subagent-headless`，在 `B1` / `ResumeB` 保持 `--profile lean`，并通过 `setdefault` 注入 `RIVET_TELEMETRY_LITE=0`、`RIVET_FRAME_TELEMETRY=0`、`RIVET_NO_CROSS_SESSION=1`、`RIVET_TRUST_PROJECT=0`、`RIVET_NO_UPDATE_CHECK=1`、`RIVET_COMPUTER_USE=0`、`RIVET_LEAN=1`、`RIVET_SANDBOX=0`、`RIVET_HOOKS_DISABLED=dream-distill,skill-distill,anchor-break-scout`（调用方通过 `[harnesses.tianshu.env]` 或 `--env` 显式设置时优先生效）。
- **只读硬边界**：`tianshu` 无头模式缺少命令行只读工具隔离参数，`A1` / `ResumeA1` 显式抛出 `UnsafeModeError`（退出码 2），严禁静默降级为可写；需只读验证评审时使用隔离 worktree 模式 `A2` 或通过 `--harness grok` 切至支持硬只读的载体。
- **模式与审批**：`A2` / `B2` 生成外置 `git worktree add --detach` 前置命令并均在隔离 worktree 内透传 `--dangerously-skip-permissions`（避免 `A2` 复现与验证命令因无头审批误报 `blocked`）；`B1` / `ResumeB` 不透传该参数，保留无头 `onApprovalRequired -> false` 的受阻拦截语义并在 `warnings` 提示。新会话传 `--new`，恢复传 `-r <session-id>`；默认轮数上限为 `A2=60`、`B1=80`、`B2=100`、`ResumeB=40`，通过 `RIVET_HEADLESS_MAX_TURNS` 注入。
- **Worktree 越权与残留观测**：对于非原生 worktree 载体（`step` / `tianshu`），Runner 在 `pre_commands` 建好 worktree 后记录初始 `HEAD` SHA 与初始 `.rivet` 存在状态，子进程结束后核对当前 `HEAD` 与 `.rivet` 目录，向侧车写入 `worktree_head_changed`（`bool`）、`worktree_rivet_dirty`（`bool`）与 `worktree_rivet_cleaned`（`bool`）；若 `.rivet` 为运行期新产生且未被 Git 跟踪则自动删除。若 `worktree_head_changed=true` 则向 `warnings` 追加越权提交告警。

### `step` 权限预设边界

- `A1` / `ResumeA1` 保持硬只读参数不变（`--non-interactive-approval deny --non-interactive-denial terminate`）。
- `A2` / `B2` 隔离 worktree 模式**不传 `--approval-mode auto`**（避免覆盖环境变量预设），保留 `--non-interactive-approval allow --non-interactive-denial continue` 并通过 `setdefault` 注入 `STEP_PERMISSION_PRESET=full-access`（允许调用方显式覆写）。
- `B1` / `ResumeB` 原地修改模式保留 `--approval-mode auto --non-interactive-approval allow --non-interactive-denial continue`，严禁默认注入 `STEP_PERMISSION_PRESET=full-access`。
- **事件流、摘要与提取**：固定携带 `--stream-json --result-details`；归一化覆盖 `system`/`init`、`text_delta`、`thinking_delta`（接入 `THINKING_RUNAWAY`）、`tool_use`、`tool_result`、`phase`、`worker`、`turn_complete`、`error`、`result`（含 `outcome`：`completed` 映射 `DONE_OK`，`partial` / `failed` / `incomplete` / `blocked` / `cancelled` 或非零退出码映射 `DONE_ERR`，`blocked` 置 `permission_error=true`）。`run --json` 顶层摘要 `run.outcome` 同步暴露结构化 `outcome`（含非 `DONE_OK` 终态）。`extract` 自动输出 `- Outcome:` 摘要并脱敏，无 `result` 时拼接 `text_delta` 回退 `INCOMPLETE_ASSISTANT_FALLBACK`。
- **技能与长 Prompt**：沿用本插件 `--skill` / `--no-skill` 正文注入，不依赖 `tianshu` 原生插件或 `.claude/skills/` 扫描。`prompt_file` 以及 `run` 中超长（>1024 字符）或含换行的 `prompt_text` 统一落盘为 `.work/<slug>.merged.prompt.md`；若该文件位于目标 `cwd`（如 `A2`/`B2` 隔离 worktree）之外，Runner 会在启动前将其临时暂存至 `<effective_cwd>/.subagent-dispatch/<filename>` 并通过 `-p "Read and follow all instructions in .subagent-dispatch/<filename>."` 传递工作区内相对路径（规避无头模式跨工作区 `read_file` / `request_path_access` 审批阻断），子进程退出后在 `finally` 中自动清理该临时目录。`--dry-run` 保持零写盘，同时在返回数据中给出 `planned_prompt_file` 与 `spec.stage_prompt_file` 预览。
- **平台验收边界**：`tianshu-harness` 官方主要在 macOS/Linux ARM64 完成原生沙箱验收，Windows 原生无轻量内核文件系统沙箱；跨平台使用需结合 `A2`/`B2` 隔离 worktree 与本插件验收门禁。

## UGW 合并与能力路由

请求 `GET <base_url>/v1/models/profiles`，Bearer 鉴权，响应上限 2MiB，要求 `schema_version == "1"` 且 `models` 为数组。请求或协议失败退出 5。

- `direct`：始终 `available=true`、`profile_source=local`，能力以本地为准。
- `ugw` 远端命中：`available=bool(remote.available)`；`tags` / `default_effort` / `timeout_sec` / `efforts` 逐字段使用远端非空值，否则本地兜底。全部有效字段来自远端为 `ugw`，至少一项兜底为 `mixed`，远端无能力字段为 `local`。
- `ugw` 远端缺失：`available=false`，使用本地兜底。
- 离线：不请求网络，`ugw` 为 `available=null`，`direct` 为 `true`，均标 `local` 并附警告。
- 未在本地绑定的远端模型进入 `unbound_models`，不可直接派发。

`--capability` / `--tag` 精确匹配 `tags` 或 `efforts` 任一 value 中的标签，大小写不敏感；可再按 Harness 与可用性过滤。建议先查能力，再选异构模型，通过 `run --model <id>` 固定本地绑定，CLI 不执行猜测式模型路由。

## 安全边界

- 日志、stderr、状态、账本与错误统一脱敏；共享正则覆盖 Bearer、x-api-key 请求头、`api_key` / `token` / `secret` / `password` 赋值字段、URL userinfo 与显式密钥。
- `run --dry-run` 不创建 worktree、不写状态、不启动子进程。
- B1 在目标 Git 仓库非空时默认拒绝；`--allow-dirty` 才显式绕过。
- 超时终止进程树并写 `ABORTED_NO_RESULT` / `timed_out=true`，退出 4。
- 账本追加到 `$XDG_STATE_HOME/agent-plugins/subagent-dispatch/history.jsonl`（默认 `~/.local/state/...`），使用有超时的锁文件。
- Step 与 Tianshu 始终关闭 stdin；Claude 的 prompt 文件与短文本统一经 stdin 传递且不进入 argv；Grok 使用 `--prompt-file`；Tianshu 对文件及长/多行 prompt 落盘后以短引导语经 `-p` 传递。Windows `.cmd` / `.bat` 参数逐项引用并中和百分号展开，延迟展开关闭。
- Windows `.cmd` / `.bat` 通过 COMSPEC 参数数组启动，禁用 `shell=True`。

## 声明式基线与版本漂移

`assets/harness-baselines.json` 的 `schema_version=1`，`carriers` 覆盖 `grok`、`claude`、`step`、`tianshu`。每项包含 `binary`、`aliases`、`tested_range`、`version_probe`、`help_probe`、`required_flags`、只读工具契约、`result_event_types`、`sniff`、`stderr_patterns`、`runtime_checks` 与已实测的 `update_suppression`。`required_flags` 必须覆盖驱动全部合法模式生成的 flags。CLI choices、配置校验、别名解析、extract 推断与 doctor 运行时检查均从该事实源派生。

### L0 / L1：快照与 SessionStart

`doctor --check-drift [--carrier <h>] [--model <id>] --json` 仅执行本地 `--version` / `--help`，每个载体产生 `version:<harness>` 检查项，字段为 `version`、`tested_range`、`drift_status`、`missing_flags`、`reasons`。快照原子写入 `$XDG_STATE_HOME/agent-plugins/subagent-dispatch/harness-versions.json`（默认 `~/.local/state/...`）。检查发现 `incompatible` 或 strict 策略违例时退出 5。

`guard --event SessionStart` 读取该快照并 stat 已登记路径，不启动子进程。无快照、损坏、读取异常或无漂移返回 `{"decision":"allow"}`；有漂移返回 `decision="continue"`、`code="HARNESS_VERSION_DRIFT"` 与 `请运行 doctor --check-drift 复核` 提示。`SUBAGENT_DISPATCH_SKIP_DRIFT_CHECK=1` 跳过该检查。

### L2：run 策略与可追溯字段

配置允许 `[harnesses.<h>]` 使用 `env` 和 `version_policy`；`version_policy` 仅允许 `mode`：

```toml
[harnesses.grok.version_policy]
mode = "strict" # warn（默认）/ strict / off
```

| mode | 行为 |
| --- | --- |
| `warn` | `unverified` / `unknown` 写 stderr 告警并继续；`incompatible` 阻断 |
| `strict` | `in_baseline` 继续；`unverified` / `unknown` / `incompatible` 阻断 |
| `off` | 跳过探测，写 `carrier_version=null`、`drift_status="unknown"` |

`run --allow-drift` 显式放行漂移，侧车与账本写 `drift_overridden=true`。阻断退出 5，消息包含缺失 flags（若帮助探测成功），并给出模型已配置的 `--harness <fallback_harness>` 或 `--allow-drift` 路径。帮助探测失败或为空时 `required_flags_present=None`，不会因缺失 flags 判 `incompatible`。

运行侧车固定包含 `carrier_exit_code`、`carrier_version`、`drift_status`、`drift_overridden`。`monitor` 判定结果错误时优先使用 `carrier_exit_code`，兼容旧侧车回退 `exit_code`。`drift_status` 四值为 `in_baseline`、`unverified`、`incompatible`、`unknown`。

### L3：opt-in 契约探针

`doctor --smoke --carrier <h>` 或 `doctor --smoke --model <id>` 使用 60 秒上限派发最小探针任务，检查参数接受度、result 事件与退出码。当载体为 `tianshu` 时，探针在临时 Git 仓库中以 `mode="A2"`、`max_turns=3` 执行最小工具调用检查，并额外校验无 `permission_error`、`outcome.status == "completed"` 且 `completedTools >= 1`。结果位于 `smoke` 数组，侧车追加 `smoke=true`；任一探针失败退出 5。默认 doctor 不执行网络模型调用。

### 统一终态优先级

`lib/state.py::derive_terminal_state` 是唯一终态事实源，优先级为：`timed_out` / `execution_failed` → `max_turns_reached` → `prompt_ack_timeout` → 已退出且记录 `DONE_ERR` → result 错误/blocked/非零载体退出码 → result 仍活跃 → `DONE_OK` → 仍活跃 → 退出 0 且有事件或记录 `DONE_UNVERIFIED` → `ABORTED_NO_RESULT`。runner 单次增量累加 JSONL，并在同一 `StatusSpec` 上收尾；monitor 与驱动归一化复用该函数。

### 术语消歧

`lib/` 和 `config.toml` 的 `harness` 指外部执行载体；`hooks/` 与 Hook 请求的 `harness` 指宿主适配器。两者独立，切换载体不会切换 Hook 宿主。