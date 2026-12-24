---
name: diagram
description: >-
  图表生成统一入口：根据 SQL DDL 或 JSON 输入生成单表 ER 图（Chen 风格）、功能模块图（树形）、
  UML 时序图（Mermaid 渲染）与用例图（Actor-UseCase），产物统一输出到 skills-output/drawing
  产物树。Use when generating ER diagrams, module diagrams, sequence diagrams, or use case
  diagrams for academic papers. 当用户需要生成 ER 图/实体关系图、功能模块图/模块结构图、
  时序图/顺序图、用例图时使用。仅覆盖 ER、模块、时序、用例四类图表。
license: MIT
compatibility: Requires Python >= 3.11 via uv; sequence diagram rendering requires the external mmdc command.
metadata:
  plugin: diagram-drawing
  version: "1.0.0"
  requires-bins: "uv, mmdc"
  related-skills: ""
---

# diagram — 图表生成统一入口

本技能覆盖 ER 图、功能模块图、UML 时序图和用例图。四个辅助目录位于
`skills/diagram/scripts/`，均不是独立技能。

## 1. 统一命令

可从任意工作目录直接执行（无需先 `cd`）：

```bash
uv run --project <plugin-root> python <plugin-root>/lib/cli.py <er|module|sequence|usecase|env-check|guard>
```

辅助目录的 `scripts/cli.py` 仅作为兼容入口，委托给同一个 `lib.cli`。

| 类型 | 输入与命令 | 默认 final | 参考 |
|---|---|---|---|
| `er` | `er --sql-file <file>.sql [--dialect mysql] [--scale 4] [--downsample]` | `diagram-er/er-diagram.png` | [references/er.md](references/er.md) |
| `module` | `module --json-file <file>.json [--scale N] [--downsample] [--no-auto-crop]` | `diagram-module/module-diagram.png` | [references/module.md](references/module.md) |
| `sequence` | `sequence (--json-file <file>.json \| --mmd-file <file>.mmd) [--scale 2] [--bg white] [--format png\|svg]` | `diagram-sequence/sequence-diagram.png` 或 `.svg` | [references/sequence.md](references/sequence.md) |
| `usecase` | `usecase --json-file <file>.json [--scale N] [--downsample]` | `diagram-usecase/usecase-diagram.png` | [references/usecase.md](references/usecase.md) |

所有绘图子命令支持 `--output` / `--out`、`--keep-work` 与 `--json`。
`env-check` 只检查 `uv` 和 `mmdc`。`mmdc` 可通过
`npm install -g @mermaid-js/mermaid-cli` 安装。

## 2. CLI 契约（SC-14 / SC-15）

- `--help` 及子命令 `--help` 退出 `0`，并列出稳定退出码。
- `--json` 模式的 stdout 仅包含单个 JSON 信封，诊断写入 stderr。
- 除 `guard` 从 stdin 读取一个规范化 JSON 请求外，CLI 不等待交互输入。
- 原子写入使用目标同目录临时文件与 `os.replace`，失败时清理临时文件。
- 稳定退出码：`0` 成功（`guard` 合法策略求值含 `decision: "deny"` 亦返回 `0`，决策由信封承载并由宿主 Adapter 翻译）；`2` 用法或输入错误；`3` 校验失败；
  `5` 外部依赖缺失或内部错误。

```bash
uv run --project <plugin-root> python <plugin-root>/lib/cli.py env-check --json
uv run --project <plugin-root> python <plugin-root>/lib/cli.py er --sql-file input.sql --json
uv run --project <plugin-root> python -m lib.cli guard --event SessionStart --json < request.json
```

Guard 返回：

```json
{"status":"ok","data":{"schema_version":1,"decision":"allow","message":"","context":[],"code":"ENV_OK"}}
```

## 3. 产物生命周期（SC-20 / SC-21）

1. `final`：默认写入
   `<cwd>/skills-output/drawing/<timestamp>/<diagram-type>/<default-name>`，交付后保留。
2. `companion`：`sequence --json-file` 生成的 `.mmd` 是伴随源码，默认与最终 PNG/SVG
   同目录保留，文件名为 `sequence-diagram.mmd`；用于复算、审阅和修改。
3. `work`：过程中间产物统一进入同批次 `.work/`，退出时默认清理；`--keep-work`
   显式保留。时序图临时 `.mmd` 与临时 PNG/SVG 均位于该目录。
4. `.state/`：当前技能不使用跨会话状态目录。

`--output` / `--out` 优先于默认路径：带扩展名按完整文件处理，无扩展名按目录处理并
追加默认文件名；相对路径基于当前工作目录。禁止向插件目录写入图表、`.work/` 或 `.state/`。
完整规则见 [references/output-convention.md](references/output-convention.md)。

## 4. Tier 1 Hooks

`hooks.yaml` 声明四个通用事件，Generator 生成三端加载物。策略唯一事实源是
`lib/guard.py`，由 `lib.cli guard` 调用：

- `SessionStart` 检查 `uv`、`mmdc`，缺失时继续执行并注入提示。
- `PreToolUse` 对 `write_file`、`edit_file`、`run_command` 检查明文密钥、个人路径和
  图表输出位置；显式 `--output` / `--out` 优先放行。
- `PostToolUse` 对 `.mmd`、`.puml`、`.plantuml`、`.d2` 做轻量只读语法检查。
- `Stop` 发现 `incomplete` 或 `check_requested` 标记时提醒完成校验。

Guard 与 `lib/cli.py` 顶层仅使用标准库，Pillow、sqlglot 和渲染模块在绘图子命令内懒加载。
Hook 异常 fail-open，已产生的 `deny` 原样传递。

## 5. 使用流程

1. 运行 `env-check`，确认 `uv` 与 `mmdc` 可用。
2. 按用户意图选择 `er`、`module`、`sequence` 或 `usecase`，读取对应输入分册。
3. 准备 SQL DDL 或 JSON 文件，执行统一 CLI；需要时显式指定 `--output`。
4. 检查 final 路径；时序图同时交付 companion `.mmd`。
5. 需要排查渲染时使用 `--keep-work`，完成后由用户审阅、归档或清理产物。

## 6. 参考文档

- [references/er.md](references/er.md)：单表 ER 图（SQL DDL 输入）。
- [references/module.md](references/module.md)：功能模块图（树形 JSON 输入）。
- [references/sequence.md](references/sequence.md)：UML 时序图（JSON → Mermaid → PNG/SVG）。
- [references/usecase.md](references/usecase.md)：用例图（Actor-UseCase JSON 输入）。
- [references/flow.md](references/flow.md)：纯 Mermaid 流程图文字编写参考，由用户或宿主工具渲染；本插件未提供独立 flowchart CLI。
- [references/output-convention.md](references/output-convention.md)：四类产物、显式输出、原子写入与字体查找规范。
