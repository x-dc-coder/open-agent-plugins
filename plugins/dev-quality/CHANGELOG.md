# Changelog

## 0.2.0

- 新增 `code-quality-review` 技能：五大结构性工程质量维度（重复抽象与过度设计、契约漂移、环境与全局状态耦合、测试膨胀与假安全感、错误处理盲区与可观测性缺口）只读评审，含职责边界表与 `references/review-checklist.md` 核对清单。
- 新增 `skills/_shared/debugging-tdd-bridge.md`：架构评估结论（不在本插件新增同构调试技能，避免与宿主缺陷修复技能及 `subagent-dispatch` 多代理流程冲突）与四阶段闭环衔接协议（现象收集 → RED 钉死 → GREEN+REFACTOR → 新鲜回执验收）。
- `test-driven-development` 新增 `references/anti-bloat-toolchain.md`（测试金字塔分层门禁、`pytest-testmon`、`diff-cover`、`hypothesis`/`fast-check` 属性测试、`mutmut`/`stryker` 变异审计、只读体检器配合）与 `references/test-isolation-templates.md`（Python/Node 最小环境白名单、临时目录隔离、Clean-Room 模板与反模式对照表）；`Debugging Integration` 小节收口为衔接协议指引。
- 新增只读体检器 `lib/cli.py audit-tests <path> --json`（退出码 `0/2/3/5`，区分 `P0 error` 与 `warn`）。
- 启用 Tier 1 观察型 Hook 护栏。
- `verification-before-completion` 增加与调试及质量审查的衔接小节。
- README 修正技能注入写法为 `--skill test-driven-development`。

## 0.1.0

- 初始化 `dev-quality` 私有独立插件（`incubating`）。
- 引入 `test-driven-development`（含 `references/writing-good-tests.md`）与 `verification-before-completion`（来源：`obra/superpowers`，MIT，commit `522986dabe61efd8bee711a6ffe30df679cf6195`）。
- 为 `test-driven-development` 补充精简测试、环境隔离与防重复门禁约束。
