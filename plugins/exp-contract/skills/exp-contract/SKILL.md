---
name: exp-contract
description: "科研实验契约与跨机治理工作流：预注册校验、预检准入、冻结与签名 Tag 锚定、不可变 run_id 运行、逐行续跑、门禁止损、显式作废、产物对账、统一评测与离线复算、权威索引 CANONICAL、 环境画像采集以及 SwanLab 默认在线实时流与自动门禁单步同步。Use when managing reproducible experiment contracts, preregistration, run ledgers, artifact reconciliation, canonical snapshots, live SwanLab tracking, or automatic gated sync. 当用户需要设计或执行预注册、创建可复现实验 运行、续跑与对账、作废运行、评测复算、晋升权威快照、采集脱敏环境画像、在线跟踪或同步 SwanLab 日志时使用。流程编排通过插件 CLI 与目标实验仓库的 run_ctx 契约层完成；不绕过权威 入口直接改写受保护台账与快照。"
license: MIT
compatibility: Requires Python >= 3.10, uv and git. Plugin depends only on PyYAML and keyring; SwanLab SDK runs in the target experiment environment. Commands write fixed experiment-tree paths under the resolved experiment root. SwanLab defaults to online with offline fallback and automatic single-step gated sync.
metadata:
  plugin: exp-contract
  version: "0.2.0"
  requires-bins: "uv,git"
  related-skills: "swanlab"
---

# exp-contract — 科研实验契约与跨机治理

本技能编排可复现实验的完整生命周期：预注册冻结 → 预检准入 → 运行创建 → 逐行续跑与门禁
→ 对账评测 → 权威索引晋升 → 自动门禁同步。所有状态写入统一通过 `exp-contract` CLI（其底层
对应目标实验仓库的 `run_ctx` 状态机）完成，不手改 `runs/index.jsonl`、`canonical/` 或
`prereg.frozen.json`。

- 运行入口：`uv run --project <PLUGIN_ROOT> exp-contract <subcommand>`，等价于
  `uv run --project <PLUGIN_ROOT> python -m exp_contract.cli <subcommand>`。
- `<PLUGIN_ROOT>` 为本插件根目录（包含 `pyproject.toml` 与 `lib/exp_contract/`）。
- `<exp_root>` 解析顺序：`--exp-root` > 环境变量 `EXP_CONTRACT_ROOT` > 从当前目录向上查找
  `.exp-contract.yaml`；三者都不存在时命令失败（退出码 2），不静默写入当前目录。

详细格式与协议放在本技能 `references/` 中：

- [run-id-format.md](./references/run-id-format.md)：`run_id`、运行目录、台账事件、锁与轮转、续跑与合并。
- [canonical-schema.md](./references/canonical-schema.md)：预注册、冻结、CANONICAL、快照、数字包与守卫钉。
- [env-fingerprint.md](./references/env-fingerprint.md)：环境 schema 分级、脱敏采集、跨机对比与密钥提供者。
- [swanlab-gate.md](./references/swanlab-gate.md)：SwanLab 在线实时流、环境注入与 `sync push` 自动门禁。
- SwanLab SDK、CLI 查询、分析与绘图见 [`swanlab`](../swanlab/SKILL.md)。

## 0. Hook 守卫与只读 MCP 服务

插件采用 Governance v2 Tier 1 单份 `hooks.yaml` + 平台共享三端薄 Adapter（`antigravity`、
`claude-code`、`grok`）；唯一策略实现为纯标准库 `lib/exp_contract/hook_guard.py`，也可通过
`uv run --project <PLUGIN_ROOT> exp-contract hook-guard --event <Event> --json` 调用。

**作用域边界**：仅在存在 `.exp-contract.yaml`（或既有 `prereg.frozen.json` /
`CANONICAL.json`）的实验工作区，或显式调用 `exp-contract` / `swanlab sync` 时启用路径与契约
保护；普通非实验项目零干扰。

