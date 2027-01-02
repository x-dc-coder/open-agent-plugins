---
name: subagent-dispatch
description: "Model-first external orchestration with capability-tag routing and a standard-library Python Core CLI across grok, claude, step, and tianshu carriers. Use when dispatching external models for collaborative design, coding, research, writing, or cross-review. 当用户需要通过 /subagent-dispatch 按能力选模型并跨载体协同设计、编码、调研、写作或交叉评审时使用。"
license: MIT
compatibility: Requires Python >= 3.11 standard library Core CLI; external grok, claude, step, or tianshu CLI on PATH for the selected model (tianshu-harness requires Node.js ^24.22.1 || ^26.12.1). No PowerShell runtime required.
metadata:
  plugin: subagent-dispatch
  version: "0.6.0"
  requires-bins: "grok"
  related-skills: ""
---

# Subagent Dispatch

主会话保持战略薄协调：查能力、选模型、派发、监控、提取、分级验收。所有确定性行为由插件根 `lib/cli.py` 执行，正文不复制 CLI 规则。完整参数、Schema、状态与退出码见 [cli-contract.md](./references/cli-contract.md)，结构化交接见 [handoff-schemas.md](./references/handoff-schemas.md)。

## 1. 配置与模型优先路由

1. 配置路径优先级为 `SUBAGENT_DISPATCH_CONFIG` > `~/.config/subagent-dispatch/config.toml`。模板见插件根 `assets/config.example.toml`；凭据只放用户配置或 `api_key_file`，禁止写入仓库、prompt 与日志。
2. 运行 `python -S <PLUGIN_ROOT>/lib/cli.py models --json` 查看本地绑定、UGW 可用性、能力标签与思考档位。按任务所需标签选择模型，不在正文临时硬编码模型 ID。
3. 非平凡设计、调研与交叉评审至少选择两个异构模型并行；深网检索使用独立异步轨道。`direct` 模型依赖本机 Harness 鉴权，`ugw` 模型依赖 UGW profiles。
4. 远端未绑定模型只能作为候选，不能直接派发。远端缺失或空能力字段回退到本地配置；离线查询显式使用 `--offline`。
5. 尽量不手动收紧默认宽松超时：未传 `--timeout-seconds` 时沿用模型配置 `timeout_sec`（缺省 1800s）。Loop Transformer 类模型（如 `glm-5.4`）可能长时间只输出 thinking；优先依靠默认 `--soft-timeout-ratio 0.8` 的两段式超时观测长耗时（达 80% 软阈值仅写侧车 `soft_timeout_warned` / `soft_timeout_at`、向 stderr 输出 `SOFT_TIMEOUT` 告警并供 `wait` 提示，不终止进程；到硬上限才终止进程树并退出 4），必要时才用 `--thinking-stall-seconds` 限制连续 thinking 时长，避免仅依赖模型轮数上限。
6. 诚实约束：`grok`、`claude`、`step`、`tianshu` 四个载体当前均不支持运行中实时注入指令，软阈值只做观测量与告警，不会向子代理注入收尾指令；驱动基类仅预留 `supports_live_request = False` 与 `request_wrap_up()` 扩展点。
7. `tianshu` 载体边界与技能策略：`tianshu-harness`（`tianshu` / `rivet` CLI）要求 `Node.js ^24.22.1 || ^26.12.1`；其官方验收主要覆盖 macOS/Linux ARM64，Windows 原生无轻量内核文件系统沙箱。`A2` / `B2` 隔离 worktree 模式默认附加 `--profile subagent-headless` 并透传 `--dangerously-skip-permissions`（`doctor` 只读校验 `<RIVET_HOME>/profiles/subagent-headless.json`）；`B1` / `ResumeB` 保持 `--profile lean` 并保留审批受阻（`blocked`）拦截语义。默认通过 `setdefault` 注入 `RIVET_TELEMETRY_LITE=0`、`RIVET_FRAME_TELEMETRY=0`、`RIVET_NO_CROSS_SESSION=1`、`RIVET_TRUST_PROJECT=0`、`RIVET_NO_UPDATE_CHECK=1`、`RIVET_COMPUTER_USE=0`、`RIVET_LEAN=1`、`RIVET_SANDBOX=0`、`RIVET_HOOKS_DISABLED=dream-distill,skill-distill,anchor-break-scout` 抑制后台副作用。`tianshu` 无头模式缺少强制只读工具隔离参数，对 `A1` / `ResumeA1` 显式抛出 `UnsafeModeError`（请改用隔离 worktree 模式 `A2` 或 `--harness grok` 等支持硬只读的载体）。`tianshu` 不加载 Claude Code 插件且不原地扫描 `.claude/skills/`，统一沿用本插件 `.work/<slug>.merged.prompt.md` 正文拼装并通过短引导语传递给 `-p`。
8. 兜底载体覆写：模型在本地配置声明 `fallback_harness`（及可选 `fallback_carrier_model`）后，可通过 `run --harness <h>` / `plan --harness <h>` 显式切换至兜底载体（并自动加载对应 `[harnesses.<h>.env]`），未登记载体将报错（退出码 2）。

