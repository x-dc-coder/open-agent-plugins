# Changelog

## [Unreleased]

## [0.4.2] - 2027-01-02

### Fixed

- 修复 `grok` 载体与跨模型 `stderr` 终态归因缺失：`runner.py` 与 `monitor.py` 共享 `parse_stderr_terminal()` 识别 `Error: max turns reached`（归类为 `MAX_TURNS_REACHED`）并脱敏提取 `API error` / `max_tokens` 错误摘要；修复 `monitor.bounded_tails()` 拼错 `.stderr.log` 文件名及 `runner` 合并覆盖 `max_turns_reached` 的缺陷。
- 修复 `monitor.status_one` 在 `has_result=True, is_error=False` 但存在非零退出码或 `step` `blocked_terminated=True` 时将 `DONE_ERR` 反转误报为 `DONE_OK` 的严重缺陷，并为 `DONE_UNVERIFIED` 对齐 `finished` 守卫（Closes #71）。
- 新增纯标准库 `lib/fs.py` 统一提供 Windows `PermissionError` 退避重试原子替换，`skills.atomic_write_text`、`handoff.atomic_write_handoff` 与 `drivers.normalize_jsonl_file` 统一复用（Closes #71）。
- 修复 `runner._history` 死进程锁强等 30 秒及超时静默丢行，并在先判时效再判活性下消除 PID 复用导致的永久锁阻塞，统一 `try/finally` 释放锁并容忍 Windows `unlink` 竞态（Closes #71）。
- 修复 `guard._SHELL_WRITE` 对 `tee` / `Tee-Object` 管道写入、无空格重定向（`>`/`>>`）及 `New-Item > ... -ItemType Directory` 豁免段绕过的拦截缺口，并消除 `audit_stop` 重复目录遍历（Closes #71）。

### Changed

- 放宽 `GrokDriver` 默认 `--max-turns` 上限（`A1/A2: 50`、`B1: 60`、`B2: 80`、`ResumeA1/ResumeB: 20`），避免多文件只读审查在输出结论前被过早截断。
- 更新 `SKILL.md` 与 `assets/config.example.toml` 角色定位：保留 `Sage-S2.1-Flash` 与 `Atria-Dawn` 科研核心优势；扩展 `Sage-S2.1-Flash` 支持与其他模型并行承担 `A1` 硬只读审查与技术调研（禁 `effort="medium"`）；扩展 `Atria-Dawn` 仅独自异步单跑低频 L3 红队深审（`wait` 建议 `--stall-seconds 360`）。

## [0.4.1] - 2027-01-01

### Fixed

- 将 `--skill` 与 `--no-skill` 参数互斥校验提前至配置加载前，并隔离对应单测的宿主配置路径，修复无本地配置 CI 环境下的测试失败。

## [0.4.0] - 2027-01-01

### Added

- 新增 `tianshu`（`tianshu-harness` / `rivet` CLI）无头载体驱动：支持 `--stream-json --result-details` 全事件归一化、`outcome` 终态与 `extract` 摘要、Node.js `^24.22.1 || ^26.12.1` 运行时门槛检查、`A1`/`ResumeA1` 只读硬拒绝（`UnsafeModeError`）、外置 `A2`/`B2` worktree 管理、长/多行 Prompt 落盘短引导语传递与 `RIVET_*` 非密钥环境变量白名单。
- 新增模型配置 `fallback_harness` / `fallback_carrier_model` 及 `run` / `plan` 的 `--harness` 显式覆写能力（自动切换实际生效载体的 `carrier_model` 与 `[harnesses.<effective>.env]`），`doctor` 同步覆盖兜底载体二进制与 `tianshu` Node 门槛检查。
- 深化 `TianshuDriver` 与非原生 worktree 观测：默认附加 `--profile lean` 与 6 项副作用抑制环境变量（可被调用方覆写），`A2`/`B2` 隔离 worktree 均透传 `--dangerously-skip-permissions`（保留 `B1`/`ResumeB` 审批受阻拦截），侧车记录 `worktree_head_changed`（越权提交告警）与 `worktree_rivet_dirty`，`run --json` 顶层摘要透出 `outcome`，`--dry-run` 零写盘输出 `planned_prompt_file` 预览。

### Fixed

- 修正 Step worktree 前置命令与失败回滚目录，补齐 Windows cmd 包装参数安全。
- Claude prompt 统一经 stdin 传递；stdin 独立线程写入并容忍子进程提前关闭。
- 修复技能列表参数、结构化脱敏、离线提取、UGW 远端类型校验、slug 日志截断、dry-run 零写盘、陈旧锁清理与 API key 文件优先级。

## [0.3.0] - 2026-12-21

### Added

- 新增标准库 `config` / `profiles` / `redact` / `skills` / `runner` / `extract` / `doctor` 模块。
- 支持模型到 `grok` / `claude` / `step` 的本地固定绑定、UGW 能力合并、标签路由与离线查询。
- 统一 `run` 执行入口，支持技能注入、状态侧车、超时进程树终止、脱敏账本与干跑。
- 业务子命令统一 `--json` 信封；`guard` 保持裸决策 JSON。
- 新增配置模板与 CLI 契约参考文档。

### Changed

- Step、Grok、Claude 在 result 缺轮数时使用 assistant 消息计数兜底。
- Claude prompt 文件通过 stdin 传入，避免 Windows 命令行长度限制。
- Stop 审计覆盖默认产物树下两层运行目录。

### Removed

- 删除四个旧 PowerShell 脚本、旧模型占位文档与宿主依赖测试。

## [0.2.0] - 2026-12-17

- 插件与技能更名为 `subagent-dispatch`。

## [0.1.0] - 2026-12-15

- 初始创建独立孵化插件。