- **`PreToolUse`**：拦截对 `canonical/CANONICAL.json`、`canonical/snapshots/*.json`、
  `canonical/events.jsonl`、`runs/index.jsonl`、`runs/archive/*`、
  `runs/**/RUN.voided-*.json`、`runs/**/run_record.json`、`runs/**/gate_results.json`、
  `prereg.frozen.json`、同目录已冻结的 `prereg*.json`、`sync/receipts.jsonl`、
  `sync/sync_receipts.jsonl`、`guards/guard_pins.jsonl` 与已 `finalized=true` 的
  `outputs/**/manifest.json`（及其封存产物）的直接写；并阻断裸 `swanlab sync` 与裸
  `swanlab api --save`。
- **`Stop`**：合并读取 `runs/archive/` 与 `runs/index.jsonl`，检查未终态运行、已成功但未验证/
   未封存 manifest 的运行及冻结预注册哈希漂移，提醒完成后再停止。

只读 MCP 服务 `exp-contract-ledger` 提供 7 个零写盘工具（`ledger_list_runs`、
  `ledger_get_run`、`ledger_get_canonical`、`ledger_get_sync_status`、`ledger_diff_canonical`、
`ledger_get_env_profile`、`ledger_verify_report`），适合在对话中只读查询台账、快照与校验结果：

```powershell
uv run --project <PLUGIN_ROOT> python -m exp_contract mcp self-check
```

`EXP_CONTRACT_ROOT` 未设置或为未展开占位符时自动从当前目录向上查找 `.exp-contract.yaml`。
MCP 工具只读不写盘，状态变更仍必须走 CLI 受控命令。

## 1. 退出码与安全边界

| 退出码 | 含义 |
|---|---|
| `0` | 操作成功 |
| `1` | 内容校验失败：`prereg validate`、`precheck`、`verify`、`eval --replay`、门禁失败、数字包不一致或网络同步失败 |
| `2` | 前置条件/策略/用法失败：`run`/`freeze`/`promote` 拒绝启动、哈希不符、签名缺失或无效、参数覆盖冻结字段、明文秘密命中、锁超时、`run_id` 重试耗尽 |

`exp-contract exec` 将子进程原始返回码作为自身退出码；`--finish-on-exit` 时返回码 0 记运行成功，
非 0 记运行失败。契约前置条件失败仍按上表返回 2，同步失败按结果记 `failed_network`/`failed_policy`。

强制约束：

1. 密钥（API Key、Token、私钥、口令）禁止写入实验仓库、台账、环境画像、`CANONICAL`、日志
   或对话输出；只按需由密钥提供者注入子进程环境。
2. 受保护文件（`prereg.frozen.json`、已冻结版本内的 `prereg.json`、`canonical/` 指针与
   快照、`runs/index.jsonl`、`runs/archive/`、已最终化产物）只能由受控 CLI 写入；Agent
   不直接编辑，也不调用裸 `swanlab sync`。
3. 正式实验（`--kind official`）要求签名 Tag 锚点、通过预检且冻结哈希一致，并要求干净代码
   树：已跟踪文件无未提交修改（`git_dirty=false`）且无未知业务/数据未跟踪文件
   （`git_untracked_count=0`）；`runs/`、`outputs/`、`env/profiles/`、`sync/`、`guards/` 与
   `admission_report.json` 等受控运行侧车产物单独计入 `sidecar_untracked_count`，允许在同一
   干净代码提交下连续启动多组 `official` 运行。`smoke`/`quick` 运行永不进入 `CANONICAL`，
   但默认允许 SwanLab 自动门禁同步；`voided` 与秘密命中默认阻止。
4. 不改写历史：快照、冻结记录、检查点、作废标记与守卫钉写入后视为不可变；修订必须使用
   新版本目录或新运行。
5. 不建立常驻服务与中心数据库；跨机协作通过轻量台账、`env/profiles/` 与 `runs/inbox/`
   合并完成。分支并行任务交给外部编排技能，本技能不定义自定义子代理。

## 2. 启动预检与只读查询

开始实验任务前先确认实验根与既有状态：

```powershell
uv run --project <PLUGIN_ROOT> exp-contract --exp-root <exp_root> ledger list --limit 20
uv run --project <PLUGIN_ROOT> exp-contract --exp-root <exp_root> canonical show --short
uv run --project <PLUGIN_ROOT> exp-contract --exp-root <exp_root> sync status
```

