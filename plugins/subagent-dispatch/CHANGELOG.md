# Changelog

## [Unreleased]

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
