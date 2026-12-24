# diagram-drawing

图表生成与校验插件，支持 ER 图、模块图、时序图和用例图。

- 可见性：`public`
- 版本：`1.0.0`
- 技能：`diagram`
- Harness 档位：Tier 1

## 运行入口

进入插件根目录后，使用统一 Core CLI：

```bash
uv run --project <plugin-root> python -m lib.cli env-check
uv run --project <plugin-root> python -m lib.cli er --sql-file input.sql
uv run --project <plugin-root> python -m lib.cli module --json-file module.json
uv run --project <plugin-root> python -m lib.cli sequence --json-file sequence.json
uv run --project <plugin-root> python -m lib.cli usecase --json-file usecase.json
```

四个辅助目录保留 `scripts/cli.py` 作为兼容入口，实际逻辑统一由 `lib/cli.py` 实现。
外部依赖清单固定为 `uv` 与 `mmdc`；`mmdc` 可通过 `npm install -g @mermaid-js/mermaid-cli` 安装。

## Tier 1 Hooks

插件通过单份 `hooks.yaml` 声明 `SessionStart`、`PreToolUse`、`PostToolUse`、`Stop`
四个通用事件。`hooks.json`、`hooks/hooks.json`、`hooks/runtime.json` 与
`hooks/core/`、`hooks/adapters/` 由共享 Generator 确定性生成。

策略唯一事实源是 `lib/guard.py`，由 `lib.cli guard` 调用。Guard 顶层仅使用 Python
标准库，Pillow、sqlglot 与四个渲染模块均在绘图子命令内部懒加载。Hook 异常采用
fail-open，已产生的 `deny` 由 Adapter 原样传递。

## 产物生命周期

- `final`：`<cwd>/skills-output/drawing/<timestamp>/<diagram-type>/<default-name>`，交付后保留。
- `companion`：时序图 JSON 生成的 `.mmd` 与最终 PNG/SVG 同目录保留，用于复算与审阅。
- `work`：渲染临时文件位于同批次的 `.work/`，默认清理；`--keep-work` 显式保留。
- `.state/`：当前插件不使用跨会话状态目录。

`--output` / `--out` 优先于默认路径；带扩展名按文件处理，无扩展名按目录处理。
最终文件与伴随源码使用同目录临时文件加 `os.replace` 原子写入。插件目录禁止写入运行产物。
