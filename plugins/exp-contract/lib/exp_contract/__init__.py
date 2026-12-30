"""exp-contract — 科研实验契约与跨机治理核心库。

模块分工：
- ``run_id``：不可变 ``run_id`` 生成、校验与排他目录预留。
- ``run_ctx``：实验树解析、轻量运行目录、台账锁与轮转、续跑与对账、作废。
- ``prereg``：预注册校验、预检、冻结、签名 Tag 锚定与版本升级。
- ``guards``：位级/容差守卫、锚点、禁追加、行身份、切分查重、原子写盘与数字包回查。
- ``canonical``：权威索引指针、不可变快照、事件链与 CAS 晋升。
- ``env_profile``：环境画像、白名单采集、秘密降级与密钥提供者。
- ``dispatch``：单仓多机派发前置一致性校验、节点状态探针与分片计划生成。
- ``swanlab_gate``：SwanLab 实时流式跟踪与自动门禁同步链路。
- ``cli``：统一命令行入口（退出码 0/1/2）。
"""

from __future__ import annotations

__version__ = "0.2.0"
SCHEMA_VERSION = 1

__all__ = ["SCHEMA_VERSION", "__version__"]
