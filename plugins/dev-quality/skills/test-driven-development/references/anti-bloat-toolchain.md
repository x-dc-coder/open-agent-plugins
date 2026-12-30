# Anti-Bloat Toolchain

**Load this reference when:** setting up or reviewing a project's test toolchain,
deciding how to keep suites fast and high-signal, or running an audit before a
review or delivery gate. 当搭建或评审项目测试工具链、需要防止测试膨胀（bloat）
并保持套件精简高信号时使用本参考。

配套阅读：[writing-good-tests.md](writing-good-tests.md)（单条测试的质量规则）与
[test-isolation-templates.md](test-isolation-templates.md)(单条测试的隔离模板)。
本文关注**工具链层面**：分层、增量、覆盖率、属性测试、变异审计与只读体检。

## 1. 测试金字塔与分层门禁

测试膨胀的第一根因是分层缺失：所有测试挤在同一层、每次门禁全量运行。
按速度与真实度分层，每层独立门禁：

| 层 | 目标单测耗时 | 依赖边界 | 门禁时机 |
| --- | --- | --- | --- |
| 单元（unit） | `<100ms` | 内存或 `tmp_path`，无网络、无真实子进程 | 每次保存 / pre-commit |
| 集成（integration） | 秒级 | 真实模块组合、临时文件系统、本地伪造服务 | 每次提交 / PR |
| 端到端 / 宿主实测（e2e） | 十秒级以上 | 真实二进制、真实宿主环境，显式标记隔离 | CI 定时 / 发布前 |

落地规则：

1. **单元层零外部依赖**：禁止在单元测试里 shell 出到真实网络、外部 CLI 或
   其他语言的测试套件。需要外部进程时用 fake/stub（见隔离模板）。
2. **慢测试显式标记**：pytest 用 `@pytest.mark.slow` + marker 注册；node:test
   用独立文件或 `--test-name-pattern` 圈定。默认门禁不跑慢层。
3. **每层独立入口**：`pytest`（默认排除 e2e）、`pytest -m e2e`、
   `node --test`、CI job 各跑各的。一个测试套件在一个门禁周期只运行一次，
   禁止嵌套调用整套兄弟门禁。
4. **金字塔形状健康检查**：单元:集成:e2e 数量失衡（如 e2e 占多数）本身就是
   膨胀信号，交给 `audit-tests` 体检（见第 6 节）。

## 2. 增量选择：`pytest-testmon`

**适用时机**：本地开发循环中套件已达分钟级、且大多数改动只影响少数模块时，
用 `pytest-testmon` 只跑受改动影响的测试。

```bash
uv run --with pytest-testmon pytest --testmon
```

边界与陷阱：

1. **缓存边界**：testmon 依赖 `.testmondata` 追踪"哪个测试覆盖了哪些生产代码"。
   该文件是本机缓存：加入 `.gitignore`，禁止提交；切换分支、大量重命名或
   依赖版本变化后依赖图可能失真。
2. **CI 全量兜底**：testmon 只用于本地内环。CI 必须**始终全量运行**，
   增量选择永远不作为合并依据——漏跑一个受影响测试的代价远高于多跑几十秒。
3. **首次运行即全量**：没有历史依赖数据时 testmon 退化为全量，属正常行为，
   不要为"加速首跑"预构造数据。
4. **信任但抽查**：合入前对关键模块手动改动一行，确认相关测试确实被选中；
   发现漏选立即停用并回退全量。

## 3. 增量覆盖率：`diff-cover`

**原则**：拒绝为刷全局覆盖率数字凑低价值测试。全局覆盖率衡量存量包袱，
对"本次改动是否测够了"不敏感。按 PR diff 检查新增代码的分支覆盖率：

```bash
uv run --with diff-cover diff-cover coverage.xml --compare-branch origin/master --fail-under 90
```

JS/TS 侧可用 `vitest --coverage` 生成 lcov 后用同类 diff 覆盖率工具圈定，
或直接在评审 checklist 中人工核对新增分支是否被覆盖。

使用规则：

1. **只对新增/修改行设阈值**（如 90%），存量代码不回溯追讨，避免一次性
   生成大批凑数测试。
2. **覆盖率是下界不是目标**：diff 覆盖率达标 ≠ 测试高信号。每条测试仍须
   通过 `writing-good-tests.md` 的 Mutation Check（变异后至少一条测试失败）。
3. **明确豁免**：纯类型声明、常量表、生成代码可显式排除（`coverage omit`），
   豁免清单进版本控制，防止"用 exclude 刷数字"。

## 4. 属性测试替代重复枚举

