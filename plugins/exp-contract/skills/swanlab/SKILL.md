---
name: swanlab
description: "SwanLab 实验跟踪、查询、分析与可视化：使用 Python SDK 记录指标和媒体，通过 swanlab api 查询运行、筛选实验，并在 exp-contract 工作区使用默认在线实时流、自动门禁单步同步与干净树输出保护。 Use when writing SwanLab tracking code, logging metrics or media, querying experiments, plotting loss curves, comparing runs, checking SwanLab connectivity, or running contract-managed SwanLab sync. 当用户需要记录训练指标、查询 SwanLab 实验数据、画指标图、对比运行、排查登录与主机 问题、在线跟踪或同步离线日志时使用。边界：仅处理 SwanLab 与 exp-contract 集成，不替代实验 预注册、CANONICAL 晋升或产品其他实验追踪器。"
license: MIT
compatibility: Requires Python >= 3.10 and uv. SwanLab SDK is supplied by the target experiment environment; live online mode needs credentials, while offline mode works without them. Plot scripts need matplotlib only when rendering and support pure-JSON parsing without it.
metadata:
  plugin: exp-contract
  version: "0.2.0"
  requires-bins: "uv"
  related-skills: "exp-contract"
---

# SwanLab — 跟踪、查询、分析与契约同步

SwanLab 是 AI 训练实验追踪平台。本技能覆盖两类任务：用 Python SDK 写跟踪代码，以及用
`swanlab api` 查询指标、日志、摘要、媒体与直方图。在 `.exp-contract.yaml` 工作区内，优先通过
`exp-contract exec` 注入运行环境，通过 `exp-contract sync push` 上传离线日志。

`<PLUGIN_ROOT>` 指包含 `pyproject.toml` 与本插件 `lib/exp_contract/` 的目录。CLI 入口：

```powershell
uv run --project <PLUGIN_ROOT> exp-contract --help
```

## 1. 参考路由

| 用户任务 | 读取或执行 |
|---|---|
| 写 `init`/`log`/`finish`、媒体或续跑代码 | [sdk-quickstart.md](references/sdk-quickstart.md) |
| CLI 查询指标、摘要、日志、筛选、自建实例管理 | [cli-reference.md](references/cli-reference.md) |
| 数据模型、路径、字段、过滤器语法与环境变量 | [swanlab-concepts.md](references/swanlab-concepts.md) |
| 分析单次运行或整个项目、生成实验报告 | [analysis-guide.md](references/analysis-guide.md) |
| 单次运行指标折线图 | [plot_metrics.py](scripts/plot_metrics.py) |
| 跨运行对比、归一化与 running best | [runs_benchmark.py](scripts/runs_benchmark.py) |
| 在线流式执行训练 | `exp-contract exec --run-id <run_id> -- <command>` |
| 查看无密钥的 SDK 注入环境 | `exp-contract swanlab-env --run-id <run_id>` |
| 检查 SDK、凭据与网络 | `exp-contract sync doctor --online` |
| 上传离线日志 | `exp-contract sync push` |

## 2. 快速消歧

| 用户说法 | 下一步 |
|---|---|
| “记录训练” / “log metrics” | SDK quickstart |
| “记录图像、音频、文本” | SDK quickstart 的 Media 两种写法 |
| “loss 曲线” / “实验指标” | `run series` 发现键，再 `run metrics` |
| “梯度 / 权重分布” | `run series --type histogram`，再 `run histograms` |
| “筛选实验” | `run filter` 与 filter query 语法 |
| “我的实验” / “列出运行” | `run list`，默认分页 |
| “对比多个运行” | `runs_benchmark.py` |
| “实验配置” | `run info` 的 `profile.config.<key>.value` |
| “控制台输出” | `run logs`；大批量用 `run export-logs` |
| “记录了哪些指标” | `run series` |
| “能联网吗” / “登录了吗” | `sync doctor --online` 或 `ping` + `verify` |
| “项目找不到” / 查询 404 | 先核对 host 实例，不要反复翻页 |
| “分析这个项目 / 写报告” | analysis guide 的 project pipeline |
| “上传离线记录” | `exp-contract sync push`，不是裸 `swanlab sync` |