- 台账查询只读投影 `runs/index.jsonl` 与归档，不读取 `outputs/` 重产物。
- 环境画像查询：`env show --node-id <node_id>`（只返回公开字段、哈希前缀与 `secret_presence`）。
- 需要完整风险体检时执行 `ledger verify-index` 与 `canonical verify`。
- 根目录缺少 `.exp-contract.yaml` 时提示用户创建标记或在命令中显式传 `--exp-root`。

## 3. 预注册、预检与冻结

### 3.1 编写与校验

1. 在 `<exp_root>/prereg/<exp_slug>/v1/prereg.json` 编写预注册清单，字段参考
   [canonical-schema.md](./references/canonical-schema.md)。
2. 校验结构：

```powershell
uv run --project <PLUGIN_ROOT> exp-contract prereg validate --path prereg/<exp_slug>/v1/prereg.json
```

### 3.2 预检准入

```powershell
uv run --project <PLUGIN_ROOT> exp-contract precheck --prereg prereg/<exp_slug>/v1/prereg.json
```

`precheck` 执行：schema 与必填字段、可比性矩阵与功效（`sesoi`/`alpha`/`power`/`n_min`）、
原始数据 MD5/SHA-256、切分无泄漏与双向查重、参数 SSOT、与同目录冻结文件的哈希一致性，并写入
`admission_report.json`（记录 `precheck_input_sha256`）。任一不通过退出 1，拒绝后续冻结与正式运行。
预检不通过时先修复数据或清单，不得口头豁免。

### 3.3 提交、签名 Tag 与冻结

固定时序：

1. 提交 `prereg.json`，确保工作树干净（`git_dirty=false` 且 `git_untracked_count=0`）。
2. `official` 级别由用户使用自己的签名密钥创建 annotated/signed Tag `prereg/<exp_slug>/v<N>`；
   `smoke`/`quick` 可省略 Tag，但冻结记录 `tag_signature_verified=false`。
3. 冻结并提交冻结记录：

```powershell
uv run --project <PLUGIN_ROOT> exp-contract prereg freeze --prereg prereg/<exp_slug>/v1/prereg.json --level official --frozen-by <alias>
```

`freeze` 重算当前 `prereg.json` 规范化哈希并与 `precheck_input_sha256` 比对；不一致、工作树
不干净、未提交或 Tag 签名/指向提交不符时退出 2。冻结后修改预注册必须创建新版本：

```powershell
uv run --project <PLUGIN_ROOT> exp-contract prereg upgrade --prereg prereg/<exp_slug>/v1/prereg.json --to v2
```

## 4. 运行、续跑、门禁与作废

### 4.1 创建运行

```powershell
uv run --project <PLUGIN_ROOT> exp-contract run --prereg prereg/<exp_slug>/v1/prereg.frozen.json --kind official --node-id <node_id> --tag baseline --seed 42
```

`run` 会复核冻结哈希、准入结果、预检报告、原始数据校验和干净树/签名门槛，生成不可变
`run_id` 并排他创建 `runs/<run_kind>/<run_id>/` 与 `outputs/<run_kind>/<run_id>/`，采集
   环境画像写入 `env/profiles/<node_id>/`，创建 `swanlab/` 日志目录，并在
`runs/index.lock` 下追加 `run_created`/`run_started`。命令行参数不得覆盖 `params` 中冻结字段。

`run_id` 格式：`{UTC}-{node_id}-{exp_slug}-{32hex}`，创建后不可改名或复用，详见
[run-id-format.md](./references/run-id-format.md)。

### 4.2 逐行落盘与续跑

- 数据行写入 `outputs/<run_kind>/<run_id>/resume.rows.jsonl`（或声明的产物文件），每行以换行
  结束；批次完成后记录检查点：

```powershell
uv run --project <PLUGIN_ROOT> exp-contract checkpoint --run-id <run_id> --stage train --segment-key shard-000:0-4999 --rows-file outputs/<run_kind>/<run_id>/resume.rows.jsonl --identity-column <identity_column>
```

