# run_id、运行目录、台账、锁与续跑格式

## 1. `run_id` 契约

```text
{UTC时间戳}-{node_id}-{exp_slug}-{32位随机hex}
示例：20261215T093012Z-gpu03-sft-lr1e4-9f86d081884c7d659a2feaa0c55ad015
```

| 段 | 正则/规则 | 说明 |
|---|---|---|
| UTC 时间戳 | `^\d{8}T\d{6}Z$` | 紧凑 UTC，避免路径非法字符 `:`；只用于排序展示 |
| `node_id` | `^[a-z0-9][a-z0-9-]{1,23}$` | 2–24 字符；解析顺序 `--node-id` > `EXP_NODE_ID` > `node-<sha256(hostname)[:8]>` |
| `exp_slug` | `^[a-z0-9][a-z0-9-]{0,31}$` | 生成式自动 ASCII 小写化、非字母数字转 `-`、截断 24 字符；空值回落 `exp`；人工指定最长 32 字符 |
| 随机 hex | `^[0-9a-f]{32}$` | `secrets.token_hex(16)`，128 位熵 |
| 完整校验 | `^\d{8}T\d{6}Z-[a-z0-9][a-z0-9-]{1,23}-[a-z0-9][a-z0-9-]{0,31}-[0-9a-f]{32}$` | 总长上限 107 字符（16+1+24+1+32+1+32）；非法在写盘前退出 2 |

创建流程：

1. 生成候选 `run_id` 后对 `runs/<run_kind>/<run_id>/` 执行排他创建
   `Path.mkdir(parents=True, exist_ok=False)`；父目录 `runs/<run_kind>/` 可预创建。
2. 目录已存在或竞争失败时重生成 32 位随机 hex，最多重试 3 次；耗尽退出 2，不覆盖已有目录。
3. 预留成功后写 `run_record.json`，在 `runs/index.lock` 下追加 `run_created` 与 `run_started`；
   追加时再次按 `run_id` 查重，重复登记退出 2（`RUN_ID_DUPLICATE`）。

`run_record.json` 字段：`schema_version`、`run_id`、`parent_run_id`、`created_at_utc`、
`node_id`、`exp_slug`、`project`、`run_kind`、`tags`、`seed`、`prereg_version`、
`prereg_path`、`frozen_path`、`prereg_sha256`、`precheck_input_sha256`、`spec_sha256`、
`git_commit`、`git_dirty`、`git_untracked_count`、`env_profile_sha256`、`env_profile_path`、
`run_dir`、`output_dir`、`status`、`sync_status`、`admission_result`、`param_overrides`、
`effective_params_sha256`、`expected_artifacts`、`row_identity`、`anchor_tag`、
`anchor_commit`、`tag_signature_verified`。

`spec_sha256` 为规范化哈希，覆盖 `prereg_sha256`、`params`、`metrics`、`row_identity`、
`expected_artifacts`、`gates` 与 `stop_loss`；不混入 `run_id`。

`gate_results.json` 与 `run_record.json`、`RUN.voided-*.json` 同级受 PreToolUse 保护，禁止直接
改写。其 `results[]` 累计保存每次求值（`gate_id`、`stage`、`on_fail`、`passed`、求值时间），
`failed_count` 与 `passed` 反映全部历史阻断失败；后续通过记录不得洗白历史失败。

## 2. 实验树布局（输出目录例外）

```text
<exp_root>/
├── .exp-contract.yaml
├── env.schema.yaml
├── prereg/<exp_slug>/v<N>/{prereg.json,prereg.frozen.json,admission_report.json}
├── runs/
│   ├── index.jsonl
│   ├── index.lock
│   ├── archive/index-<YYYYMMDDTHHMMSSZ>-<seq>.jsonl(.sha256)
│   ├── inbox/<node_id>.jsonl 与 merge-<UTC>.json
│   └── <run_kind>/<run_id>/
│       ├── run_record.json
│       ├── events.jsonl
│       ├── gate_results.json
│       ├── verify_report.json
│       ├── checkpoints/<stage>/<safe_segment>-<hash8>.json
│       └── RUN.voided-<YYYYMMDDTHHMMSSZ>.json
├── outputs/<run_kind>/<run_id>/
│   ├── manifest.json（finalized=true 后字节级封存）
│   ├── evaluation.json
│   ├── replay_result.json
│   ├── resume.rows.jsonl
│   └── swanlab/{swanlab_config.json,contract_init_config.json,offline_config.json}
│   └── ...重产物
├── env/{nodes.yaml, profiles/<node_id>/<YYYYMMDDTHHMMSSZ>.json(.sha256)}
├── guards/{.pins.lock, guard_pins.jsonl, reports/<run_id>-guard.json}
├── canonical/{CANONICAL.json,snapshots/vN-<stage>.json,events.jsonl,decision_pack.json}
└── sync/{receipts.jsonl,sync_receipts.jsonl,.receipts.lock}
```

