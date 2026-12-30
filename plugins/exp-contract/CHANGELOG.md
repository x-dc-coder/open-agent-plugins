# Changelog

本文件记录 `exp-contract` 插件的能力演进与治理对齐要点。版本号与插件清单
（`plugin.json`、`.claude-plugin/plugin.json`、`manifest.json`）及各 `SKILL.md`
的 `metadata.version` 保持逐字一致。

## [0.2.0] - 2026-12-23

### SwanLab 实时跟踪与自动同步

- **默认在线实时流**：`online` 同时写本地 protobuf 与实时云上传；未认证时自动回退
  `offline`，不阻塞训练。支持 `offline`、`local`、`disabled`。
- **零侵入运行环境**：新增 `exp-contract exec` 与 `swanlab-env`，注入模式、日志目录、项目、
  工作区、实验/组/job type/标签及配置路径；续跑自动设置 `SWANLAB_RUN_ID` 与
  `SWANLAB_RUN_RESUME=must`。
- **单步自动门禁同步**：以 `sync push` 取代 prepare/approve/execute 人工审批链路，一次完成
  秘密扫描、资格判定、上传、不可变回执与台账更新。默认允许 `official`/`quick`/`smoke` 与
  脏树探索运行，阻止 `voided` 与秘密命中；和 `CANONICAL` 完全解耦。
- **四层凭据与诊断**：支持 OS Keychain、独立 `secrets.env`、`SWANLAB_API_KEY` 与官方
  `swanlab login` 登录态；新增 `sync doctor --online`。
- **技能替换**：删除 `swanlab-sync`，新增对齐官方 SwanHubX/SwanLab-Skill v0.3.2 的 `swanlab`
  技能，包含 SDK、CLI、概念、分析四份参考与两个增强绘图脚本。
- **干净树与脚本增强**：Hook 拦截裸 `swanlab sync` 与裸 `--save`；绘图脚本支持三种响应格式、
  延迟可选依赖、纯 Python 统计、默认时间戳输出目录与 `--json` envelope。
- **只读 MCP**：`ledger_list_sync_pending` 更新为 `ledger_get_sync_status`，汇总默认模式、
  同步状态、匹配运行与最近脱敏回执。
- **文档与许可**：全面更新主技能、环境/同步参考、README、设计文档与目录事实源；新增
  `THIRD_PARTY_NOTICES.md`。

## 0.1.0（2026-12-21）

初始发布：科研实验契约与跨机治理工作流的完整基线能力，并按 Governance v2 Tier 1
完成治理对齐重构。

### 核心能力

- **预注册与冻结**：`prereg validate`、`precheck`（可比性矩阵、功效、原始数据哈希、切分无泄漏
  与双向查重、参数 SSOT，产出 `admission_report.json`）、`prereg freeze`（规范化哈希与
  `precheck_input_sha256` 比对、干净树与签名 Tag 锚定）、`prereg upgrade`（新版本目录修订，
  旧版本不可变）。
- **运行与续跑**：不可变 `run_id`（`{UTC}-{node_id}-{exp_slug}-{32hex}`）与排他目录创建、
  环境画像自动采集、`runs/index.lock` 下的台账事件追加与轮转、复合键检查点续跑、
  门禁 DSL 与止损（`stop_loss`）、显式作废标记。
- **对账、评测与复算**：`manifest finalize`（`finalized=true` 字节级封存）→ `verify`
  （禁追加、哈希/行数/行级身份列、守卫钉哈希链、锚点复现、切分查重）→ `eval` 与
  `eval --replay --atomic` 离线复算；`verify --decision-pack` 判定书数字包回查。
- **权威索引 `CANONICAL`**：`canonical/.lock` 下的 CAS 晋升、不可变快照、事件哈希链、
  条目撤回（`retracted` 语义保留原因）、快照差分与完整性校验；与 SwanLab 同步状态完全解耦。
- **守卫钉与跨运行锚点**：`guards/guard_pins.jsonl` 只追加哈希链（写入受 `guards/.pins.lock`
  保护）；`prereg.guards.anchors[]` 支持对照历史基准 `anchor_run_id`（可选限定 `exp_slug`、
  `artifact_path`）复核指标容差或位级相等，未显式写 `expected` 时自动读取本地基准运行
  `evaluation.json`。
- **环境画像**：三级分级（`public`/`fingerprint`/`secret`）与路径脱敏（`<HOME>`/`<WORKSPACE>`/
  `<PATH>`）、秘密模式扫描只记录类别计数、OS Keychain > 本机独立 secrets 文件的密钥提供者
  优先级；`env capture`、`env show`、`env diff --node-a <id> [--node-b <id>]` 与
  `env nodes`（结合可选 `env/nodes.yaml` 检测未登记节点与同 `node_id` 跨机画像漂移）。
