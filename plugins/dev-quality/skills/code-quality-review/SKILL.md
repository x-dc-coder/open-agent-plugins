---
name: code-quality-review
description: "Use when reviewing code for structural engineering quality before merge or release: duplication and over-engineering, contract drift, environment and global-state coupling, test bloat with false confidence, and error-handling or observability gaps. Read-only review; does not replace runtime bug hunting, security audits, or fix workflows. 当需要在合并或发布前对代码做结构性工程质量 审查（重复抽象与过度设计、契约漂移、环境与全局状态耦合、测试膨胀与假安全感、 错误处理盲区与可观测性缺口）时使用；只读审查，不替代运行时缺陷定位、安全 审计或缺陷修复流程。"
license: MIT
metadata:
  plugin: dev-quality
  version: "0.2.0"
  requires-bins: ""
  related-skills: "test-driven-development, verification-before-completion"
---

# Code Quality Review

## Overview

聚焦**结构性**工程质量：不看单点语法瑕疵，看会在数周内演化为维护灾难的
系统形状问题。评审默认只读——产出是带证据的发现清单，不是补丁。

**Core principle:** 每条发现必须附带可复核证据（文件、行号、复现命令），
没有证据的直觉不算发现。

## When to Use

- 合并或发布前的结构性质量评审；
- 大型重构或新模块落地后的架构体检；
- 怀疑测试套件存在假安全感时的专项核查。

**不适用：** 单文件内的纯格式/命名挑剔（明确拒绝报为缺陷，见职责边界表）。

## 五大结构性维度

### 1. 重复抽象与过度设计（YAGNI / 伪通用层）

红旗：只有一个调用方的"通用"抽象层；参数表为想象中的未来需求预留；
两份近乎相同的实现因"以后会分化"而共存；单实现接口 + 工厂 + 注册表全家桶。

追问：删掉这层抽象，调用方会更难懂吗？不会，则该层是负债。

### 2. 契约漂移

红旗：接口签名、CLI 参数、错误码、退出码在文档、实现与测试三处不一致；
README 描述的默认值与代码不符；错误码表缺新加的失败路径。

追问：只读文档的人与只读代码的人会得出一致的行为预期吗？

### 3. 环境与全局状态耦合

红旗：隐式依赖宿主机 `PATH`/env 变量（换机器即漂移）；逻辑依赖当前工作
目录；模块级可变全局状态被多处读写；测试通过 `os.environ.copy()` 全量
继承宿主环境。

追问：在干净容器里跑，行为会变吗？会变即耦合。

### 4. 测试膨胀与假安全感

红旗：镜像断言（期望值由被测代码计算）；测 mock 不测行为；单元测试内嵌套
整套兄弟门禁；硬编码无关全局计数；按 Issue 号堆积的同构测试文件；裸长
`sleep`。

追问：对生产代码做一个真实变异，有任何测试失败吗？没有即假安全感。

### 5. 错误处理盲区与可观测性缺口

红旗：静默吞异常（`except: pass`）且无日志；错误上下文在层层包装中丢失
（只剩顶层消息）；失败路径无原子回滚，留下半写状态；输出含敏感信息
未脱敏；失败无法从日志定位到根因。

追问：这条失败路径发生时，值班的人能从证据定位原因并安全恢复吗？

## 职责边界（显式不做）

| 请求类型 | 归属 | 本技能行为 |
| --- | --- | --- |
| 运行时逻辑 bug / 崩溃定位 | 宿主缺陷发现流程（如 `find-bug`，若宿主提供，非本仓库登记技能） | 不替代；可移交线索 |
| 安全漏洞 / OWASP 审计 | 安全审查流程（如 `find-security-bug`，若宿主提供，非本仓库登记技能） | 不替代 |
| 直接落地修复补丁 | 缺陷修复流程（如 `fix-bug`，若宿主提供）或 `test-driven-development` | 默认只读，不改业务代码 |
| 交付前门禁核验 | `verification-before-completion` | 移交，不重复核验 |
| 纯格式化 / 命名风格挑剔 | 无（不构成缺陷） | 明确拒绝报为发现 |

## Workflow

1. **圈定范围**：确认评审目标路径与本轮变更边界（diff 范围优先）。
2. **机器体检先行**：对目标路径跑只读体检器，取得测试膨胀维度的客观数据：

   ```bash
   python -S <PLUGIN_ROOT>/lib/cli.py audit-tests <target-path> --json
   ```

   退出码 `0` 通过（含无 `--strict` 时的纯 `warn`）；`2` 用法或输入路径错误；`3` 存在阻断级发现（`P0 error`，或 `--strict` 下含 `warn`）；`5` 内部或读取失败。若当前处于无命令执行能力的只读沙箱（如外部 A1 评审），须在报告中显式标注“体检器未执行（受限未覆盖）”并转入静态红旗比对，严禁虚构退出码；需要机器体检回执时应优先在可验证沙箱（如 A2）运行或由上层先附体检 JSON。详见
   [../test-driven-development/references/anti-bloat-toolchain.md](../test-driven-development/references/anti-bloat-toolchain.md)。

3. **逐维度核查**：按 [./references/review-checklist.md](./references/review-checklist.md)
   的红旗信号逐条核对五大维度，每条发现附带证据（文件:行号、复现命令、
   体检输出摘录）。
4. **分级输出**：按评审清单的输出格式模板产出发现清单（严重级 / 建议级 /
   明确不构成缺陷项），不直接修改代码。
5. **移交**：涉及修复的发现移交 TDD 流程（`test-driven-development`）或
   宿主缺陷修复流程；交付核验移交 `verification-before-completion`。

## Verification Checklist

- [ ] 每条发现附有文件、行号或可复现命令等真实证据
- [ ] 五大维度逐条核对完毕，未核对项显式标注"未覆盖"
- [ ] 体检器已运行且退出码含义已在报告中解释
- [ ] 职责边界外的请求（安全、运行时 bug、格式挑剔）已移交或拒绝并说明
- [ ] 报告为只读评审结论，未顺手修改业务代码
