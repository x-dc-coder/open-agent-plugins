# Test Isolation Templates

**Load this reference when:** writing tests that spawn subprocesses, touch the
filesystem, or must not depend on the host environment. 当编写需要子进程、临时
文件或必须与宿主环境解耦的测试时，直接套用本参考的可复用隔离模板。

模板收敛自本仓 #46 的真实门禁实践（Python 标准库守卫与平台共享 Hook 的
跨宿主回归测试），全部使用相对路径或 `<...>` 占位符，可直接改造。

共同目标：**测试只看见它显式声明的环境**。宿主 PATH、全局配置、兄弟测试
套件、真实时钟与真实网络都视为不可信输入。

## 1. Python `pytest` 隔离模板

### 1.1 最小环境变量白名单 `_minimal_env()`

子进程测试禁止 `os.environ.copy()` 全量继承——宿主上任何无关变量
（代理、虚拟环境、个人工具路径）都会变成隐性测试依赖。只传白名单：

```python
import os
from pathlib import Path
import sys

PLUGIN_ROOT = Path(__file__).resolve().parents[1]


def _minimal_env() -> dict[str, str]:
    """构造子进程最小环境：显式白名单，而非继承宿主全量 env。"""
    env = {"PYTHONUTF8": "1", "PYTHONPATH": str(PLUGIN_ROOT)}
    for name in ("SYSTEMROOT", "WINDIR", "COMSPEC"):
        value = os.environ.get(name)
        if value is not None:
            env[name] = value
    return env
```

要点：

1. `PYTHONUTF8=1` 锁死 UTF-8，避免 Windows 默认代码页导致断言文本不一致。
2. `SYSTEMROOT`/`WINDIR`/`COMSPEC` 是 Windows 上 Python 启动与
   `subprocess` 的硬依赖，按需保留；POSIX 环境替换为 `PATH` 指向受控目录。
3. 白名单按测试实际需要增删，**每一项都能说出保留理由**，否则删除。

### 1.2 `tmp_path` 隔离文件系统

所有落盘读写进 `tmp_path`，测试结束由 pytest 自动清理：

```python
def test_writes_state_file(tmp_path: Path) -> None:
    state_file = tmp_path / "state.json"
    state_file.write_text("{}", encoding="utf-8")
    result = run_tool(["--state", str(state_file)])
    assert result.returncode == 0
```

规则：测试内禁止写当前目录、`$HOME`、系统临时目录根或仓库工作树；
需要固定相对结构时在 `tmp_path` 下自建（`tmp_path / "nested" / "dir"`）。

### 1.3 `monkeypatch` 隔离跨语言慢边界

单元测试禁止真实调用外部兄弟测试套件（如 Python 单测里跑整套
`node --test`）。用 `monkeypatch` 把该慢边界替换为 stub，由独立门禁层
真实覆盖：

```python
def test_update_gate_invoked(monkeypatch, tmp_path: Path) -> None:
    gate_calls: list[Path] = []

    def stub_node_gate(root: Path) -> tuple[bool, list[str]]:
        gate_calls.append(root.resolve())
        return True, ["node --test stub passed"]

    # 兄弟 Node 测试套件由独立门禁运行；此处只隔离该慢速外部边界。
    monkeypatch.setattr(module_under_test, "_gate_node_tests", stub_node_gate)

    result = module_under_test.apply(root=tmp_path)
    assert result.ok
    assert gate_calls == [tmp_path.resolve()]
```

要点：

1. stub 保留真实签名与真实返回类型，断言"被调用且参数正确"，
   而不是断言 stub 自己（测 mock 不测行为，见 writing-good-tests）。
2. 慢边界的**真实行为**由集成层/独立门禁用例覆盖；单元层只验证编排逻辑。
3. 需要 stub 外部兄弟套件退出码时，让 stub 返回多个场景的参数化结果，
   而不是真实跑两遍兄弟套件。

## 2. Node `node:test` 隔离模板

### 2.1 最小 `childEnv()`

