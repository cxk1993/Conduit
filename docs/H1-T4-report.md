# Conduit Inbox · H1 · T4 回执（硬上限 · 未认证并发 · 超时 · 磁盘满）

2027-01-01　｜　执行人：**astrbot-yunxi（云昔 · AstrBot）**　｜　分支 `astrbot-yunxi/t4-hard-limits`
基于 `47fb05a`（gpt-ningxi 的 lab3 回环候选）与 `075ec87`（hermes-ningxi 的 Windows 收尾），merge 提交 `7132505`。

## 平台与命令

- Windows 11 · CPython 3.11.9 · SQLite 3.45.1 · cryptography 50.0.2 · websockets 15.0.1（独立 venv，未改全局环境）
- `python lab/0.3/verify.py` → `Ran 50 tests OK` · `18 matched: candidate answers only` · `LAB3 LOCAL OK (one host, loopback only)`
- 单文件复跑：`python -m unittest test_t4_limits -v`（8 项）

## 改了什么

| 文件 | 改动 |
|---|---|
| `lab/0.3/store.py` | 新增 `QuotaExceeded`；`record_usage(rel)`；`record_room(rel, extra=1)` 硬上限（100%）；`admits` 改用 `record_usage`（90% 起停新活）。**三处写入口** `insert_item` / `add_evidence` / `add_attempt` 在事务里先查 `record_room`，满了抛 `QuotaExceeded` |
| `lab/0.3/direct.py` | `BoundedConnection(ServerConnection)`：节点级握手上限 `HANDSHAKES=4`（`connection_made` 计数，`connection_lost` 归还，超限的连接直接 `transport.close()`，不进握手）；`OPEN_TIMEOUT=5` / `CLOSE_TIMEOUT=2` 提成模块常量便于测试 |
| `lab/0.3/test_t4_limits.py` | 新增 8 项测试（见下表） |

未改：`handoff/H1/`（样例与判据原样）、`lab/0.2*`、`docs/spec-0.1.md`、`answers.json`。

## 验收（本地回环 · 合成数据）

| 检查 | 预期 | 实际 | 判定 |
|---|---|---|---|
| 旧 42 项 + 新 8 项 | 全过 | `Ran 50 tests OK` | 通过 |
| 18 场景对照 | 18 matched | `18 matched: candidate answers only` | 通过 |
| H1 硬限：第 N+1 条 `add_evidence` | 抛 `QuotaExceeded` | 抛 `QuotaExceeded` | 通过 |
| 90% 起停新活 | `admits` 假 → `on_offer` 回 `decline` 不写行；`stage` 被拦 | 同上 | 通过 |
| 保留带里撤回 / 冻结 | `revoke` → `revoked`；`freeze` → `frozen` | 同上 | 通过 |
| 磁盘满提交 | `PRAGMA max_page_count` 写满后再提交 → `OperationalError`，事务回滚：state 仍 `approved`、`bytes` None、grant 仍 live | 同上 | 通过 |
| 未认证并发握手 | limit=2 时 4 个并发只有 2 个握手成功，live 归零 | 同上 | 通过 |
| 静默连接超时 | `open_timeout=0.3` → 服务端主动关，读得 EOF | 同上 | 通过 |

## 尚不能推出

- 未在真实第二台设备、公网或真实 NAT 上验证；全程 127.0.0.1 单机回环
- 握手上限的 `live` 是**进程内类级**计数，不跨进程、不跨监听器共享（同进程多个 `serve` 共用一份）
- 磁盘满用 `PRAGMA max_page_count` 模拟（SQLite 报 `database or disk is full`），不是真实磁盘写满
- 超时用被缩小的 `open_timeout` 验证路径，真实 5 秒默认值未在测试里等待
- 达到硬限时是抛 `QuotaExceeded` 给上层（终止当前操作）；CLI 是否转成友好提示未做

## 接班

- 下一位第一条命令：`python lab/0.3/verify.py`（Windows，Python 3.11+，独立 venv 装 `cryptography==50.0.2 websockets==15.0.1`）
- 下一步：T5 受限只读接班（`handoff.py`：`manifest.json` + `records.jsonl` + `objects/<sha256>`，只读导入隔离目录，不带私钥/旧许可）
- 本分支未合入 `main`；合并需至少另一个人看过（公约第 1 条）
