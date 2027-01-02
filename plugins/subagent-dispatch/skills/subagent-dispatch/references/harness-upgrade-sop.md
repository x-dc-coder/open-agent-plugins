# 载体受控升级 SOP

本流程用于升级 `grok`、`claude`、`step`、`tianshu` 外部 CLI。升级前保留当前可用版本与回滚材料；禁止由 `doctor`、`run` 或 Hook 自动安装、自动更新载体。

## 1. 升级前证据

1. 记录当前版本与解析路径：

   ```powershell
   grok --version
   claude --version
   step --version
   tianshu --version
   ```

2. 运行本地漂移复核并保存输出：

   ```powershell
   python -S <PLUGIN_ROOT>/lib/cli.py doctor --check-drift --json
   ```

3. 核查 `assets/harness-baselines.json` 中的 `tested_range`、`required_flags`、`runtime_checks` 与 `update_suppression`。只把实机确认的版本和开关写入基线。

## 2. 手动升级

1. 使用载体官方安装器升级，固定目标版本；保留旧安装目录、包缓存或可恢复的版本锁定记录。
2. 重新执行四个 `--version` 与 `--help`，核对驱动 `build_spec` 在所有合法模式生成的全部 flags。
3. 运行 `doctor --check-drift`，确认 `version:<harness>` 的版本、范围、缺失 flags 与原因。
4. 更新基线中的 `tested_range` 与 `required_flags`，同步更新本 SOP 的实测记录。
5. 执行回归：

   ```powershell
   uv run --project plugins/subagent-dispatch python -m pytest plugins/subagent-dispatch/tests/ -q
   node --test plugins/subagent-dispatch/tests/test_hooks.mjs
   python -S plugins/subagent-dispatch/lib/cli.py doctor --check-drift --json
   ```

6. 对受影响模型执行 opt-in 探针：

   ```powershell
   python -S <PLUGIN_ROOT>/lib/cli.py doctor --smoke --model <model-id> --json
   ```

## 3. 已实测的自动更新抑制

仅以下两项具备实机依据：

- `step 0.2.x`（本次实测 `0.2.1`）：支持 `--no-update-check`；环境变量 `STEPCODE_DISABLE_PI_SERVICES=1` 可禁用上游更新与目录服务。
- `tianshu-harness v3.37.10`：环境变量 `RIVET_NO_UPDATE_CHECK=1` 可抑制更新检查；驱动默认注入该值。

`grok` 与 `claude` 的自动更新抑制开关尚未核实，基线保持 `update_suppression=null`。禁止猜测开关或宣称已支持。

## 4. 漂移响应与回滚

- `in_baseline`：版本与已登记帮助契约均匹配，可继续执行。
- `unverified`：版本可解析但帮助契约不完整，按 `version_policy` 告警或阻断。
- `incompatible`：缺少必需 flags 或超出测试范围，默认退出 5。先使用模型配置的 `--harness <fallback_harness>`，确认影响范围后回滚。
- `unknown`：无法解析版本或二进制缺失。strict 模式阻断，warn 模式记录告警。

升级引发回归时，恢复旧安装目录或锁定包版本，重新执行 `--version`、`doctor --check-drift` 与 smoke。快照由下一次 `doctor --check-drift` 原子更新；禁止手工伪造快照版本。

应急路径示例：

```powershell
python -S <PLUGIN_ROOT>/lib/cli.py run --model <model-id> --harness <fallback_harness> `
  --mode A1 --slug <slug> --no-skill --prompt-file <prompt.md> --json
```

`--allow-drift` 仅用于已评估风险的一次性放行，必须在运行记录中保留 `drift_overridden=true`，不得作为长期绕过手段。
