# 结构化交接契约（Phase 1）

四类交接产物均写入 `<timestamp>/.work/`，由 Core CLI 唯一校验与原子落盘。JSON 使用 UTF-8、`schema_version: 1`，文件不得超过 1 MiB；未知字段、原始长日志与无结构猜测链字段会被拒绝。

```powershell
uv run --project "<PLUGIN_ROOT>" python -m lib.cli validate-handoff `
  --kind review_findings --file "<source.json>" --write-atomic "<timestamp>/.work/review.json"
```

源文件可以先在工作区草拟；最终受控产物必须通过 `--write-atomic` 写入 `.work/`。CLI 先完成 Schema 校验，在同目录写临时文件并 `fsync`，再次校验后用 `os.replace` 原子替换；失败保留上一份完整目标。

## 1. `review_findings` 审查发现清单

| 字段 | 类型 | 约束 |
|---|---|---|
| `schema_version` | integer | 固定 `1` |
| `kind` | string | 固定 `review_findings` |
| `task_id` | string | 必填、非空 |
| `created_at` | string | 必填，建议 ISO 8601 UTC |
| `summary` | string | 可选，有界摘要 |
| `findings` | array | 必填，可为空数组 |
| `findings[].id` | string | 必填、非空 |
| `findings[].severity` | string | `critical` / `high` / `medium` / `low` / `info` |
| `findings[].description` | string | 必填、非空 |
| `findings[].evidence` | string[] | 非空；每项含 `file:line`、`#Lline` 或明确文本锚点 |
| `findings[].recommendation` | string | 可选、非空 |

```json
{
  "schema_version": 1,
  "kind": "review_findings",
  "task_id": "review-42",
  "created_at": "2026-12-19T08:00:00Z",
  "findings": [
    {
      "id": "F1",
      "severity": "high",
      "description": "失败路径会覆盖上一份完整回执。",
      "evidence": ["plugins/example/lib/cli.py:120"],
      "recommendation": "先校验临时文件，再执行原子替换。"
    }
  ]
}
```

## 2. `blue_verdict` 红蓝对抗蓝方裁定表

| 字段 | 类型 | 约束 |
|---|---|---|
| 公共字段 | — | 同上；`summary` 可选 |
| `verdicts` | array | 必填、非空 |
| `verdicts[].claim_id` | string | 必填、非空 |
| `verdicts[].claim` | string | 必填、非空 |
| `verdicts[].status` | string | 严格枚举 `CONFIRMED` / `REFUTED` / `NEEDS_EVIDENCE` |
| `verdicts[].evidence` | string[] | 非空证据锚点 |
| `verdicts[].counter_evidence` | string[] | 可选；提供时每项为证据锚点 |

每条裁定必须附依据；`REFUTED` 与 `NEEDS_EVIDENCE` 应同时提供可核查的反证或缺失证据说明。

```json
{
  "schema_version": 1,
  "kind": "blue_verdict",
  "task_id": "dispute-7",
  "created_at": "2026-12-19T08:05:00Z",
  "verdicts": [
    {
      "claim_id": "C1",
      "claim": "debug 日志更新代表任务仍有进展。",
      "status": "CONFIRMED",
      "evidence": ["plugins/subagent-dispatch/lib/monitor.py:1"]
    }
  ]
}
```

## 3. `verifier_receipt` Verifier 核验回执

| 字段 | 类型 | 约束 |
|---|---|---|
| 公共字段 | — | `summary` 可选 |
| `status` | string | `PASS` / `FAIL` / `INCONCLUSIVE` |
| `checks` | array | 必填、非空 |
| `checks[].id` | string | 必填、非空 |
| `checks[].status` | string | `PASS` / `FAIL` / `SKIPPED` |
| `checks[].evidence` | string[] | 非空证据锚点 |
| `evidence_paths` | string[] | 非空；证据、结果或日志路径 |
| `hallucinations` | string[] | 必填，可为空；记录被拒绝的幻觉声明 |
| `scope_violations` | string[] | 必填，可为空；记录越界项 |

```json
{
  "schema_version": 1,
  "kind": "verifier_receipt",
  "task_id": "verify-42",
  "created_at": "2026-12-19T09:00:00Z",
  "status": "PASS",
  "checks": [
    {"id": "unit-tests", "status": "PASS", "evidence": ["logs/pytest.log:1"]}
  ],
  "evidence_paths": ["logs/pytest.log"],
  "hallucinations": [],
  "scope_violations": []
}
```

## 4. `failure_handoff_brief` 去锚定失败交接简报

三个要素全部必填，用于两轮止损失败后的模型切换与上下文隔离。

| 字段 | 类型 | 约束 |
|---|---|---|
| 公共字段 | — | `summary` 可选 |
| `verified_facts` | object[] | 非空 |
| `verified_facts[].fact` | string | 已验证事实 |
| `verified_facts[].reproduction` | string[] | 最小复现步骤或命令 |
| `eliminated_hypotheses` | object[] | 非空 |
| `eliminated_hypotheses[].hypothesis` | string | 已排除假设 |
| `eliminated_hypotheses[].failure_evidence` | string[] | 非空失败证据锚点 |
| `unresolved_contradiction` | string | 当前未决矛盾 |

禁止增加 `raw_log`、`debug_log`、`thinking`、`reasoning_chain`、`guess_chain` 等字段；日志通过有界路径引用，原始材料保留在运行账本中。

```json
{
  "schema_version": 1,
  "kind": "failure_handoff_brief",
  "task_id": "failure-9",
  "created_at": "2026-12-19T10:00:00Z",
  "verified_facts": [
    {"fact": "同一输入可稳定复现空结果。", "reproduction": ["uv run python -m pytest tests/test_empty.py"]}
  ],
  "eliminated_hypotheses": [
    {"hypothesis": "偶发网络超时", "failure_evidence": ["logs/offline-repro.log:3"]}
  ],
  "unresolved_contradiction": "进程退出码为 0，但流中不存在 result 事件。"
}
```
