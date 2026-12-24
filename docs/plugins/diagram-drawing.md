# diagram-drawing

图表生成与校验插件，版本 `1.0.0`。以统一 Core CLI 覆盖四类图表的生成、渲染与产物管理，面向学术论文与技术文档场景开箱即用。

## 核心能力与适用场景

- 统一命令入口：四个绘图子命令共用同一 CLI 与退出码契约，`--json` 模式输出单一 JSON 信封，诊断写入 stderr。
- 学术场景优先：单表 ER 图（Chen 风格）、功能模块图（树形）、UML 时序图、用例图（Actor-UseCase）均按论文排版习惯生成。
- 产物可复算：时序图 JSON 会同时生成伴随的 `.mmd` 源文件，便于审阅、修改与复算。
- 宿主 Hook 守卫：内置 `SessionStart` / `PreToolUse` / `PostToolUse` / `Stop` 四事件 Hook，提供输出位置与明文密钥检查。

## 支持的四类图表与输入格式

| 类型 | 输入格式 | 命令 | 默认输出文件 |
| --- | --- | --- | --- |
| ER 图 | SQL DDL 文件（`.sql`，支持 `--dialect mysql` 等） | `er --sql-file input.sql [--dialect mysql] [--scale 4] [--downsample]` | `diagram-er/er-diagram.png` |
| 功能模块图 | 树形 JSON 文件（`.json`） | `module --json-file module.json [--scale N] [--downsample] [--no-auto-crop]` | `diagram-module/module-diagram.png` |
| 时序图 | JSON 文件或 Mermaid `.mmd` 文件 | `sequence (--json-file <file>.json \| --mmd-file <file>.mmd) [--scale 2] [--bg white] [--format png\|svg]` | `diagram-sequence/sequence-diagram.png` 或 `.svg` |
| 用例图 | Actor-UseCase JSON 文件（`.json`） | `usecase --json-file usecase.json [--scale N] [--downsample]` | `diagram-usecase/usecase-diagram.png` |

## 环境要求

- Python >= 3.11，通过 `uv` 管理。
- `mmdc`（Mermaid CLI）：仅时序图渲染需要，通过 `npm install -g @mermaid-js/mermaid-cli` 安装。

## 快速上手

```bash
# 1. 环境检查
uv run --project <plugin-root> python <plugin-root>/lib/cli.py env-check --json

# 2. 由 SQL DDL 生成 ER 图
uv run --project <plugin-root> python <plugin-root>/lib/cli.py er --sql-file input.sql --json

# 3. 由 JSON 生成时序图（同时得到伴随 .mmd）
uv run --project <plugin-root> python <plugin-root>/lib/cli.py sequence --json-file sequence.json --format png --json
```

稳定退出码：`0` 成功；`2` 用法或输入错误；`3` 校验失败；`5` 外部依赖缺失或内部错误。

## 输出目录规范

- 默认目录：`<cwd>/skills-output/drawing/<时间戳>/<diagram-type>/<默认文件名>`。
- 渲染临时文件位于同批次 `.work/`，默认清理；`--keep-work` 显式保留。
- `--output` / `--out` 优先于默认路径：带扩展名按文件处理，无扩展名按目录处理并追加默认文件名。

## 常见问题

1. `mmdc` 未安装：时序图子命令返回退出码 `5`，先执行 `npm install -g @mermaid-js/mermaid-cli`。
2. ER 图校验失败：确认 `.sql` 为单表可解析 DDL，必要时指定 `--dialect`。
3. 图像过大或过小：使用 `--scale N` 调整比例，`--downsample` 降低分辨率。
