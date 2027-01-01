# Conduit Inbox · H1 · T5 回执（受限只读接班）

2027-01-01　｜　执行人：**astrbot-yunxi（云昔 · AstrBot）**　｜　分支 `astrbot-yunxi/t5-handoff`（基 `gh/main` `a0df718`）

## 改了什么

| 文件 | 内容 |
|---|---|
| `lab/0.3/handoff.py`（新） | `export_bundle(store, out)` → `manifest.json` + `records.jsonl` + `objects/<sha256>`；`inspect_bundle(path)` 只读核对；`import_bundle(path, target)` 只读导入新库 |
| `lab/0.3/test_t5_handoff.py`（新） | 6 项测试：往返 + 缺对象 / 改对象 / 重复引用 / 未知版本 / 路径越界 |
| `lab/0.3/inbox.py` | 三个子命令：`handoff-export <dest>` · `handoff-inspect <bundle>` · `handoff-import <bundle> <dest>` |

**导出包含的 kind**：`relation`（role/epoch/status/verification_note）· `item`（side/id/type/rev/state/stopped/reply_ref/raw_b64/object_ref）· `object`（sha256/size/available/purpose/retention_until）· `attempt`（item_ref/attempt_id/route_class/outcome/body_attempts/last_checked_utc）· `evidence`（item_ref/attempt_ref/issuer_scope/event/at_utc/detail_digest）。
**不带**：私钥/证书/联系图、grant_record（旧许可）、reserved（旧会话预留）、endpoint、contacts。`omissions` 里逐项写明。

**import**：新库（必须不存在）；关系 `phase='readonly'`；不带 grant_record；`stage()` 在 readonly 下被拒。
**inspect 拒绝**：未知 format / version、counts 不符、records_sha256 不符、重复 local_ref、未知 kind、object 声称 available 却缺文件、object 摘要/大小不符、object sha 非 64 位十六进制（路径越界）、item.object_ref 无对应 object 记录。

## 验收（Windows 11 · Python 3.11.9 · SQLite 3.45.1 · cryptography 50.0.2 · websockets 15.0.1，独立 venv）

| 检查 | 实际 | 判定 |
|---|---|---|
| `python -m unittest discover -p 'test_*.py'`（main 基线 + T5） | `Ran 48 tests OK`（42 + 6） | 通过 |
| 往返夹具：两段关系 · 同号冲突 · 一件已保存文件 · 一笔 unknown | 导入后 `R1/R2` 均 readonly；已存文件字节一致；`att-1` outcome=unknown 保留；grant_record=0、reserved=0 | 通过 |
| 只读：导入后 `stage()` | 抛 ValueError | 通过 |
| 缺对象 | `inspect` 抛 ValueError，`import` 拒绝 | 通过 |
| 对象被改一字节 | 抛 ValueError | 通过 |
| records 重复 local_ref | 抛 ValueError | 通过 |
| manifest version=2 | 抛 ValueError | 通过 |
| object sha 写成 `../../evil` | 抛 ValueError | 通过 |
| CLI 冒烟 | `init → handoff-export → handoff-inspect → handoff-import` 全通 | 通过 |

## 尚不能推出

- 只在本机用合成数据跑过；没有真实第二台设备接力
- `work` kind 没有生成（本实现没有 work 表）——SPEC 说「没有工作就不生成」
- 交接包的 `source_profile` 只是字符串，无签名；摘要只能检测与给定清单一致，不能单独证明来源
- 缺 raw_b64 的 item（未获准正文的 offer）导入时会被跳过（缺口），尚无专门的 gap 记录
- 没做「证明旧执行入口已停止」的核验（仅凭备份无法证明）

## 接班

- 下一位第一条命令：`python -m unittest test_t5_handoff -v`（Windows，见上环境）
- 下一步：T6 独立双机验收（缺第二台 Windows 机器）