同一行为写 10 个只换输入字面量的用例是典型膨胀。**示例类测试只保留
1 个 happy path + 1–2 个高价值边界**，其余归纳成性质（property）交给
属性测试生成：Python 用 `hypothesis`，JS/TS 用 `fast-check`。

典型适用场景：解析器、序列化/反序列化、归一化函数、状态机。

Python（`hypothesis`）：

```python
from hypothesis import given, strategies as st

@given(st.text())
def test_normalize_roundtrip(text: str) -> None:
    # 性质：归一化是幂等的，与具体输入无关
    assert normalize(normalize(text)) == normalize(text)

@given(st.lists(st.integers()))
def test_sort_same_as_sorted_len(values: list[int]) -> None:
    assert len(sort_values(values)) == len(values)
```

JS/TS（`fast-check`）：

```typescript
import fc from 'fast-check';

test('encode/decode roundtrip', () => {
  fc.assert(fc.property(fc.string(), (text) => {
    expect(decode(encode(text))).toBe(text);
  }));
});
```

规则：

1. **性质必须独立于被测代码推导**——与镜像断言同罪（见 writing-good-tests
   Principle 1）。roundtrip、幂等、与参考实现一致是安全的三类性质。
2. **保留一个手写字面量用例**钉住行为锚点（如固定输入的精确输出），
   防止性质与实现一起"优雅地错"。
3. **收缩（shrinking）失败输出直接变成回归测试**：把最小反例固化为
   参数化用例，不要只留模糊的"property failed"。

## 5. 周期变异审计：`mutmut` / `stryker`

Mutation Check 平时靠人工心智演练（writing-good-tests 末节），周期性
（如每个迭代一次或大重构后）用工具全量验证测试的杀伤力：

Python（`mutmut`，抽样跑核心模块而非全仓）：

```bash
uv run --with mutmut mutmut run --paths-to-mutate <pkg-core-path>
uv run --with mutmut mutmut results
```

JS/TS（`stryker`）：

```bash
npx stryker run   # stryker.conf.json 圈定 mutate 范围
```

流程约定：

1. **抽样而非全仓**：只对核心契约模块变异，全仓变异在真实项目上是小时级
   开销，本身就会让人放弃审计。
2. **只追 "survived"**：存活 mutant 表示一条真实的生产变更没有任何测试报警。
   逐条裁决——补测试、确认等价变异（记录理由）或删除死代码。
3. **与增量覆盖率联动**：变异审计发现的盲区，优先用行为测试补，
   不要用"断言执行到了该行"的覆盖率补。
4. **阈值门禁可选**：CI 中对核心模块设 mutation score 下限（如 60%），
   低于阈值阻断合并；阈值只对被圈定的核心集生效。

## 6. 只读体检器配合：`audit-tests`

本插件附带只读体检器，对任意目标路径做静态测试膨胀扫描，不修改任何文件：

```bash
python -S <PLUGIN_ROOT>/lib/cli.py audit-tests <target-path> --json
```

退出码语义：

| 退出码 | 含义 | 处置 |
| --- | --- | --- |
| `0` | 无阻断发现（无 `P0 error`；未开 `--strict` 时允许存在 `warn`） | 可直接进入下一门禁；若有 `warn` 结合评审裁决 |
| `2` | 用法、参数错误或显式传入路径不存在 | 修正参数或目标路径后重跑 |
| `3` | 存在阻断级发现（`P0 error`；传入 `--strict` 时含 `warn`） | 阻断级：必须先修复或给出豁免理由 |
| `5` | 体检器读取失败或内部错误 | 排查文件权限或编码异常后重跑 |

`P0 error` 与 `warn` 的区别：

- **`P0 error`**：结构性隔离违规，命中即污染套件——在测试函数内嵌套运行整套兄弟门禁（如 `node --test` / `npm test` / 全仓 `pytest`），或直接继承完整宿主机环境（`os.environ.copy()` 未裁剪、`process.env.PATH` 原样透传）。
- **`warn`**：局部可疑信号，可能是误报——硬编码全局计数断言、超过 400 行且零参数化的大测试文件、按 Issue 编号命名测试文件、裸长休眠（`>=1s`）。交给人工判断或传 `--strict` 升级为阻断。

推荐接入点：

1. **编码切片收尾**：TDD 循环结束后跑一次 `audit-tests <changed-dir> --json`，
   退出码 `3` 时回到 GREEN/REFACTOR 阶段清理，再进入交付声明。
2. **评审前置**：`code-quality-review` 技能将体检结果作为"测试膨胀与
   假安全感"维度的机器证据（见 `../../code-quality-review/SKILL.md`）。
3. **只读边界**：体检器只扫描不改写；修复动作始终由人或 TDD 流程执行。