### 载体角色定位与统一任务类型路由

- **统一 UGW 两层词表**：
  - **能力标签（9 项，模型固有能力）**：`coding`、`review`、`arch`、`debug`、`theory`、`math`、`research`、`long-context`、`fast`。
  - **任务类型（13 项，场景与档位路由）**：`bugfix`、`reproduction`、`triage`、`scout`、`analysis`、`deep-review`、`formal-spec`、`proof`、`writing-zh`、`writing-en`、`data-analysis`、`retrospective`、`quick-check`。
- **四载体协同定位**：
  - `step`：主力工程实现（`coding` / `reproduction`）与 `xhigh`/`max` 长上下文深度审查/分析（`long-context` / `deep-review` / `analysis`）。`A2` / `B2` 隔离 worktree 模式不传 `--approval-mode auto`（避免覆盖预设），改为默认注入 `STEP_PERMISSION_PRESET=full-access`；`B1` / `ResumeB` 原地修改保持 `--approval-mode auto` 且不默认注入 `full-access`。
  - `claude`：`glm-5.4` 承担理论、数学、形式化规范与架构首席审阅（`theory` / `math` / `formal-spec` / `arch`）；`glm-5.3-flash` 承担快速分诊、中文速写与 Verifier Quick-Check Gate（`fast` / `triage` / `scout` / `quick-check` / `writing-zh`）。
  - `tianshu`：DeepSeek CVM 深度协作者，覆盖 `A2` 可验证交叉审查与深度分析、`B2` 深度调试与缺陷修复、`ResumeB` 缓存续跑；非原生 worktree 结束后由 Runner 记录 `worktree_head_changed`、`worktree_rivet_dirty` 与 `worktree_rivet_cleaned`（运行期新建且未跟踪的 `.rivet/` 自动清理）。
  - `grok`：全特性兜底底座，支持 `--harness grok` 覆写补位 `A1` 硬只读、`--json-schema`、硬 `--max-turns` 与会话续跑，同时承载 `Sage-S2.1-Flash` 与 `Atria-Dawn` 等科研及专项审查模型。
- **科研模型与日常工程边界**：
  - `Sage-S2.1-Flash` 与 `Atria-Dawn` 在科研场景具有独特核心优势，科研定位保持不变：`Sage-S2.1-Flash` 负责科研数据分析、实验复盘、学术/中文写作（`research` / `data-analysis` / `retrospective` / `writing-zh`）；`Atria-Dawn` 负责科研深度推理、数学与理论分析（`research` / `theory` / `math` / `proof`）。
  - `Sage-S2.1-Flash`（`grok`）日常工程扩展定位：依托 ~73 TPS 高吞吐、高前缀缓存命中以及原生 `A1` 硬只读与 `--json-schema` 能力，**可与其他模型并行**参与日常工程的 `A1` 硬只读交叉审查与技术调研，补齐 `tianshu` 缺乏 `A1` 硬只读的缺口。推理档位须强制固定为 `high`（或轻量 `low`），**严禁使用 `effort="medium"`（会触发上游 HTTP 400）**；模板默认 `timeout_sec = 2400`，不替代 `glm-5.3-flash` 的 Verifier Quick-Check Gate，也不替代 `step-5`/`tianshu` 的 B 模式主力编码。
  - `Atria-Dawn`（`grok`）日常工程扩展定位：可承担低频高价值的 **L3 核心契约/安全边界红队深审与疑难攻关**。但因吞吐低且无前缀缓存，**不适合与其他模型并行审查（会拖慢整组并发屏障），仅适合独自异步单跑**；派发监控时建议设置 `--stall-seconds 360`、模板默认 `timeout_sec = 3600`，长任务配合 `wait --max-wait-seconds`（如 `3600`），不挂日常 `review`/`coding` 常规标签。
  - 日常工程异构交叉审查以 `glm-5.4` + `step-5@xhigh/max` + `tianshu/deepseek-flash@A2` 为核心组合，需要并行 `A1` 硬只读交叉审查或结构化 `--json-schema` 输出时可按需叠加 `Sage-S2.1-Flash@high`。
