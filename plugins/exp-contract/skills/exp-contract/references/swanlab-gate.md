# SwanLab 在线实时流、环境注入与自动门禁同步

## 1. 默认模式与目录

`plugins/exp-contract/lib/exp_contract/swanlab_gate.py` 是唯一实现源。默认 `mode="online"`：
本地 protobuf 与实时 HTTP 云上传并行；没有可用凭据且 `fallback_to_offline=true`（默认）时平滑
回退 `offline`，不阻塞训练。严格 online（回退关闭）在无凭据时以 `SECRET_UNAVAILABLE` 拒绝。

| 模式 | 本地 protobuf | 云上传 | 初始同步状态 |
|---|---|---|---|
| `online` | 是 | 实时 | `online_ready`，执行中 `streaming`，结束按结果记回执 |
| `offline` | 是 | 否 | `not_synced`，由 `sync push` 上传 |
| `local` | 是 | 否 | `not_synced`，可由 `sync push` 上传 |
| `disabled` | 否 | 否 | `disabled` |

目录固定为 `outputs/<run_kind>/<run_id>/swanlab/`。旧版 `swanlab_offline/` 仅在同步读取时作为
兼容回退，不再由新运行创建。侧车文件：

- `swanlab_config.json`：schema v2、请求/实际模式、回退原因、项目/工作区/host、实验名/组/
  job type/标签、日志目录、SwanLab run id 与创建时间。
- `contract_init_config.json`：有效参数与 `exp_contract` 溯源对象（契约 run id、exp slug、kind、
  node、prereg/spec/git/env 哈希、seed）；秘密扫描命中时拒绝写入。
- `offline_config.json`：offline/local 运行创建时写入。

`run_id` 是契约运行身份，`swanlab_run_id` 是 SwanLab 实验身份；两者不得混用。SwanLab API 路径为
`username/project_name/<swanlab_run_id>`，显示实验名默认等于契约 `run_id`，但名称不唯一。

## 2. `exec` 与 `swanlab-env`

```powershell
uv run --project <PLUGIN_ROOT> exp-contract exec --run-id <run_id> -- <command>
uv run --project <PLUGIN_ROOT> exp-contract swanlab-env --run-id <run_id> --format json
```

`exec` 支持 `--resume`、`--swanlab-id`、`--swanlab-mode`、`--finish-on-exit`、`--timeout`。
无论 online 来自显式参数还是运行记录，构建子进程环境时都会重新检测凭据；默认回退 offline，
严格 online 无凭据时拒绝执行。
它在子进程环境副本中注入：

| 变量 | 来源/含义 |
|---|---|
| `SWANLAB_MODE` | 实际模式，可能由请求 online 回退为 offline |
| `SWANLAB_LOG_DIR` | 当前运行的 `swanlab/` 目录 |
| `SWANLAB_PROJECT_NAME` / `SWANLAB_WORKSPACE` | 契约 SwanLab 配置或运行项目 |
| `SWANLAB_EXPERIMENT_NAME` | 契约 `run_id` |
| `SWANLAB_EXPERIMENT_GROUP` | `exp_slug` |
| `SWANLAB_EXPERIMENT_JOB_TYPE` | `run_kind` |
| `SWANLAB_EXPERIMENT_TAGS` | 用户标签加 `kind:*`、`node:*`、`prereg:*` |
| `EXP_CONTRACT_SWANLAB_CONFIG` | `swanlab_config.json` 的绝对路径 |
| `EXP_CONTRACT_ROOT` / `EXP_CONTRACT_RUN_ID` / `EXP_CONTRACT_OUTPUT_DIR` | 契约溯源 |
| `SWANLAB_API_HOST` / `SWANLAB_WEB_HOST` | 配置存在时注入 |
| `SWANLAB_RUN_ID` / `SWANLAB_RUN_RESUME=must` | 仅续跑且存在记录或显式 id 时注入 |

`swanlab-env` 永不注入或输出 `SWANLAB_API_KEY`；`exec` 仅在子进程副本中按需注入密钥。
`exec` 将子进程原始返回码作为自身退出码；`--finish-on-exit` 仅在返回码为 0 时记成功，否则记失败。
`--finish-on-exit` 按子进程返回码写运行成功/失败终态。online 执行结束追加同步回执；失败按
`failed_network` 或 `failed_policy` 分类，错误与 stdout/stderr 均脱敏。

## 3. 凭据与连通性

凭据检测与读取顺序：

1. OS Keychain（服务名 `exp-contract`，用户名 `SWANLAB_API_KEY`）；
2. 本机独立 `secrets.env`（`EXP_CONTRACT_SECRETS_FILE` 或默认用户配置目录，严格权限检查）；
3. 进程环境 `SWANLAB_API_KEY`；
4. 官方 `swanlab login` 的 `.swanlab` 配置或匹配 host 的 `.netrc` 登录态。

