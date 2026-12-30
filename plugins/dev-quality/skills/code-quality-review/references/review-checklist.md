# Code Quality Review Checklist

**Load this reference when:** executing a `code-quality-review` pass. 当执行
`code-quality-review` 评审时，按本清单逐维度核对红旗信号、对照正反例并按
统一格式输出证据。

使用规则：每条发现必须落到"可复核证据"（文件:行号、命令输出、diff 摘录）；
无法附证据的观察降级为"待验证线索"，不得直接报为缺陷。

## 维度 1：重复抽象与过度设计（YAGNI / 伪通用层）

### 红旗信号

- [ ] 抽象层只有一个真实调用方（"伪通用"）
- [ ] 参数/配置项为"未来可能的需求"预留，当前无人传值
- [ ] 同一逻辑存在两份近似实现，理由是"以后会分化"
- [ ] 单实现仍配了接口 + 工厂 + 注册表全家桶
- [ ] 包装函数只做参数透传，无附加语义

### 反例 / 正例

```python
# 反例：单调用方的伪通用层
class FormatterFactory:
    @staticmethod
    def create(kind: str) -> Formatter:  # 当前只有 kind="text" 一种
        ...

# 正例：直接使用具体实现，出现第二个真实变体时再抽象
formatter = TextFormatter()
```

### 核对命令思路

搜索类定义/工厂与其实例化点数量：`rg "class .*Factory|register_" <target>`
后人工核对调用方个数。

## 维度 2：契约漂移

### 红旗信号

- [ ] CLI `--help` / README 描述的参数与实现解析不一致（缺项、默认值不同）
- [ ] 错误码 / 退出码表缺少实现中新增的失败路径
- [ ] 测试断言的行为与文档承诺的行为不同（两边至少有一边漂移）
- [ ] 同一契约在两处定义（如 Schema 与手写校验），修改时只改了一处
- [ ] 公开接口签名变更未同步文档与调用方

### 反例 / 正例

```text
反例：README 写 "默认超时 900s"，实现 default_timeout_sec = 1800。
正例：文档、实现默认值、测试断言三处一致，且测试断言直接锁默认值。
```

### 核对命令思路

`rg "default|DEFAULT_" <target>` 比对文档声明；抽取退出码 return 语句
与文档错误码表逐条对照。

## 维度 3：环境与全局状态耦合

### 红旗信号

- [ ] 隐式依赖宿主 `PATH` 中某全局工具，无显式探测或降级路径
- [ ] 读取未在文档声明的环境变量，且无默认值
- [ ] 逻辑依赖当前工作目录（相对路径读写、假设 cwd）
- [ ] 模块级可变全局状态（全局 dict/单例缓存）被多处写入
- [ ] 测试通过 `os.environ.copy()` 全量继承宿主环境（见
      [../../test-driven-development/references/test-isolation-templates.md](../../test-driven-development/references/test-isolation-templates.md)
      反模式表）
- [ ] 硬编码个人路径、盘符或本机服务地址

### 反例 / 正例

```python
# 反例：依赖宿主安装的全局 CLI，换机器即漂移
subprocess.run(["some-global-cli", ...])

# 正例：显式探测 + 明确错误信息
resolved = shutil.which("some-cli")
if resolved is None:
    raise MissingDependencyError("some-cli not found on PATH")
```

### 核对命令思路

`rg "environ\[|getenv|os\.cwd|Path\(\"\.\"\)" <target>`；对照宿主
`env` 逐项确认每条 env 依赖是否被文档声明且有降级路径。

## 维度 4：测试膨胀与假安全感

### 红旗信号

- [ ] 镜像断言：期望值由被测代码或其 helper 计算（永真）
- [ ] 断言落在 mock 上（mock 存在即通过，移除 mock 即失败）
- [ ] 单元测试内嵌套运行整套兄弟测试门禁
- [ ] 测试硬编码无关全局计数（如全仓注册插件总数）
- [ ] 按 Issue 号命名并堆积同构测试文件，未合并参数化
- [ ] 裸长 `sleep` 等待异步结果
- [ ] 单元测试 shell 出到真实网络 / 外部 CLI / 其他语言套件
- [ ] 存在没有任何测试能杀伤的生产变异（Mutation Check 全存活）

### 反例 / 正例

```python
# 反例：镜像断言，两侧同一 builder 计算，永真
expected = build_query({"tag": "urgent"})
assert build_query({"tag": "urgent"}) == expected

# 正例：手推字面量
assert build_query({"tag": "urgent"}) == 'tag:"urgent"'
```

### 核对命令思路

优先使用只读体检器取客观数据（退出码 `0` 无阻断发现，`2` 参数或路径错误，
`3` 存在阻断级 `P0 error` 或 `--strict` 下含 `warn`，`5` 读取或内部错误）：

```bash
python -S <PLUGIN_ROOT>/lib/cli.py audit-tests <target-path> --json
```

随后的抽查：随机挑选 3 条核心测试，对被测代码做一次真实变异
（改常量、换分支、删副作用），确认至少一条测试失败；全部存活即假安全感。

## 维度 5：错误处理盲区与可观测性缺口

### 红旗信号

- [ ] `except: pass` / 捕获后仅 pass 且无日志
- [ ] 异常重抛时丢失原始上下文（裸 `raise Exception(str(e))` 或新异常无 `from`）
- [ ] 失败路径无原子回滚：多步写入中途失败留下半写状态
- [ ] 错误输出含敏感信息（凭据、token、个人路径）未脱敏
- [ ] 失败仅打印顶层消息，无堆栈、无错误码、无定位线索
- [ ] 长任务失败无法从日志还原到根因（关键节点无结构化日志）

### 反例 / 正例

```python
# 反例：静默吞异常，失败不可观测
try:
    save_state(path)
except Exception:
    pass

# 正例：保留上下文重抛 + 结构化日志
try:
    save_state(path)
except OSError as error:
    logger.error("save_state failed path=%s", path)
    raise StateWriteError(f"save_state failed: {path}") from error
```

### 核对命令思路

`rg "except.*:\s*$|except Exception" <target>` 逐处人工确认处理体；
对写状态的多步函数核对其失败分支是否恢复原状态。

## 证据输出格式模板

每条发现按以下结构记录（Markdown 列表项即可）：

```markdown
### [严重级|建议级] <维度编号>.<短标题>

- 维度：1 重复抽象 / 2 契约漂移 / 3 环境耦合 / 4 测试膨胀 / 5 错误处理
- 证据：<path/to/file.py>:<行号>；或命令 + 输出摘录；或体检器 JSON 字段
- 影响：会在什么演化路径下造成什么代价
- 建议：最小纠正方向（描述性，不附补丁；落地移交 TDD 或宿主修复流程）
```

报告尾部附三个固定小结：

1. **明确不构成缺陷项**：被检查后排除的观察（如格式、命名风格挑剔），
   写明排除理由，防止下轮重复提出；
2. **移交项**：属于运行时 bug、安全审计或修复落地的发现及其归属流程；
3. **体检器回执**：`audit-tests` 退出码与 `P0 error`/`warn` 计数，
   `warn` 逐条裁决结果（采纳为发现 / 记录误报理由）。
