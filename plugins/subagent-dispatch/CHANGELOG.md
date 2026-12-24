# Changelog

## [Unreleased]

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
