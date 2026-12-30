# exp-contract — 科研实验契约与跨机治理插件

`exp-contract` 为可复现科研实验提供“预注册 → 冻结 → 运行 → 门禁 → 对账 → 评测复算 → 权威索引
晋升 → SwanLab 自动门禁同步”的完整契约工作流。插件包含：

- **核心 CLI（`exp-contract`）**：预注册、不可变 `run_id`、逐行续跑、门禁止损、作废、产物对账、
  评测复算、`CANONICAL`、守卫钉、环境画像、SwanLab 在线流与自动同步。
- **SwanLab 技能与脚本**：官方 SDK/CLI 能力参考、分析流程、单运行绘图与跨运行对比。
- **只读 MCP（`exp-contract-ledger`）**：7 个只读工具，零写盘、零网络、输出脱敏。
- **Tier 1 Hook 守卫**：单份 `hooks.yaml` + 三端薄 Adapter，拦截受保护文件直写、裸同步与
  污染干净树的裸 `--save`。

## 目录结构

```text
plugins/exp-contract/
├── plugin.json / .claude-plugin/plugin.json / mcp_config.json   # 生成清单与 MCP 注册
├── hooks.yaml / hooks.json / hooks/                             # Tier 1 声明与生成适配器
├── lib/exp_contract/                                            # CLI、状态机、同步与 Hook 策略
├── skills/exp-contract/                                         # 主技能与格式/协议参考
├── skills/swanlab/                                              # SwanLab 技能、四份参考、两个绘图脚本
├── tests/
├── README.md / CHANGELOG.md / THIRD_PARTY_NOTICES.md
└── pyproject.toml / uv.lock                                     # 仅 PyYAML 与 keyring；不捆绑 swanlab
```

## v0.2.0 SwanLab 契约

- **默认 `online`**：本地 protobuf 写 `outputs/<kind>/<run_id>/swanlab/` 并实时上传；无凭据时
  自动回退 `offline`，不阻塞训练。`offline`/`local` 可稍后上传，`disabled` 不记录。
- **零侵入执行**：`exp-contract exec --run-id <run_id> -- <command>` 注入模式、日志目录、项目/
  工作区、实验名/组/job type/标签与 `EXP_CONTRACT_SWANLAB_CONFIG`；续跑自动注入
  `SWANLAB_RUN_ID` 与 `SWANLAB_RUN_RESUME=must`。`swanlab-env` 输出无密钥环境。
- **单步自动同步**：`exp-contract sync push [--dry-run] [--run-id ...] [--id ...]` 一次完成秘密
  扫描、资格判定、上传、回执与台账更新，无人工审批步骤。默认允许 `official`/`quick`/`smoke`
  与脏树探索运行，阻止 `voided` 与秘密命中。`--include-voided` 不能绕过秘密扫描。
- **完全解耦**：回执只追加到 `sync/receipts.jsonl` 及 `sync/sync_receipts.jsonl`；同步状态、
  SwanLab id 与远端 URL 不进入 `canonical/`，不递增 `CANONICAL` 版本。
- **四层凭据**：OS Keychain、独立 `secrets.env`、`SWANLAB_API_KEY`、官方 `swanlab login`
  的 `.netrc` / `.swanlab`。只注入子进程环境，不落盘、不回显。
- **连通性诊断**：`exp-contract sync doctor --online` 检查 SDK 版本、凭据、ping 与 verify。
  项目查询 `404 Not_Found` 优先排查 host 实例不匹配。

```powershell
uv run --project <PLUGIN_ROOT> exp-contract exec --run-id <run_id> -- python train.py
uv run --project <PLUGIN_ROOT> exp-contract sync doctor --online
uv run --project <PLUGIN_ROOT> exp-contract sync push --dry-run
uv run --project <PLUGIN_ROOT> exp-contract sync push --run-id <run_id>
```

## Hook 守卫

策略唯一实现为纯标准库 `lib/exp_contract/hook_guard.py`，三端 Adapter 只做归一化与协议翻译。
作用域仅为存在 `.exp-contract.yaml`（或冻结预注册/`CANONICAL.json`）的实验工作区，普通项目不干扰。

`PreToolUse` 保护 `canonical/`、`runs/` 台账与运行记录、冻结预注册、同步回执、守卫钉及已
`finalized=true` 的 manifest 与封存产物，并拦截：

- 裸 `swanlab sync`：`USE_CONTRACT_SYNC`，改用 `exp-contract sync push`；
- 裸 `swanlab api --save` 或保存到实验根：`SWANLAB_SAVE_UNTRACKED_GUARD`，必须显式保存到
  `outputs/<kind>/<run_id>/` 或 `skills-output/exp-contract/swanlab/<timestamp>/`；
- 正文/命令中的明文秘密：`SECRET_DETECTED`。

`PostToolUse` 复验契约 JSON/YAML 与冻结/快照哈希；`Stop` 检查未终态运行、未验证或未封存产物及
冻结哈希漂移。Hook 只读、fail-open，不输出秘密。

## 只读 MCP

```powershell
uv run --project <PLUGIN_ROOT> python -m exp_contract mcp self-check
uv run --project <PLUGIN_ROOT> python -m exp_contract mcp serve
```

| 工具 | 能力 |
|---|---|
| `ledger_list_runs` | 按项目、课题、节点、类型、状态、标签与时间过滤，游标分页 |
| `ledger_get_run` | 运行记录、投影、近期事件、产物/评测/守卫元数据与作废标记 |
| `ledger_get_canonical` | 当前或指定快照、指针与 SHA-256 完整性校验 |
| `ledger_get_sync_status` | 默认模式、同步状态计数、匹配运行与最近脱敏回执；不触发同步 |
| `ledger_diff_canonical` | 两个快照的条目、撤回与绑定差异 |
| `ledger_get_env_profile` | 按节点与可选时间/哈希读取脱敏环境画像 |
| `ledger_verify_report` | 零写盘校验运行、数字包或 CANONICAL |

## 核心业务契约

- 推荐顺序：`eval` → `manifest finalize` → `verify` → `eval --replay --atomic`；已封存
  `manifest.json` 字节级不可变，后续 `eval` 不原地改写。
- `official` 要求签名 Tag、冻结哈希一致、干净树与验证通过；受控运行侧车允许同一干净提交连续
  运行。`smoke`/`quick` 永不进入 `CANONICAL`，但可同步到 SwanLab 供探索。
- `CANONICAL` 晋升严格限于 `official` + 干净树 + 签名 Tag + 已验证/已评测 + 同步解耦。
- 环境画像分 `public`/`fingerprint`/`secret` 三级；秘密只记录存在性，路径统一脱敏。
- SwanLab 绘图脚本支持三种指标响应格式；`--help` 与纯 JSON 解析不导入第三方库，渲染时才要求
  matplotlib。默认图表落 `<cwd>/skills-output/exp-contract/swanlab/<timestamp>/`。

## 技能入口

- [skills/exp-contract/SKILL.md](./skills/exp-contract/SKILL.md)：实验契约主工作流。
- [skills/swanlab/SKILL.md](./skills/swanlab/SKILL.md)：SwanLab SDK、CLI、分析、绘图与同步。

## 验证

```powershell
uv run --project <PLUGIN_ROOT> python -m pytest <PLUGIN_ROOT>/tests/
node --test <PLUGIN_ROOT>/tests/test_hooks.mjs
```

版本历史见 [CHANGELOG.md](./CHANGELOG.md)；许可证见 [LICENSE](./LICENSE)；第三方引用见
[THIRD_PARTY_NOTICES.md](./THIRD_PARTY_NOTICES.md)。