- **给 `tianshu` 写 Prompt 的约定**：必须附带可复现验证命令与预期输出；明确禁止执行 `git commit`（Runner 会在侧车标记 `worktree_head_changed` 并告警）；明确禁止在会话内部自行派发 worker。

示例：

```powershell
python -S <PLUGIN_ROOT>/lib/cli.py models --capability coding --available-only --json
python -S <PLUGIN_ROOT>/lib/cli.py doctor --json
python -S <PLUGIN_ROOT>/lib/cli.py doctor --check-drift --json
```

## 2. Prompt 与显式技能策略

将任务写入产物目录下的 `.work/<slug>.prompt.md`，每个 prompt 包含：

- Goal & Scope、允许修改范围、明确 Non-Goals；
- 设计、规范、代码或论文证据锚点；
- 可复现验证命令与预期结果；
- Output Contract：文件清单、测试结果、风险与证据；
- Missing Capability Protocol：缺少工具或技能规范时立即输出 `NEEDS_CAPABILITY: <missing tool/skill and reason>` 并结束；
- **高推理任务的停止条件**：同一工具连续失败两次即停止重试，证据充分后立即收敛输出。对 Loop Transformer 模型（如 `glm-5.4`）的 A1 架构评审，应在 Prompt 中显式限制核心文件读取上限并禁止发散遍历 `vendor/` 或第三方库源码（`ClaudeDriver` A1 默认禁用 `WebFetch`/`WebSearch`）。

每次 `run` 必须声明至少一个 `--skill <name-or-path>` 或 `--no-skill`，且 `--skill` 与 `--no-skill` 不可同时传入。`--skill` 可重复传入多个，按传入顺序叠加注入正文；指向同一技能路径的重复写法只注入一次。不支持逗号分隔，多技能必须写作 `--skill A --skill B`，`--skill A,B` 会被当作单个技能名并因未找到而报错。技能支持显式 `SKILL.md` 路径、`plugin/skill-name` 与裸名；裸名歧义时改用路径。注入前强校验 frontmatter 与 `name:`，合并正文原子写入 `.work/<slug>.merged.prompt.md`。可用 `run --list-skills --json` 查看池。

按需质量技能路由建议（先用 `run --list-skills --json` 核对宿主技能池，仅在已安装对应质量技能时注入）：

- Mode B（B1/B2）编码或缺陷修复切片：可按需注入宿主的 TDD 类技能（如 `--skill <tdd-skill>`）；需要全程证据核验时叠加交付核验类技能（`--skill <tdd-skill> --skill <verify-skill>`）。
- 结构性工程质量审查切片：需要执行只读静态体检器获取机器回执时优先使用 A2 并按需注入宿主的工程质量审查技能（`--skill <review-skill>`）；纯静态审查可用 A1（无 Shell 沙箱时标明机器体检未覆盖或由主会话先附回执）。
- 纯调研、文档编写或常规 A1 架构评审：使用 `--no-skill` 或仅注入对应专项技能，不盲目注入编码/TDD 类技能。

