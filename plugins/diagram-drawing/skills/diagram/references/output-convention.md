# 产物输出规范（SC-20）

`diagram` 的四个辅助目录共用 `lib/output.py` 与 `lib/cli.py`。默认布局保留
`diagram-drawing-output-tree` 登记例外，不额外拼接技能名。

## final：最终产物

```text
<cwd>/skills-output/drawing/<timestamp>/<diagram-type>/<default-name>
```

- `<timestamp>`：进程级单次时间戳，格式 `%Y%m%d-%H%M%S`，兼容 Windows。
- `<diagram-type>`：`diagram-er`、`diagram-module`、`diagram-sequence`、`diagram-usecase`。
- `<default-name>`：`er-diagram.png`、`module-diagram.png`、`sequence-diagram.png`、
  `sequence-diagram.svg` 或 `usecase-diagram.png`。
- 最终产物交付后保留，由用户按批次审阅、归档或清理。

## companion：伴随交付源码

`sequence --json-file` 生成的 Mermaid 源码是 `companion`，默认命名为
`sequence-diagram.mmd`，与最终 PNG/SVG 同目录保留。显式输出文件改变文件名时，
伴随源码使用相同的文件 stem。该源码用于复算、审阅与后续修改，默认随 final 保留。

## work：过程中间产物

```text
<cwd>/skills-output/drawing/<timestamp>/.work/
```

`lib.output.work_session()` 在退出时默认删除本次 `.work/`。传入 `--keep-work` 后保留，
便于排查 Mermaid CLI 渲染问题。`sequence` 的临时 `.mmd` 与临时 PNG/SVG 均写入该目录。

## 显式输出

`--output` / `--out` 优先级最高：

- 带扩展名视为完整文件路径，例如 `--output out/er.png`。
- 无扩展名视为目录并追加默认文件名，例如 `--output out/`。
- 相对路径基于当前工作目录解析，显式路径可位于统一产物树之外。
- 最终文件和伴随源码采用同目录临时文件加 `os.replace` 原子替换，失败清理临时文件。
- 禁止把最终产物、中间产物或状态写入插件目录。

## 运行与依赖

从插件根目录执行：

```bash
uv run --project <plugin-root> python -m lib.cli env-check
uv run --project <plugin-root> python -m lib.cli er --sql-file input.sql
```

`env-check` 只检查 `REQUIRED_BINS = ("uv", "mmdc")`。时序图渲染需要 `mmdc`，可通过
`npm install -g @mermaid-js/mermaid-cli` 安装。Pillow 图表通过 `lib/fonts.py` 查找字体：
优先 `DIAGRAM_FONT_PATH`，其次运行时系统字体目录，最后使用 Pillow 默认字体。
