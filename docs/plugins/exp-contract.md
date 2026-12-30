# exp-contract

科研实验契约与跨机治理插件，版本 `0.2.0`。提供“预注册 → 冻结 → 运行 → 门禁 → 对账 → 评测复算 → 权威索引晋升 → SwanLab 自动门禁同步”的可复现实验工作流，附带只读 MCP 服务与跨宿主 Tier 1 Hook 守卫。

## 收录技能

| 技能 | 职责 |
| --- | --- |
| `exp-contract` | 科研实验契约主工作流：预注册校验与冻结、不可变 `run_id`、逐行续跑、受限门禁 DSL、产物对账与离线复算、`CANONICAL` 权威快照、脱敏环境画像与多机回流合并 |
| `swanlab` | SwanLab 实验跟踪、CLI 查询、指标分析与可视化绘图，支持契约工作区内的默认在线实时流、自动门禁单步同步与干净树输出保护 |

## 环境要求

- Python >= 3.10、`uv` 与 `git`。
- 插件自身仅依赖 `PyYAML` 与 `keyring`；SwanLab SDK 由目标实验环境按需提供；绘图脚本仅渲染时要求 `matplotlib`。

## 快速上手

```bash
# 1. 查看 CLI 帮助
uv run --project <plugin-root> exp-contract --help

# 2. 只读检查台账、权威索引与同步状态
uv run --project <plugin-root> exp-contract --exp-root <exp-root> ledger list --limit 20
uv run --project <plugin-root> exp-contract --exp-root <exp-root> canonical show --short
uv run --project <plugin-root> exp-contract --exp-root <exp-root> sync status

# 3. 零侵入运行并自动注入 SwanLab 契约环境
uv run --project <plugin-root> exp-contract exec --run-id <run-id> -- python train.py

# 4. 单步自动门禁同步离线日志
uv run --project <plugin-root> exp-contract sync doctor --online
uv run --project <plugin-root> exp-contract sync push --dry-run
```

稳定退出码：`0` 成功；`1` 内容校验、门禁或同步失败；`2` 前置条件、策略、签名、秘密命中或用法错误。

## 只读 MCP 服务（`exp-contract-ledger`）

插件通过 `mcp_config.json` 声明本地 `stdio` 只读 MCP 服务 `exp-contract-ledger`，提供 7 个零写盘、零网络、输出脱敏工具（`ledger_list_runs`、`ledger_get_run`、`ledger_get_canonical`、`ledger_get_sync_status`、`ledger_diff_canonical`、`ledger_get_env_profile`、`ledger_verify_report`）：

```bash
uv run --project <plugin-root> python -m exp_contract mcp self-check
```

## Hook 守卫边界

内置 Tier 1 四事件 Hook（`SessionStart` / `PreToolUse` / `PostToolUse` / `Stop`），仅在存在 `.exp-contract.yaml`（或既有冻结预注册 / `CANONICAL.json`）的实验工作区内生效，普通项目零干扰：

- `PreToolUse`：保护台账、快照、冻结预注册与已封存产物不被直接改写，并拦截裸 `swanlab sync`、污染干净树的裸 `swanlab api --save` 与明文密钥；
- `PostToolUse` / `Stop`：复验契约文件完整性与未终态/未封存运行；无 Hook 时技能与 CLI 仍可完整运行。

## 上游溯源与许可证

- `skills/swanlab/` 参考文档与绘图脚本改编自 [`SwanHubX/SwanLab-Skill`](https://github.com/SwanHubX/SwanLab-Skill)（v0.3.2，MIT License）。
- 插件整体采用 MIT License，详见插件目录内的 `LICENSE` 与 `THIRD_PARTY_NOTICES.md`。