```powershell
python -S <PLUGIN_ROOT>/lib/cli.py run --model <model-id> --mode A2 --slug <slug> `
  --skill alpha --skill sample-plugin/beta --prompt-file <prompt.md> --json
```

## 3. 统一派发

```powershell
python -S <PLUGIN_ROOT>/lib/cli.py run --model <model-id> --mode B2 `
  --slug <slug> --no-skill --prompt-file <prompt.md> --json
```

| 模式 | 边界 |
| --- | --- |
| A1 | 只读评审、调研；禁用写入工具 |
| A2 | 临时 worktree 中可验证评审 |
| B1 | 原地串行修改；Git 工作区必须干净，显式 `--allow-dirty` 才可绕过 |
| B2 | 隔离 worktree 中并行或高风险修改 |
| ResumeA1 / ResumeB | 用 `--resume <session-id>` 续跑 |

`run` 自动落盘 `<cwd>/skills-output/subagent-dispatch/subagent-dispatch/<YYYYMMDD-HHMMSS>/`，预写 `STARTING` 侧车并实时刷新。超时终止进程树；退出码 `0` 仅表示 `DONE_OK`。`--dry-run` 完成配置、技能与规格校验后直接返回，不创建 worktree、不写状态、不启动子进程。

派发时用 `--task-summary "<该子任务承担的简短描述>"` 记录协作分工；该字段落盘前脱敏并截断为 300 字符，供派发完成后的汇总汇报使用，不替代完整 prompt。

## 4. 监控与提取

主会话启动长任务后交给 `watcher` 监控；watcher 使用一次性定时器，仅调用确定性 CLI，异常时唤醒主会话，全部终态后停止调度并由主会话清理。

```powershell
python -S <PLUGIN_ROOT>/lib/cli.py wait --dir <run-dir> --names <slug> --json
python -S <PLUGIN_ROOT>/lib/cli.py status --dir <run-dir> --names <slug> --json
python -S <PLUGIN_ROOT>/lib/cli.py extract --dir <run-dir> --slug <slug> --json
```

`wait` 返回 `ALL_TERMINAL`（0）、`PARTIAL_ANOMALY`（3）或 `TIMEOUT`（4）。活跃状态为 `STARTING`、`RUNNING`、`STALLED`、`THINKING_RUNAWAY`；`DONE_OK` 之外均需处理。`SOFT_TIMEOUT` 为高水位告警：活跃任务携带时 `wait` 返回 `PARTIAL_ANOMALY`，已终态 `DONE_OK` 仍返回 `ALL_TERMINAL`（0）并在 `alerts` 中保留 `SOFT_TIMEOUT` 证据。无 result 时 extract 可回退最后 assistant 文本并标 `INCOMPLETE_ASSISTANT_FALLBACK`，该结果不能作为完成凭据。B2 合并与 worktree 清理由主会话执行。

派发完成后必须运行只读汇总命令，并向用户汇报实际执行载体、模型与思考档位、版本/漂移、终态、耗时/轮次、告警，以及各子代理协作主会话完成的任务和验收状态：

```powershell
python -S <PLUGIN_ROOT>/lib/cli.py report --dir <run-dir> --out <run-dir>/report.md
python -S <PLUGIN_ROOT>/lib/cli.py report --dir <run-dir> --json
```

`report` 自动发现目录内所有侧车，复用监控侧事实源；不得把 `DONE_UNVERIFIED`、`DONE_ERR`、`ABORTED_NO_RESULT` 或带回退提取的结果表述为已完成验收。汇报中的 harness 指外部执行载体，与 Hook 宿主适配器独立。

## 5. 分级验收与红蓝对抗

| 级别 | 场景 | 验收 |
| --- | --- | --- |
| L1 | 单文件局部修改 | 相关测试 + verifier Quick-Check Gate + `verifier_receipt` |
| L2 | 多功能或 CLI 行为变更 | 全量测试 + 异构模型 A2 评审 + `review_findings` + 证据核验 |
| L3 | 安全、核心契约、Schema、账本或发布门禁 | 2–3 个异构模型交叉评审，或单轮红蓝对抗；未解决争议升级用户 |