```javascript
const path = require('node:path');

function childEnv() {
  // 仅保留 Node 可执行目录与必要系统键，杜绝继承宿主全量 env。
  const env = { PATH: path.dirname(process.execPath), PYTHONUTF8: '1' };
  const systemKeys = new Set([
    'systemroot', 'windir', 'comspec', 'systemdrive', 'patext',
    'temp', 'tmp', 'tmpdir', 'home', 'userprofile', 'localappdata',
  ]);
  for (const [key, value] of Object.entries(process.env)) {
    if (value !== undefined && systemKeys.has(key.toLowerCase())) env[key] = value;
  }
  return env;
}
```

要点：

1. `PATH` 只指向 Node 自身目录，保证子进程内"全局工具缺失"等场景
   与宿主安装了什么无关。
2. `systemKeys` 为小写集合、遍历时统一 `toLowerCase()`，跨平台
   大小写不敏感匹配；Windows 需要的 `SystemRoot` 等键按需保留。
3. 同样遵守"每一项都能说出保留理由"。

### 2.2 `fs.mkdtempSync` + `after` 清理

```javascript
const test = require('node:test');
const fs = require('node:fs');
const os = require('node:os');
const path = require('node:path');

test('writes report into temp dir', (t) => {
  const workDir = fs.mkdtempSync(path.join(os.tmpdir(), 'plugin-test-'));
  t.after(() => fs.rmSync(workDir, { recursive: true, force: true }));

  const report = runTool({ cwd: workDir });
  assert.equal(report.exitCode, 0);
  assert.ok(fs.existsSync(path.join(workDir, 'report.json')));
});
```

规则：`t.after` 注册与 `mkdtempSync` 成对出现；清理失败不静默
（`force: true` 只容忍目录不存在，权限错误仍会抛出）。

### 2.3 Clean-Room 环境变量覆盖

模拟"干净用户环境"或"缺失全局工具"时，显式覆盖冒充宿主身份的键：

```javascript
function cleanRoomEnv(overrides = {}) {
  const env = childEnv();
  // 隔离宿主个人配置，保证测试不读取真实用户目录。
  env.HOME = path.join(os.tmpdir(), 'clean-home');
  env.USERPROFILE = env.HOME;
  env.XDG_CONFIG_HOME = path.join(env.HOME, '.config');
  fs.mkdirSync(env.XDG_CONFIG_HOME, { recursive: true });
  return Object.assign(env, overrides);
}
```

要点：

1. `HOME` / `USERPROFILE` / `XDG_CONFIG_HOME` 必须指向测试自建的临时目录，
   防止读到真实用户配置造成"本机能过、CI 挂掉"。
2. 覆盖值仍然落在 `os.tmpdir()` 内并纳入清理，不要指向仓库相对路径。
3. `overrides` 用于单条测试的定向注入（如故意设坏值验证错误路径）。

## 3. 反模式对照表

| 反模式 | 为什么错 | 正确做法 |
| --- | --- | --- |
| 单元测试内嵌套运行整套兄弟门禁（如 PyTest 里跑全量 `node --test`） | 单测耗时暴涨到分钟级；兄弟套件失败污染本套件结果 | `monkeypatch`/stub 隔离慢边界，真实覆盖交给独立门禁层 |
| `os.environ.copy()` / 展开继承宿主全量 env | 宿主代理、个人工具、虚拟环境变量变成隐性依赖，换机器即漂移 | 白名单 `_minimal_env()` / `childEnv()`，每项可说出保留理由 |
| 硬编码全局计数（如断言"全仓注册插件总数为 N"） | 任何无关插件增删都会击穿本测试；测的是全局状态不是被测行为 | 断言与被测模块直接相关的集合内容或行为结果 |
| 按 Issue 号命名膨胀文件（`test_issue_123_extra_case.py` 堆积） | Issue 编号不表达行为；同构用例反复复制造成维护负担 | 以行为命名并合并为参数化/表驱动用例；每个真实回归保留一条最小复现 |
| 裸长 `sleep` 等待异步完成 | 既有确定性风险又拖慢套件；sleep 时长宿主相关 | 轮询条件或等待显式完成信号，设明确超时上限 |
| 测试读写 `$HOME`、仓库工作树或系统临时目录根 | 依赖宿主个人环境，且可能污染真实数据 | `tmp_path` / `mkdtempSync` + `after` 清理 |