`<exp_root>` 解析顺序：`--exp-root` > `EXP_CONTRACT_ROOT` > 从当前目录向上查找
`.exp-contract.yaml`；三者皆无时退出 2。`.exp-contract.yaml` 支持字段：`schema_version: 1`、
`project`、`ledger.max_bytes`（默认 16 MiB）、`ledger.max_lines`（默认 50,000）、
`swanlab_command`（可选命令前缀），以及 `swanlab` 映射：`mode`（默认 `online`）、
`fallback_to_offline`（默认 `true`）、`project`、`workspace`、`api_host`、`web_host`、
`allow_kinds`、`allow_dirty`、`command`。

`env/nodes.yaml`（可选）为节点登记清单：`env nodes` 用它检测未登记节点；同一 `node_id` 被
多机复用时，`env diff` 依据画像哈希差异暴露跨机漂移冲突。`guards/.pins.lock` 保护
`guard_pins.jsonl` 的追加分片并发。

轻量目录（`prereg/`、`runs/`、`env/`、`canonical/`、`sync/`、`guards/`）可随 Git 追踪；
`outputs/` 建议忽略并通过 manifest 校验和引用。插件目录运行期只读。

## 3. `runs/index.jsonl` 事件字段

事件为单行 JSON 对象，核心字段：

`schema_version`、`event_id`、`event_type`、`ts_utc`、`run_id`、`parent_run_id`、
`node_id`、`exp_slug`、`project`、`run_kind`、`status`、`stage`、`segment_key`、
`resume_key`、`prereg_version`、`prereg_sha256`、`git_commit`、`git_dirty`、
`git_untracked_count`、`env_profile_sha256`、`seed`、`tags`、`metrics_summary`、
`expected_artifacts`、`artifacts`、`row_counts`、`evaluation_sha256`、
`guard_report_sha256`、`sync_status`、`sync_receipt_id`、`void_marker`、
`voided_reason`、`run_dir`、`output_dir`、`error_redacted`。

- `event_id`：`evt-<YYYYMMDDTHHMMSSZ>-<node_id>-<8hex>`，全局去重键。
- `event_type`：`index_header`、`run_created`、`run_started`、`run_checkpoint`、
  `gate_evaluated`、`run_finished`、`run_stopped`、`run_voided`、`run_verified`、
  `sync_streaming`、`sync_completed`、`sync_failed`。
- `status`：`created`、`running`、`succeeded`、`failed`、`stopped`、`voided`。
- `run_kind`：`official`、`smoke`、`quick`、`deprecated`。
- `sync_status`：`online_ready`、`streaming`、`not_synced`、`disabled`、`synced`、
  `failed_network`、`failed_policy`。
- 投影规则：按 `(ts_utc, event_id)` 排序，按 `event_id` 去重，同一 `run_id` 非空字段后写覆盖前写。
- `gate_evaluated.status` 沿用 `stopped`/`failed`/`voided` 终态，仅非终态写 `running`；门禁事件
  与 `gate_results.json` 共同构成历史合规事实源。`verify`/`finish`/`canonical promote` 拒绝
  历史失败、未求值阻断门禁及不允许的停机/失败终态，合法晋升豁免须完整审计。
- 干净树语义（`official`）：`git_dirty=false` 且 `git_untracked_count=0` 针对已跟踪文件与未知
  业务/数据未跟踪文件；`runs/`、`outputs/`、`env/profiles/`、`sync/`、`guards/` 与
  `admission_report.json` 等受控运行侧车产物单独计入 `sidecar_untracked_count`，允许同一
  干净代码提交下连续启动多组 `official` 运行。

## 4. 锁、轮转与恢复

- 锁文件 `runs/index.lock`（与 `canonical/.lock` 共用实现）使用 `O_CREAT|O_EXCL` 排他创建，
  内容为 `{pid, node_id, acquired_at_utc, purpose}`。
- 获取失败每 100ms 重试，默认超时 10 秒；超时退出 2（`LOCK_TIMEOUT`），不写入。
- 陈旧锁：持有超过 5 分钟、节点相同且进程不存在（跨平台检测）时清理并告警；存活进程的锁不删除。
- 追加：在锁内校验 `event_id` 与 `run_created` 的 `run_id` 唯一，单行写入、flush、fsync。
- 轮转阈值：活动索引大小 ≥ `max_bytes` 或行数 ≥ `max_lines` 时在锁内：
  1. `os.replace(runs/index.jsonl, runs/archive/index-<UTC>-<seq>.jsonl)`；
  2. 写 `<archive>.sha256`（文件字节 SHA-256 十六进制 + 换行）；
  3. 创建新 `runs/index.jsonl` 并写入 `index_header`（含 `previous_archive`、`archive_sha256`）；
  4. 再追加新事件。
- 读取：按归档序号（文件名 seq）排序后接活动索引；无法解析的尾部半行被忽略并报告
  `partial_tail`，不修改历史行。
- `ledger verify-index [--repair]`：校验每个归档 `.sha256`；`--repair` 可在活动索引缺失且最后
  归档校验通过时重建带 `index_header` 的活动索引，并截断活动索引尾部半行；归档校验缺失或
  损坏保留现场并报告失败。

