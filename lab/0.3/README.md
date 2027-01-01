# lab 0.3 · 本地事实（H1 T1）

对《总交流模块执行手册 · H1》T1 的实现：`store.py`（SQLite 持久化）、`policy.py`（收件方决定状态机）、`migrate_02.py`（0.2 旧库只读导入）、`drive_contract.py`（用实际实现跑 18 个场景）、`test_store.py`（17 个单元测试）。

- 表结构：`schema.sql`，照抄 H1 附件，`user_version=3`；打开旧库会拒绝。
- 不用网络，不用模型。所有写操作都在 `BEGIN IMMEDIATE` 短事务里。

## 跑

```bash
cd lab/0.3
python drive_contract.py answers.json
python ../../handoff/H1/contract.py answers.json   # 18 matched: candidate answers only
python test_store.py                               # 17 tests OK
```

## 对应 H1 的点

| H1 要求 | 这里怎么做 |
|---|---|
| 真实数据库可以重启 | `test_restart_keeps_state`：关库重开，pending→approve 照常 |
| 空件和未收分开 | 没行 = 未收；有行 `bytes IS NULL` = 已见未收；零字节 `bytes=b''` = 已收 |
| 原件和冲突分开 | 同号异文只写一条 `conflict` 证据，`raw` 与 `bytes` 不动 |
| 撤销和已保存分开 | stored 之后 revoke：`item.state` 仍 `stored`，`grant_record.state=spent` |
| 预留在同一事务里占位 | `reserved(rel,id)` 唯一约束；抢同一编号的第二方 IntegrityError |
| 提交先落库再回执 | `store_bytes()` 一个事务里写 bytes、stored、spent、删预留、记证据 |
| 撤回在提交前 | 收到正文时重新查 `state=='approved'`，否则 decline |

## 迁移

`python migrate_02.py OLD/state.sqlite NEW.sqlite`：旧库只读，新库必须不存在。
旧 `allowed`（放行表）不迁移，计数写进返回值 `allowed_dropped`；旧 `log` 记为 `legacy-*` 证据。
