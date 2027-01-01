# Conduit Inbox 执行回执 · H1（T0–T1）

- 执行日期：2027-01-01
- 执行人：凝析（Hermes agent，本机）
- 提交：`b27201e` 为起点；本回执随 T0–T1 的提交一起入库
- 未提交变更：无
- 手册版本：H1（Conduit-Inbox-H1.zip SHA-256 `68aeea4cffda997b104c47f9b98cb3a5c7d8e2bfa6a14a69c9ebf4eed6ab93fd`，解压入库 `handoff/H1/`）
- 平台：Windows 11；Python 3.14.9；SQLite 3.53.1；websockets 15.0.1；cryptography 50.0.2
- 设备是否独立：否，单机；是否全新关系：未涉及（合成数据）；外联观测：无（本轮无网络）

| 检查 | 预期 | 实际 | 判定 | 证据 |
|---|---|---|---|---|
| 归档 12 项 | 同 expected.txt，环境符合 | `lab.py check` → `BASELINE OK: 12 matched (local processes only)` | 通过 | 本轮输出 |
| H1 参考模型 18 项 | 决策表自洽 | `contract.py` → `18 matched: reference decisions only` | 通过 | 本轮输出 |
| SQLite 样例 | 约束、回滚、提交 | `check_schema.py` → `5 constraints, rollback and commit` | 通过 | 本轮输出 |
| 候选实现 18 项 | 独立生成的 answers.json 全过 | `drive_contract.py` → `contract.py answers.json` → `18 matched: candidate answers only` | 通过 | `lab/0.3/answers.json` |
| T0 找回起点 | 记录并复跑 | 三项均通过，见上 | 通过 | 本文件 |
| T1 本地事实 | store/policy/迁移/单测 | `lab/0.3/{store,policy,migrate_02}.py`；`test_store.py` 17 tests OK | 通过 | `lab/0.3/` |
| T2 建立关系 | contact.py、建卡与确认 | — | 未运行 | — |
| T3 双向传递 | wire/direct/session | — | 未运行 | — |
| T4 故障与资源 | — | — | 未运行 | — |
| T5 接班与查看 | — | — | 未运行 | — |
| T6 独立双机 | — | — | 未运行（缺第二台设备） | — |
| L0–L5 现场 | — | — | 未运行 | — |

## 变动与回退

- 新增 `handoff/H1/`（H1 包原样解压）
- 新增 `lab/0.3/schema.sql`（H1 原表结构）、`store.py`、`policy.py`、`migrate_02.py`、`drive_contract.py`、`test_store.py`、`answers.json`、`README.md`
- 未改动 `lab/0.2`、`lab/0.2-win`、`docs/spec-0.1.md`
- 回退：删除 `lab/0.3/` 即可，不影响旧实验

## 尚不能推出

- 18 条只是本地决定表；不代表网络会话已实现（T3 未做）
- 没有双机、没有外联观测、没有公网，也没有任何安全评审
- `migrate_02.py` 只验证了合成旧库；旧 `allowed` 按 H1 不迁移，只计数

## 接班

- 已完成的最小事实：本地库与状态机可按 H1 18 场景复现，重启不丢，冲突不覆盖，撤回不抹除已存
- 下一位第一条命令：`cd lab/0.3 && python test_store.py && python drive_contract.py answers.json && python ../../handoff/H1/contract.py answers.json`
- 下一步：T2 `contact.py`（建卡、独立确认、按关系审定入口）
