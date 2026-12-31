# subagent-dispatch

模型优先的外部编排插件，版本 `0.4.0`。主会话保持战略薄协调，所有确定性行为由纯标准库 Python Core CLI 统一驱动，跨 `grok` / `claude` / `step` / `tianshu` 四类载体工作。

## 核心能力

- 模型优先路由与全模型兜底：本地 `config.toml` 固定模型与 Harness 绑定，支持 `fallback_harness` / `fallback_carrier_model` 及 `run` / `plan --harness <name>` 显式切换兜底载体（如 `grok`）；UGW profiles 提供在线能力与任务类型档位映射，远端未绑定模型仅作候选。
- 隔离执行模式：
  - `A1`：只读评审、调研，禁用写入工具；
  - `A2`：临时 worktree 中可验证评审；
  - `B1`：原地串行修改，Git 工作区必须干净（显式 `--allow-dirty` 才可绕过）；
  - `B2`：隔离 worktree 中并行或高风险修改；
  - 支持 `--resume <session-id>` 续跑（`ResumeA1` / `ResumeB`）。
- 跨载体监控与提取：`status` / `wait` / `audit-stop` / `normalize-stream` / `extract` 跨载体工作；`wait` 返回 `ALL_TERMINAL` / `PARTIAL_ANOMALY` / `TIMEOUT`。
- 分级验收：`L1`（单文件局部修改）、`L2`（多功能或 CLI 行为变更）、`L3`（安全、核心契约、Schema 或发布门禁交叉评审 / 红蓝对抗）。

## 环境要求

- Python >= 3.11，Core CLI 无第三方运行时依赖（仅测试使用 `pytest`）。
- 所选模型对应的宿主 CLI 位于 `PATH`（`grok`、`claude`、`step` 或 `tianshu` / 兼容别名 `rivet`）。
- 使用 `tianshu`（`tianshu-harness`）载体时需满足 `Node.js ^24.22.1 || ^26.12.1`；因无头模式缺少命令行只读工具隔离参数，`A1` / `ResumeA1` 会显式拒绝（改用隔离 worktree `A2` 或 `--harness grok` 兜底）。

## 首次配置

1. 复制插件根 `assets/config.example.toml` 到用户配置目录，或通过环境变量 `SUBAGENT_DISPATCH_CONFIG` 指定路径。
2. 将模板中的占位 URL（`https://ugw.example.invalid`）与凭据（推荐环境变量 `${UGW_API_KEY}` 或 `api_key_file`）替换为本地值。
3. 验证配置与可用性：

```bash
python -S <plugin-root>/lib/cli.py doctor --json
python -S <plugin-root>/lib/cli.py models --capability coding --available-only --json
```

真实密钥只放用户配置文件、环境变量或 `api_key_file`，禁止写入仓库、prompt 与日志。

## 快速上手

```bash
# 1. 按能力选模型
python -S <plugin-root>/lib/cli.py models --capability coding --json

# 2. 只读评审派发（A1 模式）
python -S <plugin-root>/lib/cli.py run --model <model-id> --mode A1 --slug review --no-skill --prompt-file <prompt.md> --json

# 3. 监控与提取结果
python -S <plugin-root>/lib/cli.py wait --dir <run-dir> --names review --json
python -S <plugin-root>/lib/cli.py extract --dir <run-dir> --slug review --json
```

## 输出目录规范与安全边界

- 每次 `run` 自动落盘 `<cwd>/skills-output/subagent-dispatch/subagent-dispatch/<YYYYMMDD-HHMMSS>/`。
- 全局只追加账本位于 `$XDG_STATE_HOME/agent-plugins/subagent-dispatch/history.jsonl`。
- `guard` 子命令仅使用 Python 标准库（可用 `python -S` 直启），输出裸决策 JSON。
- 退出码 `0` 仅表示 `DONE_OK`；B2 合并与 worktree 清理由主会话执行。

完整参数、Schema 与退出码见插件内 `skills/subagent-dispatch/references/cli-contract.md`。
