# subagent-dispatch

模型优先的外部编排插件：本地 `config.toml` 固定模型与 Harness 绑定，UGW profiles 提供在线能力与可用性，纯 Python 3.11+ 标准库 Core CLI 统一驱动 `grok` / `claude` / `step` / `tianshu`。

- 可见性：`public`
- 版本：`0.5.1`
- 分类：`standalone`
- 生命周期：`active`
- 技能：`subagent-dispatch`

## 快速开始

将 `assets/config.example.toml` 复制到用户配置目录，或通过 `SUBAGENT_DISPATCH_CONFIG` 指定路径；替换占位 URL 与密钥。运行：

```powershell
python -S plugins/subagent-dispatch/lib/cli.py models --capability coding --json
python -S plugins/subagent-dispatch/lib/cli.py doctor --json
python -S plugins/subagent-dispatch/lib/cli.py doctor --check-drift --json
python -S plugins/subagent-dispatch/lib/cli.py run --model <model-id> --mode A1 --slug review --no-skill --prompt-file <prompt.md> --allow-drift --json
```

也可在仓库根使用 `uv run --project plugins/subagent-dispatch python -m lib.cli ...`。Core 无第三方运行时依赖；仅测试使用 pytest。

## 行为契约

- 模型与能力：在线 UGW 合并、离线查询、标签/档位/Harness/可用性过滤、未绑定模型隔离。
- 统一执行：技能池发现与强校验、原子合并 prompt、STARTING 侧车、增量状态、stderr 脱敏、进程树超时终止、全局只追加账本。
- 声明式载体：`assets/harness-baselines.json` 统一登记四载体版本范围、参数、结果事件与运行时检查；CLI choices 和配置校验从基线派生。
- 统一状态机：`lib/state.py` 单点维护终态优先级与增量流累加，`runner` 单次消费 JSONL，`monitor` 和驱动复用同一判定。
- 漂移治理：SessionStart 零子进程读取本地快照；`doctor --check-drift` 本地探测并原子更新快照；`run` 按 `[harnesses.<h>.version_policy]` 执行 warn/strict/off 策略，`--allow-drift` 显式放行并记录。
- 可选契约探针：`doctor --smoke --carrier <h>`（或 `--model <id>`）执行最小无头任务并写 `smoke: true` 侧车。
- 可观测：`status` / `wait` / `audit-stop` / `normalize-stream` / `extract` 跨载体工作。
- 安全：`python -S lib/cli.py guard` 仅用标准库并输出裸决策 JSON；业务 `--json` 输出单一信封。
- 输出：默认 `<cwd>/skills-output/subagent-dispatch/subagent-dispatch/<timestamp>/`；全局账本位于 `$XDG_STATE_HOME/agent-plugins/subagent-dispatch/history.jsonl`。

完整 Schema 与退出码见 [技能 CLI 契约](skills/subagent-dispatch/references/cli-contract.md)。

## 验证

```powershell
uv run --project plugins/subagent-dispatch python -m pytest plugins/subagent-dispatch/tests/
python -S plugins/subagent-dispatch/lib/cli.py --help
python -S plugins/subagent-dispatch/lib/cli.py guard --event SessionStart --json
```