- 异常中断后校验复合键 `(run_id, stage, segment_key, spec_sha256)`、预注册哈希、环境画像哈希、
  代码提交与输出前缀：

```powershell
uv run --project <PLUGIN_ROOT> exp-contract resume --run-id <run_id> --stage train --segment-key shard-000:0-4999
```

正常模式发现超出检查点的数据或半行时退出 2；显式恢复使用 `resume --recover`，仅允许截断到
最后一个已确认检查点偏移并记录恢复事件。

### 4.3 门禁与止损

```powershell
uv run --project <PLUGIN_ROOT> exp-contract gate --run-id <run_id> --stage train --metrics '{"val_loss":1.12}'
```

门禁表达式为受限 DSL（`all`/`any`、比较运算、指标/守卫引用），不执行任意代码。门禁失败按
`on_fail` 执行 `stop` 或 `void`，并检查 `stop_loss`（时间、尝试次数、失败门禁数）上限；触发后
写入 `gate_results.json`、`gate_evaluated` 与对应 `run_stopped`/`run_voided` 事件，退出 1。

- 指标名原生支持 `@k` 与下标路径：`metrics.hit@5 >= 0.65`、
  `metrics["real_412_hit@5"] >= 0.65`、`params["batch-size"] >= 8`；精确键优先，缺少精确键时
  支持唯一 `@` ↔ `_at_` 别名，歧义或未知引用拒绝。JSON 结构条件同样适用。
- `prereg validate/precheck/freeze/upgrade` 完整检查表达式语法，以及 `metrics.*`/`params.*`
  是否在预注册中声明；`guards.*`、`gate_results.*`、`run_id` 仅做语法检查。
- `gate` 自动读取 `evaluation.json` 的 `metrics`，显式 `--metrics` 补充或覆盖；历史失败累计保留，
  后续重跑通过不能洗白。`gate_results.json` 是受保护文件，只能通过受控 CLI 写入。

显式作废（不可逆）：

```powershell
uv run --project <PLUGIN_ROOT> exp-contract void --run-id <run_id> --reason "数据泄漏或结果失效" --actor <alias>
```

作废写入 `RUN.voided-<UTC>.json` 与 `run_voided` 事件，该运行默认排除出 `CANONICAL` 晋升与
SwanLab 自动同步。

## 5. 对账、评测与复算

产物完成后按推荐顺序完成评测、封存、校验与复算：

```powershell
uv run --project <PLUGIN_ROOT> exp-contract eval --run-id <run_id>
uv run --project <PLUGIN_ROOT> exp-contract manifest finalize --run-id <run_id>
uv run --project <PLUGIN_ROOT> exp-contract verify --run-id <run_id>
uv run --project <PLUGIN_ROOT> exp-contract eval --replay <run_id> --atomic
```

- 推荐对账评测顺序为 `eval` → `manifest finalize` → `verify` → `eval --replay --atomic`；
  同时兼容先 `manifest finalize` 后 `eval` 的历史顺序（此时已封存的 `manifest.json` 保持字节不变，
  由 `verify` 对照台账投影复核 `evaluation_sha256`）。
- `manifest finalize` 将预期产物写入 `outputs/<run_kind>/<run_id>/manifest.json` 并标记
  `finalized=true`，记录 SHA-256、字节数与行数。`finalized=true` 后 manifest 即字节级封存
  不可变（重复调用仅在内容与产物完全一致时幂等返回，否则以 `MANIFEST_IMMUTABLE` 拒绝）；后续 `eval`
  不会原地改写已封存的 `manifest.json`。
- `verify` 校验冻结哈希、manifest 禁追加、预期产物存在/哈希/行数对账、行级 `run_id` 与
  `source_run_id` 身份列、守卫钉哈希链、锚点复现、切分查重与评测一致性；`stopped`/`failed`
  运行及阻断门禁历史失败一律不通过。official/submission 缺少阻断门禁求值记为
  `GATE_NOT_EVALUATED`；smoke/quick 非 submission 缺少求值仅告警，已失败仍阻断。