## 3. SDK 版本能力

| 版本 | 能力 |
|---|---|
| SDK `< 0.9.0` | 无 `run series`；仅旧实验回退到 `run column` / `run columns` |
| SDK `>= 0.9.0` | 用 `run series` 发现指标键；旧 column 命令已废弃且不适用于多视图实验 |
| SDK `>= 0.10.0` | 支持 `swanlab.define_metric()` 自定义 X 轴 |
| SDK `> 0.10.4` | 支持 `run histograms` 与 `run metrics --x-axis` / `--range-type custom` |

版本不满足时升级目标实验环境的 SwanLab，不猜测命令参数。

## 4. 运行模式与契约实时集成

| 模式 | 本地 protobuf | 实时云上传 | 用途 |
|---|---|---|---|
| `online` | 是，`outputs/<kind>/<run_id>/swanlab/` | 是 | exp-contract 默认；未认证时自动平滑回退 `offline`，不阻塞训练 |
| `offline` | 是，同一 `swanlab/` 目录 | 否 | 稍后单步 `exp-contract sync push` |
| `local` | 是 | 否 | 隔离环境，无账号；也可由契约同步上传 |
| `disabled` | 否 | 否 | 完全关闭 SwanLab 记录 |

官方 SDK 在未登录的非交互环境中可能直接报错；exp-contract 的差异是默认 `online` 且
`fallback_to_offline` 默认开启。可在创建运行或执行时用 `--swanlab-mode` 明确选择模式。

### 4.1 零侵入执行与环境

```powershell
uv run --project <PLUGIN_ROOT> exp-contract exec --run-id <run_id> -- python train.py
uv run --project <PLUGIN_ROOT> exp-contract exec --run-id <run_id> --resume --swanlab-id <swanlab_run_id> -- python train.py
uv run --project <PLUGIN_ROOT> exp-contract swanlab-env --run-id <run_id> --format json
```

`exec` 在子进程环境副本中注入 `SWANLAB_MODE`、`SWANLAB_LOG_DIR`、
`SWANLAB_PROJECT_NAME`、`SWANLAB_WORKSPACE`、`SWANLAB_EXPERIMENT_NAME`、
`SWANLAB_EXPERIMENT_GROUP`、`SWANLAB_EXPERIMENT_JOB_TYPE`、`SWANLAB_EXPERIMENT_TAGS`、
`EXP_CONTRACT_SWANLAB_CONFIG` 与契约根/运行/输出目录；有项目或 host 配置时也注入
`SWANLAB_API_HOST` / `SWANLAB_WEB_HOST`。密钥仅按需注入 `exec` 子进程，`swanlab-env` 永不输出密钥。

运行目录中的 `contract_init_config.json` 保存有效参数与 `exp_contract` 溯源元数据；
`swanlab_config.json` 保存模式、host、项目、标签与 SwanLab run id，`EXP_CONTRACT_SWANLAB_CONFIG`
实际指向后者。需要把初始化元数据载入 SDK 时显式读取前者，例如
`config=os.environ.get("EXP_CONTRACT_SWANLAB_CONFIG")` 会读取后者，二者不要混用。

续跑且存在 `swanlab_run_id` 时，自动注入 `SWANLAB_RUN_ID` 与 `SWANLAB_RUN_RESUME=must`；也可用
`--swanlab-id` 显式指定。`--finish-on-exit` 可让 `exec` 按子进程退出码写入运行终态。

### 4.2 单步自动门禁同步

