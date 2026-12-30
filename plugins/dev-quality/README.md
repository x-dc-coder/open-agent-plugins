# dev-quality

开发质量与工程验证插件，聚焦精简高质量测试、TDD 红绿循环、完成前真实证据核验与结构性代码质量审查。
Development quality and verification plugin for lean high-signal testing, TDD, evidence-based completion checks, and structural code quality review.

- 可见性 / Visibility：`public`
- 版本 / Version：`0.2.0`
- 生命周期 / Lifecycle：`active`
- 技能 / Skills：`test-driven-development`, `verification-before-completion`, `code-quality-review`

## 技能清单

| 技能 | 职责 |
| --- | --- |
| `test-driven-development` | TDD 红绿循环、精简高信号测试准则（防测试膨胀与环境耦合），配套防膨胀工具链参考与测试隔离模板 |
| `verification-before-completion` | 完成前真实证据核验（Gate Function：新鲜回执先于任何完成声明） |
| `code-quality-review` | 结构性工程质量只读评审：重复抽象与过度设计、契约漂移、环境与全局状态耦合、测试膨胀与假安全感、错误处理盲区与可观测性缺口 |

## 只读体检器

插件附带只读体检器，对任意目标路径做静态测试膨胀扫描，不修改任何文件：

```bash
python -S <PLUGIN_ROOT>/lib/cli.py audit-tests <target-path> --json
```

退出码：`0` 无阻断发现（无 `P0 error`）；`2` 参数或路径输入错误；`3` 存在阻断级发现（`P0 error`，或 `--strict` 下含 `warn`）；`5` 读取或内部错误。用法与工具链配合见 `skills/test-driven-development/references/anti-bloat-toolchain.md`。

## Hook 护栏

插件启用 Tier 1 观察型 Hook 护栏（`SessionStart` / `PreToolUse` / `PostToolUse` / `Stop` 4 事件），仅做只读观察与协议翻译，策略判断委托插件 CLI；无 Hook 时技能与 CLI 仍可完整运行。

## 调试衔接评估结论

经评估，不在本插件内新增与外部缺陷修复技能同构的调试技能，改用共享文档 `skills/_shared/debugging-tdd-bridge.md` 承载四阶段闭环衔接协议（现象收集 → RED 钉死 → GREEN+REFACTOR → 新鲜回执验收），解决 TDD Iron Law 与根因排查的顺序张力。宿主具备外部 `fix-bug` 类技能（若宿主提供，非本仓库登记技能）时由其主导排查阶段，再衔接本插件阶段 B–D 闭环。

## 上游溯源

- `test-driven-development`（含 `references/writing-good-tests.md`）与 `verification-before-completion` 节选自 [`obra/superpowers`](https://github.com/obra/superpowers)（MIT 协议，commit `522986dabe61efd8bee711a6ffe30df679cf6195`）。
- 刻意未引入 `using-superpowers`、`dispatching-parallel-agents`、`subagent-driven-development` 等会与 `subagent-dispatch` 多任务编排冲突的流程技能。
- `test-driven-development` 末尾补充了精简与环境隔离约束（Anti-Bloat & Isolation Guardrails），用于抑制 AI 测试冗长、重复门禁与宿主机环境耦合。
- `code-quality-review` 与 `skills/_shared/debugging-tdd-bridge.md`、`references/anti-bloat-toolchain.md`、`references/test-isolation-templates.md` 为本仓原创沉淀。

## 与 `subagent-dispatch` 协作

本插件保持与 `subagent-dispatch` 正交解耦：
- 主会话直接编码/修 Bug 时可按需触发；
- 派发外部模型执行 Mode B 编码或缺陷修复切片时，可显式按需注入（如 `--skill test-driven-development`），纯调研/文档/A1 审查任务无需注入；
- 结构性工程质量审查切片可按需注入 `--skill code-quality-review`。