- `finish --status succeeded` 拒绝作废、已止损或存在失败阻断门禁的运行；`failed`/`stopped`
  终态仍可正常登记。
- `eval` 按预注册 `metrics` 定义计算主指标并原子写入 `evaluation.json`；`eval --replay` 从
  落盘产物离线复算并原子写入 `replay_result.json`，与记录哈希不一致时退出 1。
- 非复算且未作废时，`eval` 写完评测与 `run_checkpoint` 后自动求值无 `stage` 或 `stage="eval"`
  的门禁，返回 `gate_evaluation` 摘要并按 `on_fail` 止损/作废；不会因门禁失败删除已生成的
  `evaluation.json`。Python API 可用 `evaluate_gates=False` 显式关闭。
- 判定书数字包回查：

```powershell
uv run --project <PLUGIN_ROOT> exp-contract verify --decision-pack canonical/decision_pack.json
```

任一数值、样本量、绑定或快照条目不一致（含引用已 `retracted` 运行）退出 1 并列出差异项。

## 6. 权威索引与守卫钉

```powershell
uv run --project <PLUGIN_ROOT> exp-contract guard check --run-id <run_id>
uv run --project <PLUGIN_ROOT> exp-contract guard pin --run-id <run_id> --artifact predictions.jsonl --metric accuracy --expected 0.912 --tolerance '{"mode":"abs_rel","abs_tol":0.0,"rel_tol":0.001}'
uv run --project <PLUGIN_ROOT> exp-contract canonical promote --stage submission --bindings bindings/v1.json --actor-alias <alias>
uv run --project <PLUGIN_ROOT> exp-contract canonical retract --run-id <run_id> --reason "复核失败" --stage revision
uv run --project <PLUGIN_ROOT> exp-contract canonical show --version v1-submission
uv run --project <PLUGIN_ROOT> exp-contract canonical diff --from v1-submission --to v2-revision
```

- `guard pin` 在 `guards/.pins.lock` 保护下向 `guards/guard_pins.jsonl` 追加哈希链钉；修改或
  删除旧行会被 `verify` 与 `guard check` 检测。
- 跨运行锚点复现：`prereg.guards.anchors[]` 在新运行中对照历史基准 `anchor_run_id`（可选限定
  `exp_slug`、`artifact_path`）复核指标容差/位级相等；未显式写 `expected` 时自动读取本地
  基准运行的 `evaluation.json`。`verify` 与 `guard check` 同时复核匹配的守卫钉。
- `canonical promote` 在 `canonical/.lock` 下校验待纳入运行（严格 `official`、干净树、签名 Tag、
  门禁合规、验证通过、已评测且与同步解耦），写入不可变快照 `canonical/snapshots/vN-<stage>.json`，CAS 推进
  `CANONICAL.json` 指针并追加事件链；并发冲突退出 2 并提示基于新事件序号重新生成。
- `promote` 默认拒绝未求值/失败阻断门禁和 `stopped`/`failed` 运行。仅对已求值失败的
  `on_fail="stop"` 门禁，可在 bindings JSON 的 `gate_waivers` 中提供完整审计对象
  `{run_id, gate_id, reason, approved_by, approved_at_utc}` 申请豁免；完全由该已豁免门禁导致的
  `stopped` 可随之放行。不得豁免作废、`void` 门禁、未求值门禁或非门禁的 `failed`。豁免完整写入
  快照 `entries[].gate_waivers` 与 `promote` 事件，其余产物、哈希、评测和签名检查仍严格通过。
- `canonical retract` 在新快照中将条目标记为 `retracted` 并保留撤回原因，旧快照不变；下游统计
  与数字包回查排除撤回条目。
- 快照与事件流不写任何 SwanLab 同步状态，二者完全解耦。

## 7. 环境画像与密钥

```powershell
uv run --project <PLUGIN_ROOT> exp-contract env capture --node-id <node_id>
uv run --project <PLUGIN_ROOT> exp-contract env show --node-id <node_id>
uv run --project <PLUGIN_ROOT> exp-contract env nodes
uv run --project <PLUGIN_ROOT> exp-contract env diff --node-a <node_id_a> --node-b <node_id_b>
```