## 5. 复合键续跑与 `resume.rows.jsonl`

检查点位于 `checkpoints/<stage>/<safe_segment>-<hash8>.json`（`segment_key` 中 Windows 非法
字符替换为 `_` 并附加 SHA-256 前 8 位避免碰撞），字段：

`schema_version`、`run_id`、`stage`、`segment_key`、`resume_key`、`last_row_identity`、
`line_count`、`byte_offset`、`rows_file`、`identity_column`、`prereg_sha256`、
`spec_sha256`、`env_profile_sha256`、`git_commit`、`updated_at_utc`。

- `resume_key = canonical_sha256({run_id, stage, segment_key, spec_sha256})`。
- 数据行逐行写入（默认 `outputs/<run_kind>/<run_id>/resume.rows.jsonl`），每行 JSON + 换行并
  flush；批次结束 `checkpoint` 扫描完整换行行，记录 `line_count`、`byte_offset`、
  `last_row_identity`，并追加 `run_checkpoint` 事件。
- `resume` 校验：
  1. 冻结预注册哈希、环境画像文件及其 `env_profile_sha256`、当前 Git 提交与运行记录一致；
  2. 检查点四项复合键（`prereg_sha256`、`spec_sha256`、`env_profile_sha256`、`git_commit`）
     与 `resume_key` 一致；
  3. 数据文件前 `byte_offset` 字节行数等于 `line_count`、完整行可解析、身份列无空值/重复、
     最后一行身份等于 `last_row_identity`；
  4. 若数据文件超过 `byte_offset`（多余完整行或尾部半行）：正常模式退出 2；`--recover` 截断
     到 `byte_offset` 并追加带 `recovered: true` 的 `run_checkpoint` 事件。
- 任一不一致拒绝续跑并要求新建运行，不复用旧 `run_id`。

## 6. 单仓多机派发前置校验、导出与 inbox 合并

### 6.1 派发前置校验与分片计划（不自动拉起）

1. **节点状态探针**：各节点执行 `dispatch probe --node-id <node_id>`，采集无密钥的
   `git_commit`、`git_dirty`、`git_untracked_count` 与 `env_profile_sha256` 写入
   `env/probes/<node_id>.json`（受控运行侧车，不计入业务未跟踪文件）。
2. **多机一致性校验**：`dispatch check --prereg <frozen> --node <a...> --node <b...>`
   - **强制一致（不通过退出 1）**：冻结预注册哈希（`prereg_sha256`）、`official` 合法冻结
     `git_commit` 与签名 Tag、各节点 `git_commit` 一致且与冻结提交一致、工作树干净
     （`git_dirty=false` 且 `git_untracked_count` 为非布尔整数 `0`）、节点登记与指纹无冲突、
     环境画像内部 `node_id` 匹配、关键软件依赖（`uv_lock_sha256`、`python_version`、
     `packages_summary`）均存在非空且一致，以及非节点专属公开变量一致（允许 `EXP_NODE_ID`
     与 `CUDA_VISIBLE_DEVICES` 因机而异）。
   - **硬件差异策略**：GPU 型号/卡数、驱动/CUDA、CPU、内存与 OS 差异默认记为 `warnings`
     不阻断；传入 `--strict-hardware` 时升级为 `errors` 阻断。
3. **分片计划生成**：`dispatch plan [--shell pwsh|sh]` 在 `dispatch check` 通过后按确定性
   轮询生成各节点 `segment_key`、结构化 `run_argv` / `resume_argv` 与对应目标 shell 转义后的
   `run` / `exec` / `resume` / `export-inbox` / `merge` 命令清单；输出与落盘前强制执行秘密扫描，
   命中即拒绝（退出码 2），不自动远程拉起进程。

### 6.2 节点导出与 inbox 合并

- 工作节点执行 `ledger export-inbox --node-id <node_id>`，从本节点台账（含可选归档）过滤
  本节点事件并按 `(ts_utc, event_id)` 排序去重，原子写入 `runs/inbox/<node_id>.jsonl`。
- 主控端执行 `merge --inbox <path> [--fail-on-conflict]`：

1. 在 `runs/index.lock` 内读取现有事件与 `event_id` 映射；
2. 相同 `event_id` 且规范化内容一致：幂等跳过计数；内容不同：冲突记录，不覆盖；
3. `run_created` 的 `run_id` 已存在：冲突记录；
4. 其余新事件按 `(ts_utc, event_id)` 排序后追加；
5. 写合并报告 `runs/inbox/merge-<UTC>.json`：`incoming_count`、`merged_count`、
   `duplicate_count`、`conflict_count`、`invalid_lines`、`conflicts`、
   `clock_offset_estimate_seconds`。传入 `--fail-on-conflict` 时存在冲突或非法行返回退出码 1。

重产物不通过 Git 回流，保留在节点 `outputs/` 或外部归档，台账记录校验和与路径。