Verifier Quick-Check Gate：只读、≤3 分钟、≤5 个文件或一条快速命令；禁止修改业务代码、合并或删除 worktree。重测试由主会话运行，verifier 只读核验结果。

红蓝对抗严格单轮：Red 构造反例并输出 `review_findings`；Blue 逐项给出 `CONFIRMED` / `REFUTED` / `NEEDS_EVIDENCE` 的 `blue_verdict`；verifier 仅复核前两类未解决项并输出 `verifier_receipt`。受控 JSON 必须经 `validate-handoff --write-atomic` 落在 `.work/`。

## 6. 停止、恢复与升级

- `MAX_TURNS_REACHED` / `PROMPT_ACK_TIMEOUT`：优先用侧车 SessionId 续跑；不足则缩小任务重新派发。
- `THINKING_RUNAWAY`：先保留侧车与日志证据，降低 `--reasoning-effort` 后用 `--resume` 续跑；仍不收敛则切换异构模型，并显式收紧 `--timeout-seconds` / `--thinking-stall-seconds`。
- `ABORTED_NO_RESULT` / `DONE_ERR` / `STALLED` / `MISSING`：先核对 stderr 与状态（用侧车 `soft_timeout_warned` / `soft_timeout_at` 区分是否曾达软阈值），再更换异构模型交叉诊断。
- 同一问题连续失败两次：记录 `failure_handoff_brief`，仅保留已验证事实、排除假设与未解决矛盾。
- 未解决重大分歧或高风险决策：请求用户批准仲裁，仍无法收敛时升级 L3 人工/web 旗舰模型评审。

## 7. 声明式载体基线与版本漂移

载体版本、别名、必需 flags、只读能力、结果事件、sniff 特征、stderr 模式、运行时门槛与已实测的更新抑制项统一登记在 `assets/harness-baselines.json`。新增或升级载体先修改该基线，再运行基线覆盖、状态机与全量回归测试；禁止在业务模块另写版本号或载体清单。

漂移治理分为四层：

- **L0 本地快照**：`doctor --check-drift` 对已注册载体执行无网络 `--version` 与 `--help` 探测，输出 `version:<harness>` 检查项并原子更新 `$XDG_STATE_HOME/agent-plugins/subagent-dispatch/harness-versions.json`。
- **L1 SessionStart 提醒**：`guard` 只读取快照并 `stat` 已登记路径，零子进程；发现漂移输出 `decision="continue"`、`code="HARNESS_VERSION_DRIFT"`。快照缺失、损坏或检查异常均放行。测试隔离可设置 `SUBAGENT_DISPATCH_SKIP_DRIFT_CHECK=1`。
- **L2 派发策略**：`run` 启动前按 `[harnesses.<h>.version_policy].mode` 处理漂移。默认 `warn` 记录并继续；`strict` 对 `unverified` / `unknown` 阻断；`incompatible` 始终阻断；`off` 跳过探测。阻断时退出 5，并提示已配置的 `--harness <fallback_harness>` 或 `--allow-drift`。显式放行后侧车写 `drift_overridden=true`。
- **L3 可选契约探针**：`doctor --smoke --carrier <harness>` 或 `--model <id>` 执行最小无头任务，校验参数接受度、result 形状与退出码，并在侧车标记 `smoke=true`。该模式默认关闭。

每次执行侧车与 `history.jsonl` 记录 `carrier_version`、`drift_status`（`in_baseline` / `unverified` / `incompatible` / `unknown`）及 `drift_overridden`。帮助探测失败或为空时缺失 flags 不参与判定，避免把探测失败误报为契约不兼容。

### 术语消歧：`lib/` 载体 harness 与 `hooks/` 宿主 harness

`lib/` 中的 `harness` 与配置字段 `harness` 指外部执行载体（`grok`、`claude`、`step`、`tianshu`）。`hooks/` 与宿主 Hook 请求中的 `harness` 指运行环境（如 `claude-code`、`grok` 宿主适配器）。两者独立：切换执行载体不切换 Hook 宿主，Hook 宿主也不决定模型绑定。受控升级与回滚步骤见 [harness-upgrade-sop.md](./references/harness-upgrade-sop.md)。