- `env nodes` 列出已采集画像的节点；结合可选 `env/nodes.yaml` 登记清单检测未登记节点，或
  同一 `node_id` 被多机复用导致的画像漂移冲突。
- `env diff --node-a <id> [--node-b <id>] [--sha-a <hash> --sha-b <hash>]` 对比两份脱敏画像的
  公开变量、指纹与硬件/依赖差异；只给 `--node-a` 时与最新画像自我比对历史版本。
- `public`：仅白名单变量；变量名敏感或值命中秘密模式即降级为 `secret` 并剔除值；主目录/工作区
  替换为 `<HOME>`/`<WORKSPACE>`，其余盘符路径替换为 `<PATH>`。
- `fingerprint`：仅保存哈希前缀（默认 `sha256_hex[:8]`），不保存主机名或用户名原值。
- `secret`：仅记录 `secret_presence` 布尔值，永不落盘密钥值。
- 密钥提供者优先级：OS Keychain > 本机独立 secrets 文件（`EXP_CONTRACT_SECRETS_FILE` 指定，
  默认用户配置目录下 `exp-contract/secrets.env`）> `SWANLAB_API_KEY` 环境变量 > 官方
  `swanlab login` 的 `.netrc` / `.swanlab` 登录态。无可用凭据时 `online` 默认回退 `offline`；
  严格 online 或实际上传失败关闭（退出 2），不伪造成功。
- 运行级 `env_profile_sha256` 写入 `run_record.json` 与台账；跨机归因按 `node_id` 与画像哈希比对。

## 8. SwanLab 在线流与自动同步

默认模式为 `online`：本地 protobuf 写入 `outputs/<kind>/<run_id>/swanlab/` 并实时上传；未认证时
自动平滑回退 `offline`，不阻塞训练。`offline` 同样保存 protobuf，稍后单步上传；`local` 不上传，
`disabled` 不记录。

```powershell
uv run --project <PLUGIN_ROOT> exp-contract exec --run-id <run_id> -- python train.py
uv run --project <PLUGIN_ROOT> exp-contract swanlab-env --run-id <run_id> --format json
uv run --project <PLUGIN_ROOT> exp-contract sync doctor --online
uv run --project <PLUGIN_ROOT> exp-contract sync push --dry-run
uv run --project <PLUGIN_ROOT> exp-contract sync push --run-id <run_id>
```

`exec` 零侵入注入模式、日志目录、项目/工作区、实验名/组/job type/标签与
`EXP_CONTRACT_SWANLAB_CONFIG`；续跑时自动注入 `SWANLAB_RUN_ID` 与 `SWANLAB_RUN_RESUME=must`。
`sync push` 一次完成秘密扫描、资格判定、上传、回执与台账更新，无人工审批步骤。默认允许
`official`/`quick`/`smoke` 及脏树探索运行，标签含 `kind:*`，`job_type` 为运行类型；阻止
`voided` 与秘密命中。回执只追加到 `sync/receipts.jsonl` 及镜像，和 `CANONICAL` 完全解耦。

在契约工作区内禁止裸 `swanlab sync`；`swanlab api --save` 必须显式写到 `outputs/` 或
`skills-output/`，避免污染正式运行干净树。详见 [swanlab-gate.md](./references/swanlab-gate.md) 与
技能 [`swanlab`](../swanlab/SKILL.md)。

## 9. 单仓多机派发前置校验与回流合并

```powershell
# 各参与节点采集无密钥 Git + 环境画像状态快照（不污染干净工作树）
uv run --project <PLUGIN_ROOT> exp-contract dispatch probe --node-id <node_id>
# 校验多机代码提交、干净树、冻结预注册与软件依赖一致（硬件差异默认告警，--strict-hardware 阻断）
uv run --project <PLUGIN_ROOT> exp-contract dispatch check --prereg prereg/<exp_slug>/v1/prereg.frozen.json --node gpu01 --node gpu02
# 校验通过后生成确定性分片计划（不自动拉起进程，由用户或 Agent 自行在各节点执行）
uv run --project <PLUGIN_ROOT> exp-contract dispatch plan --prereg prereg/<exp_slug>/v1/prereg.frozen.json --node gpu01 --node gpu02 --shards 4
# 节点运行后导出轻量台账，主控端锁内幂等合并
uv run --project <PLUGIN_ROOT> exp-contract ledger export-inbox --node-id <node_id>
uv run --project <PLUGIN_ROOT> exp-contract merge --inbox runs/inbox/<node_id>.jsonl --fail-on-conflict
```

