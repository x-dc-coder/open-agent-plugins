# open-agent-plugins

面向多宿主 AI Agent 的开源插件市场，提供开箱即用的技能插件。每个插件包含统一的 Core CLI、跨宿主 Hook 与完整文档，安装后即可直接使用。

当前收录以下插件：

| 插件 | 版本 | 简介 | 外部依赖 | 详细文档 |
| --- | --- | --- | --- | --- |
| `dev-quality` | `0.2.0` | 开发质量与工程验证：TDD 红绿循环、防膨胀只读体检、结构性代码审查与完成前证据核验 | Python 3.11+（无第三方运行时依赖） | [dev-quality.md](docs/plugins/dev-quality.md) |
| `diagram-drawing` | `1.0.0` | 图表生成与校验：ER 图、功能模块图、时序图、用例图 | `uv`、`mmdc`（仅时序图需要） | [diagram-drawing.md](docs/plugins/diagram-drawing.md) |
| `exp-contract` | `0.2.0` | 科研实验契约与跨机治理：预注册冻结、运行台账、权威快照、只读 MCP 与 SwanLab 自动同步 | `uv`、`git`（SwanLab SDK 由目标实验环境提供） | [exp-contract.md](docs/plugins/exp-contract.md) |
| `subagent-dispatch` | `0.4.1` | 模型优先的外部编排：按能力标签选模型、跨载体派发（支持 `grok` 兜底与 `tianshu` CVM）与分级验收 | Python 3.11+；按所选模型需要 `grok` / `claude` / `step` / `tianshu`（`tianshu` 需 Node.js `^24.22.1 \|\| ^26.12.1`） | [subagent-dispatch.md](docs/plugins/subagent-dispatch.md) |

## 多宿主快速安装

### Claude Code（Marketplace 方式）

```bash
claude plugin marketplace add x-dc-coder/open-agent-plugins
claude plugin install dev-quality
claude plugin install diagram-drawing
claude plugin install exp-contract
claude plugin install subagent-dispatch
```

安装完成后重启会话，插件技能即可通过技能名直接调用。

### Antigravity

在 Antigravity 插件设置中添加本仓库作为插件源（入口为 `.agents/plugins.json`），按名称安装 `dev-quality`、`diagram-drawing`、`exp-contract` 与 `subagent-dispatch`。

### Verdor

本仓库每个插件根目录均提供 Verdor 原生最小 `manifest.json`（`schemaVersion: 1`，`runtime: {"kind": "assets"}`，`skillDirs: ["skills"]`）：

- **市场源方式**：在 Verdor 设置的市场源中添加本仓库 `https://github.com/x-dc-coder/open-agent-plugins`（类型 `agent_marketplace_git`），按需安装 `dev-quality`、`diagram-drawing`、`exp-contract` 与 `subagent-dispatch`。
- **离线扁平包方式**：在 GitHub Releases 下载 `<plugin>-v<version>.zip` 与 `.sha256` 校验文件，确认哈希一致后直接解压到 `~/.verdor/daemon/plugins/<plugin>/`（归档根目录即包含 `manifest.json`），随后在 Verdor 插件列表刷新并完成信任授权。
- **说明**：`hooks/hooks.json` 在 Verdor 中属于 `native_only` 组件，仅在底层挂载原生 Hook 引擎且经授权时触发；在内置或非原生 Hook 引擎下仍可直接通过技能与 Core CLI 完整使用。

### 离线 zip 下载

1. 在仓库 GitHub Releases 页面下载对应插件的 `<plugin>-v<version>.zip` 与 `.sha256` 校验文件。
2. 校验完整性后解压到本地任意固定目录。
3. 将解压目录注册为宿主的本地插件源，或按宿主文档挂载。

## 升级与完整性校验

每个导出快照附带 `EXPORT_MANIFEST.json`，记录全量文件清单与 SHA-256。升级或离线下载后建议先校验再安装：

```bash
sha256sum <plugin>-v<version>.zip
# 与对应的 .sha256 文件或 Release 页面哈希比对一致后再安装
```

## 许可证

- 本仓库整体与全部收录插件均采用 MIT License，详见 [LICENSE](LICENSE)。
- 第三方组件声明见各插件目录内的 `THIRD_PARTY_NOTICES.md`。

## 贡献

欢迎提交 Issue 与 Pull Request。提交前请确认：

1. 插件具备自包含的 Core CLI 与技能文档，不依赖私有基础设施。
2. 随附 `LICENSE`（MIT）与 `THIRD_PARTY_NOTICES.md`。
3. 公开文档不含个人绝对路径、私有域名或凭据。
