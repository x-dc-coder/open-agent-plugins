# dev-quality

开发质量与工程验证插件，版本 `0.2.0`。聚焦精简高质量测试、TDD 红绿循环、结构性代码质量只读评审与完成前真实证据核验，附带纯标准库只读体检器与观察型四事件 Hook 护栏。

## 收录技能

| 技能 | 职责 |
| --- | --- |
| `test-driven-development` | TDD 红绿循环与精简高信号测试准则（防测试膨胀、防环境耦合），附带 `writing-good-tests.md`、`anti-bloat-toolchain.md` 与 `test-isolation-templates.md` |
| `verification-before-completion` | 完成前真实证据核验（Gate Function：先跑新鲜完整命令、读完输出，再做任何完成或通过声明） |
| `code-quality-review` | 合并/发布前的五大维度结构性质量只读评审（重复抽象与过度设计、契约漂移、环境与全局状态耦合、测试膨胀与假安全感、错误处理盲区与可观测性缺口） |

共享衔接协议 `skills/_shared/debugging-tdd-bridge.md` 定义了缺陷排查与 TDD 闭环的四阶段交接流程（现象收集 → RED 钉死 → GREEN+REFACTOR → 新鲜回执验收）。

## 环境要求

- Python >= 3.11，Core CLI 与只读体检器无任何第三方运行时依赖（可用 `python -S` 直接启动）。
- 开发与回归测试仅需 `pytest`（开发依赖）与 Node.js（用于运行 Hook 契约测试）。

## 快速上手

```bash
# 1. 对目标目录或测试文件运行只读测试体检（JSON 输出）
python -S <plugin-root>/lib/cli.py audit-tests <target-path> --json

# 2. 严格模式：将 warn 也视为阻断违例
python -S <plugin-root>/lib/cli.py audit-tests <target-path> --strict --json

# 3. 查看 CLI 帮助与退出码说明
python -S <plugin-root>/lib/cli.py --help
```

稳定退出码：`0` 无阻断违例（未启用 `--strict` 时允许存在 `warn`）；`2` 用法、参数或目标路径错误；`3` 存在阻断级发现（`P0 error`，或 `--strict` 下含 `warn`）；`5` 文件读取或内部错误。

## 观察型 Hook 护栏

插件内置 Tier 1 四事件 Hook（`SessionStart` / `PreToolUse` / `PostToolUse` / `Stop`）：

- 仅做只读观察与提醒，不修改代码、不阻断正常写入；
- `PostToolUse` 在写入测试文件后检测 P0 级测试隔离违例（嵌套整套兄弟测试门禁、未裁剪继承宿主机全量环境）并给出精简提醒；
- `Stop` 完成前核验提醒默认关闭，按需通过环境变量 `DEV_QUALITY_VERIFY_REMINDER=1` 开启；
- 无 Hook 运行态下，所有技能与 Core CLI 仍可完整独立运行。

## 上游溯源与许可证

- `test-driven-development`（含 `references/writing-good-tests.md`）与 `verification-before-completion` 节选自 [`obra/superpowers`](https://github.com/obra/superpowers)（MIT License），并补充了精简测试与环境隔离守卫。
- 插件整体采用 MIT License，详见插件目录内的 `LICENSE` 与 `THIRD_PARTY_NOTICES.md`。