- **SwanLab 受控同步**：默认离线记录；`sync prepare`（Agent 可用，无网络不读密钥）→
  用户本机手工 `sync approve`（`plan_sha256` 防篡改、过期与重复审批校验）→
  `sync execute`（审批后 Agent 执行，按需注入 `SWANLAB_API_KEY`，独立回执流）。同步状态
  只写台账投影与 `sync/` 回执，不触碰 `CANONICAL`。
- **多机回流合并**：`runs/inbox/` 按 `event_id` 幂等去重合并，冲突不覆盖并输出合并报告
  与时钟偏移估计；重产物不走 Git 回流。

### Governance v2 Tier 1 治理对齐重构

- **单一规则源 Hook 守卫**：采用 Tier 1 单份 `hooks.yaml` + 平台共享三端薄 Adapter
  （`antigravity`、`claude-code`、`grok`），唯一策略实现收敛为纯标准库
  `lib/exp_contract/hook_guard.py`（亦可通过 `exp-contract hook-guard --event <Event> --json`
  调用），三端不再各自维护规则副本。宿主外层 `timeout` 至少比内层多留 3s 且不低于 5s。
- **作用域边界收紧**：仅在存在 `.exp-contract.yaml`（或既有 `prereg.frozen.json` /
  `CANONICAL.json`）的实验工作区，或显式调用 `exp-contract` / `swanlab sync` 时启用路径与
  契约保护，普通非实验项目零干扰。
- **`PreToolUse` 受保护文件全清单扩展**：覆盖 `canonical/`、`runs/` 台账与归档、作废标记、
  `run_record.json`、冻结预注册、已冻结同目录 `prereg*.json`、`sync/approvals/*.json`
  （严禁 Agent 写文件伪造人工审批）、`sync/plans/`、`sync/sync_plan.json`、
  `sync/receipts.jsonl`、`sync/sync_receipts.jsonl`、`guards/guard_pins.jsonl`，以及已
  `finalized=true` 的 `outputs/**/manifest.json` 及其封存产物；同时阻断裸 `swanlab sync`
  与 Agent 调用 `exp-contract sync approve`。
- **`Stop` 终态检查增强**：合并读取 `runs/archive/` 与 `runs/index.jsonl`，报告未终态运行、
  待人工审批同步计划、已成功但未验证/未封存 manifest 的运行及冻结预注册哈希漂移。
- **只读 MCP 服务 `exp-contract-ledger` 扩至 7 个只读工具**：`ledger_list_runs`、
  `ledger_get_run`、`ledger_get_canonical`、`ledger_list_sync_pending`、
  `ledger_diff_canonical`、`ledger_get_env_profile`、`ledger_verify_report`；新增
  `mcp self-check` 自检入口；`EXP_CONTRACT_ROOT` 未设置或为未展开占位符时自动向上查找
  `.exp-contract.yaml`。全部工具零写盘、输出脱敏、错误不回显秘密值。
- **对账评测顺序契约明确**：推荐 `eval` → `manifest finalize` → `verify` →
  `eval --replay --atomic`；已封存 `manifest.json` 不被后续 `eval` 原地改写，同时兼容
  先 `manifest finalize` 后 `eval` 的历史顺序。
- **`official` 干净树与受控运行侧车**：正式实验要求 `git_dirty=false` 且
  `git_untracked_count=0`（无未知业务/数据未跟踪文件）；`runs/`、`outputs/`、
  `env/profiles/`、`sync/`、`guards/` 与 `admission_report.json` 等运行侧车产物单独计入
  `sidecar_untracked_count`，允许同一干净代码提交下连续启动多组 `official` 运行。
- **轻量化依赖**：插件自身仅依赖 `PyYAML` 与 `keyring`，不再捆绑 `swanlab` 包；
  `sync prepare` 在 `swanlab_offline/` 仅含侧车配置而无实际 SwanLab 日志文件时产生明确告警。
- **MCP 与 CLI 策略**：插件级只读 MCP 服务登记于受控清单，无 SSE、无自定义包装；
  `doctor` 只读检查，不自动安装或修改全局环境。

### 文档

- 新增插件级 `README.md`、`CHANGELOG.md` 与 MIT `LICENSE`。
- 主技能与同步子技能 `SKILL.md` 及 `references/` 参考文档与上述契约全面同步。