```powershell
uv run --project <PLUGIN_ROOT> exp-contract sync doctor --online --host <host>
swanlab ping
swanlab verify
```

doctor 只读检查 SDK 版本与 `run series`（>=0.9.0）、`define_metric`（>=0.10.0）、
`run histograms`（>0.10.4）；`--online` 时运行 ping 与 verify。项目/运行查询的
`404 Not_Found` 通常是 host 实例不匹配，不是项目不存在；凭据按实例隔离。

## 4. 单步 `sync push`

```powershell
uv run --project <PLUGIN_ROOT> exp-contract sync push --dry-run
uv run --project <PLUGIN_ROOT> exp-contract sync push --run-id <run_id>
uv run --project <PLUGIN_ROOT> exp-contract sync push --id <swanlab_run_id> --project <project> --workspace <workspace> --host <host>
```

参数：可重复 `--run-id`、`--dry-run`、`--id`（增量同步到既有 SwanLab run）、`--project`、
`--workspace`、`--host`、`--timeout`。`--force` 可重传已 synced 条目；`--include-voided` 仅绕过
作废限制，不能绕过秘密扫描。不存在 prepare/approve/execute 或人工审批步骤。

自动资格判定：

- 默认允许 `official`、`quick`、`smoke`，允许脏树与未跟踪探索改动；
- `voided` 默认不合格；`deprecated` 等不在 `allow_kinds` 默认集合；
- 日志目录缺失、仅含侧车元数据或秘密模式命中均不合格；
- 扫描文本后缀（json/jsonl/txt/log/yaml/yml/md/csv，单文件不超过 2 MiB）与运行元数据，
  只记录 `files_scanned`、类别与命中计数，不记录秘密值；
- 已投影为 `synced` 的条目默认跳过。

上传目标选择运行目录中首个 `run-*`，否则使用日志根目录。命令优先使用配置的
`swanlab_command`，否则实验仓库有 `pyproject.toml` 且 uv 可用时使用
`uv run --project <exp_root> python -m swanlab sync <target>`，否则用当前 Python。可附加
`-p`、`-w`、`--host`、`--id`。密钥只进入子进程环境。

online `exec` 开始时追加 `sync_streaming`，结束时追加 `sync_completed` 或 `sync_failed`。
每条结果只追加到 `sync/receipts.jsonl`，并镜像 `sync/sync_receipts.jsonl`。字段为
`schema_version`、`receipt_id`、`run_id`、`node_id`、`mode`、`status`、开始/结束 UTC、
`swanlab_run_id`、可选 `remote_url` 与脱敏 `error_redacted`。成功追加 `sync_completed`，失败追加
`sync_failed`，更新台账 `sync_status` 与 `sync_receipt_id`。单条失败不阻断其余，但最终退出 1。

## 5. 状态与只读 MCP

完整 `sync_status` 集合为 `online_ready`、`streaming`、`not_synced`、`disabled`、
`synced`、`failed_network`、`failed_policy`；对应同步事件为 `sync_streaming`、
`sync_completed`、`sync_failed`。

```powershell
uv run --project <PLUGIN_ROOT> exp-contract sync status
uv run --project <PLUGIN_ROOT> exp-contract ledger show --run-id <run_id>
```

`sync status` 返回默认模式、状态计数、凭据来源/布尔值、总回执数与最近回执。MCP
`ledger_get_sync_status` 支持 `sync_status` 与 `limit` 过滤，返回匹配运行、状态计数与最近脱敏
回执；零写盘、零网络、不读取密钥、不触发同步。

## 6. Hook 与干净树输出守卫

在实验工作区内：

- 裸 `swanlab sync` 被 `PreToolUse` 拒绝，代码 `USE_CONTRACT_SYNC`，改用 `exp-contract sync push`；
- 裸 `swanlab api --save` 或保存到实验根目录被拒绝，代码 `SWANLAB_SAVE_UNTRACKED_GUARD`；
- 必须显式写 `outputs/<kind>/<run_id>/<file>.json` 或
  `skills-output/exp-contract/swanlab/<timestamp>/<file>.json`；
- `sync/receipts.jsonl` 与镜像受保护，只能由 CLI 追加，Agent 不得伪造或改写。

## 7. 与 CANONICAL 解耦

同步状态、SwanLab run id、远端 URL、回执与同步时间均不写入 `canonical/`。`sync push` 不递增
`CANONICAL` 版本。晋升严格只接受 `official`、干净树、签名 Tag、已验证/已评测且契约有效的运行；
SwanLab 在线或同步成功本身不构成晋升资格。