`merge` 在 `runs/index.lock` 内按 `event_id` 去重、按 `(ts_utc, event_id)` 顺序追加；重复事件
幂等跳过，内容冲突不覆盖已有事件并写入合并报告 `runs/inbox/merge-<UTC>.json`（附时钟偏移估计）。
重产物不通过 Git 回流，保留在节点 `outputs/` 或外部归档。详见
[run-id-format.md](./references/run-id-format.md)。

## 10. CLI 子命令速查

| 领域 | 子命令 |
|---|---|
| 预注册 | `prereg validate`、`prereg precheck`、`precheck`、`prereg freeze`、`prereg upgrade` |
| 运行 | `run`、`resume`、`checkpoint`、`gate`、`finish`、`manifest finalize`、`void` |
| 校验评测 | `verify --run-id`、`verify --decision-pack`、`verify --index`、`eval`、`eval --replay` |
| 权威索引 | `canonical promote`、`canonical retract`、`canonical show`、`canonical diff`、`canonical verify` |
| 守卫 | `guard check`、`guard pin`、`guard pins` |
| 环境 | `env capture`、`env show`、`env diff`、`env nodes` |
| SwanLab | `exec`、`swanlab-env`、`sync push`、`sync status`、`sync doctor` |
| 台账/多机 | `ledger list`、`ledger show`、`ledger verify-index`、`ledger export-inbox`、`merge`、`dispatch probe/check/plan` |
| 服务与守卫 | `hook-guard --event <Event> --json`、`mcp self-check`、`mcp serve` |

## 11. 常见失败处置

| 现象 | 处置 |
|---|---|
| 退出码 2 且 `PRECHECK_HASH_MISMATCH` | `prereg.json` 在预检后被修改；重新执行 `precheck` 后再 `freeze` |
| 退出码 2 且 `GIT_TREE_DIRTY` / `PREREG_NOT_COMMITTED` | 提交或清理工作树后重试；正式运行必须干净树 |
| 退出码 2 且 `TAG_MISSING` / `TAG_SIGNATURE_INVALID` / `TAG_COMMIT_MISMATCH` | 由用户使用自身签名密钥创建或修正 `prereg/<exp_slug>/v<N>` Tag，再冻结或运行 |
| 退出码 2 且 `FROZEN_IMMUTABLE` | 不得修改旧版本；执行 `prereg upgrade` 创建新版本并重新冻结、提交与签名 |
| 退出码 1 且产物/行数/禁追加/身份列报错 | 保留现场并诊断原因；必要时作废并新建运行，不伪造通过 |
| 退出码 2 且 `RESUME_STATE_MISMATCH` | 预注册、spec、环境或代码提交已变化；新建运行，不复用旧 `run_id` |
| 退出码 2 且 `CANONICAL_CAS_CONFLICT` | 重新读取当前版本与事件序号，基于最新快照重新生成晋升 |
| 退出码 2 且 `SECRET_UNAVAILABLE` | 配置 Keychain、secrets 文件、环境变量或官方登录态；严格 online/上传失败关闭 |
| `sync push` 退出 1 且回执 `failed_network` | 检查网络与 host；本地日志完整，修复后重试同一条目 |
| `sync push` 退出 1 且回执 `failed_policy` | 检查 `voided`、秘密命中、远端权限与资格原因；不得绕过秘密扫描 |
| `SWANLAB_SAVE_UNTRACKED_GUARD` / `USE_CONTRACT_SYNC` | 显式保存到 `outputs/` 或 `skills-output/`；用 `exp-contract sync push` 替代裸同步 |
