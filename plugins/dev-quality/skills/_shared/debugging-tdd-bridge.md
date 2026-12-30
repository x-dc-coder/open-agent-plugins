# Debugging-TDD Bridge：缺陷排查与 TDD 闭环衔接协议

**Load this reference when:** a runtime bug is reported or reproduced and the
path from root-cause analysis to a verified fix must be decided. 当出现运行时
缺陷需要从现象排查走到修复验收，需要裁决"先排查还是先写测试"的顺序时使用本协议。

本桥接协议回答一个顺序张力：`test-driven-development` 的 Iron Law 要求
"没有失败测试就不写生产代码"，而根因排查本身往往需要先观察与实验。
协议把缺陷修复拆为四个阶段，让 Iron Law 在正确的阶段介入，而不是被
排查需求架空。

## 1. 架构评估结论：不在 `dev-quality` 内新增同构调试技能

经评估，**不在 `dev-quality` 中新增与外部缺陷修复技能同构的
`systematic-debugging` 技能**，理由：

1. **避免触发冲突**：宿主环境可能已安装专用的缺陷发现与修复技能
   （如 `fix-bug`，由宿主提供，非本仓库登记技能）。同构技能会造成
   触发词重叠与双技能竞争，用户意图路由不确定。
2. **避免多代理流程冲突**：典型的 systematic-debugging 技能伴随
   多角色/多代理派发流程，会与本仓库 `subagent-dispatch` 的编排模式
   冲突；`dev-quality` 刻意保持与编排正交解耦（见插件 README 上游溯源）。
3. **闭环缺口用协议补齐**：`dev-quality` 缺的不是测试或验收能力，
   而是"排查期"与"TDD 期"的交接规则——这正是本文协议的职责，
   一份共享文档即可承载，无需新技能。

## 2. 四阶段闭环衔接协议

```
阶段 A（现象收集） ──► 阶段 B（RED 钉死） ──► 阶段 C（GREEN+REFACTOR）
                                                     │
                        阶段 D（新鲜回执验收） ◄──────┘
```

### 阶段 A：现象收集与假说验证

**约束：根因未明前，禁止直接改生产代码。**

允许且仅允许只读手段：

- 稳定复现：找到最小复现输入与确定性步骤；
- 只读日志分析：读日志、堆栈、指标，形成单一根因假说；
- 单变量实验：一次只改一个观测条件（输入、日志级别、环境变量）验证或
  排除假说；实验代码用临时脚本或 stub，不落生产分支。

**此阶段暂不强求先写单元测试**——测试目标（哪个行为错了）尚未钉死时
写的测试容易锚定在错误假说上。阶段 A 的出口条件：能一句话陈述根因，
或拥有一条 100% 稳定的复现路径。

### 阶段 B：红灯钉死，转入 `test-driven-development`

一旦定位根因或拥有稳定复现路径，**必须先将复现固化为最小失败回归测试
（RED）**：

- 用阶段 A 的最小复现输入写一条行为级测试，断言正确行为；
- 运行并亲眼看它以预期原因失败（`Verify RED`，见
  `../test-driven-development/SKILL.md`）；
- 复现无法固化为测试 = 根因理解仍不充分，退回阶段 A，不允许跳过。

### 阶段 C：最小修复变绿（GREEN + REFACTOR）

按 TDD 红绿循环执行：

- 仅修改与根因直接对应的最小生产代码，让 RED 变 GREEN；
- **不顺手重构无关逻辑**——重构冲动记入待办，修复提交保持原子；
- REFACTOR 只清理本次修复引入或触碰的代码，全程保持绿灯。

### 阶段 D：新鲜回执验收，转入 `verification-before-completion`

宣称修复完成前，按 `../verification-before-completion/SKILL.md` 的
Gate Function 执行：

- 运行**完整项目测试套件**（不只是新增回归测试），凭本轮新鲜输出宣称修复完成；
- 报告中列明套件内的全部失败（含非本人引入的既有失败），不得沉默略过；
- 有静态体检习惯时，对改动目录跑只读体检器
  `python -S <PLUGIN_ROOT>/lib/cli.py audit-tests <changed-path> --json`
  （退出码含义见 `../test-driven-development/references/anti-bloat-toolchain.md`）。

## 3. 双环境兼容指引

| 宿主环境 | 阶段 A 主导方 | 阶段 B–D |
| --- | --- | --- |
| 宿主具备外部 `fix-bug` 类技能（宿主提供，非本仓库登记技能） | 由其主导现象收集与根因定位 | 根因交接后由本插件技能闭环：RED → GREEN → 新鲜回执验收 |
| 宿主仅有 `dev-quality` | 按本文阶段 A 执行 | 按本文阶段 B–D 执行，完整闭环 |

交接要点：外部技能产出的根因结论或复现脚本**不直接当作修复依据**，
必须先经过阶段 B 固化为失败测试；反之，本插件产出的失败测试也可作为
外部修复流程的红灯输入。两条路线最终都收敛于阶段 D 的证据核验。