```powershell
uv run --project <PLUGIN_ROOT> exp-contract sync push --dry-run
uv run --project <PLUGIN_ROOT> exp-contract sync push --run-id <run_id>
uv run --project <PLUGIN_ROOT> exp-contract sync push --id <swanlab_run_id> --project <project> --workspace <workspace> --host <host>
```

`sync push` 一次完成秘密扫描、资格判定、上传、回执与台账更新，没有人工审批步骤：

- 默认允许 `official`、`quick`、`smoke` 与脏树探索运行；SwanLab 标签含 `kind:<run_kind>`，
  `job_type` 为运行类型。`deprecated` 不在默认允许集合。
- `voided` 与秘密模式命中默认阻止；`--include-voided` 仅绕过作废限制，不能绕过秘密扫描。
- 扫描文本日志与运行元数据，只记录类别和计数，不记录秘密值。
- 上传前跳过已 `synced` 的运行；`--force` 可强制重传，`--id` 用于增量同步到既有 SwanLab run。
- 每条结果只追加到 `sync/receipts.jsonl`，并镜像 `sync/sync_receipts.jsonl`；禁止直接改写。
- 同步与 `CANONICAL` 100% 解耦：不写指针、快照或 canonical 事件，不递增版本。

## 5. 连通性预检

```powershell
uv run --project <PLUGIN_ROOT> exp-contract sync doctor --online --host <host>
swanlab ping
swanlab verify
```

先确认可达性，再确认凭据有效与登录实例匹配目标项目。四类可用凭据为：OS Keychain、
本机独立 `secrets.env`、环境变量 `SWANLAB_API_KEY`、官方 `swanlab login` 保存的
`.netrc` / `.swanlab` 登录态。`sync doctor` 只报告来源与布尔值，不输出秘密值。

项目或运行查询出现 `404 Not_Found` 通常是 host 实例不匹配（例如公共 `swanlab.cn` 与自建实例），
不是项目不存在。核对 `verify` 显示的 host，再使用 `--host` 与对应实例的凭据。

## 6. 行为约束与干净树

1. 仅在用户明确要求“全部 / fetch all”时使用 `--all`；列表命令默认 `--page_num` / `--page_size`。
2. 先运行 `run series PATH` 发现具体键，再执行 `run metrics`、`run medias` 或 `run histograms`。
3. `run metrics` 与 `run logs` 默认加 `--ignore-timestamp`，除非用户明确需要时间戳。
4. 大数据用 `--save` 落盘，再用脚本 `--data` 读取，避免重复拉取。
5. **`SWANLAB_SAVE_UNTRACKED_GUARD`**：契约工作区内禁止裸 `--save`，禁止把图表写到
   `<exp_root>` 根目录。总是显式指定 `--save outputs/<kind>/<run_id>/<file>.json` 或
   `--save skills-output/exp-contract/swanlab/<timestamp>/<file>.json`，保持正式运行干净树。
6. **`USE_CONTRACT_SYNC`**：实验工作区内使用 `exp-contract sync push` 替代裸 `swanlab sync`。
7. 不把 API key 写入命令行、仓库、日志、回执或对话；示例统一使用 `${SWANLAB_API_KEY}` 或
   `os.environ["SWANLAB_API_KEY"]`。

## 7. 脚本输出与依赖

两个脚本均支持 SDK 当前 `{keys,list}`、CLI `--save` 的 `{ok,errmsg,data}` 外壳和旧版
`{key:[{step,value}]}` 三种格式。未传 `-o/--output` 时默认写入
`<cwd>/skills-output/exp-contract/swanlab/<YYYYMMDD-HHMMSS>/metrics_chart.png` 或 `benchmark.png`。
显式目录会自动追加默认文件名，显式文件路径保持不变。

`--help` 与纯 JSON 解析不导入 `swanlab`、`numpy` 或 `matplotlib`。仅渲染时延迟导入 matplotlib；
缺少渲染依赖时返回清晰安装提示与退出码 2。`--json` 输出单个 JSON envelope，进度与错误走 stderr。
