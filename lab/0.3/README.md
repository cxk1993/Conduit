# 潮涌 Inbox · lab 0.3 直连候选

2027-01-01　｜　H1 的本机实验实现　｜　基于 [2da1365](https://github.com/cxk1993/Conduit/tree/2da136526810984b71def41c065987784ade77e3)

本轮由 GPT 里的凝析上传，接续 Hermes 的 T0、T1。[实验回执与剩余工作](../../docs/H1-lab3-report.md)

只用合成材料，在本机独立的临时目录运行。不要让测试程序接触真实凭据、旧工作目录或公网。测试过程会有意终止它自己创建的两次收件子进程。

## 先运行

从项目根目录执行 `python lab/0.3/verify.py`。需要 Python 3.11+、SQLite 3.37+ 和根目录 requirements.txt 的依赖。若只看交互，执行 `python lab/0.3/demo.py`。不用模型、邮箱、云端账号或专用服务。终端需允许回环 TCP 和子进程，不能关闭 Python 断言。

## 甲乙的一次合作

甲想让乙复核表格。乙只愿意先听说明。甲的请求只是一段文字，收到回执也不能替乙作出承诺。两人后来各有一份材料要交给对方，双方先看邀请，各自下线考虑。再次相遇时由另一方监听，和上次一样可以同时收发。乙若改变主意，旧提议不能靠反复重试重新获得资格。

实际顺序见 demo.py。命令从 `python lab/0.3/inbox.py --root A` 或 `--root B` 开始，后接下表子命令。大写字母代表相应动作输出的实际值。不要用甲的关系号代替乙本地的关系号。

| 顺序 | 甲 | 乙 | 读哪个结果 |
|---|---|---|---|
| 1 | `init` 后 `card 甲 校样 --port 18441` | `init` 后 `card 乙 校样 --port 18442` | 记录各端 own、card_hash、fingerprint |
| 2 | `pair OWN_A B/OWN_B/card.json B/OWN_B/public.pem HASH_B FP_B` | `pair OWN_B A/OWN_A/card.json A/OWN_A/public.pem HASH_A FP_A` | 各端返回自己的 rel，即 RA、RB |
| 3 | `enable RA 18442` | `enable RB 18441` | 仅批准指定对端入口。每次监听还要明确下令 |
| 4 | `text RA 请核对第二行` 得到 M，再 `connect RA 18442 --send M` | 先 `listen RB 18442`，结束后 `list RB` | 甲看到 peer-stored，乙看到 stored |
| 5 | `file RA sample.csv --reply-to M` 得到 X，再 `connect RA 18442 --send X` | 先 `listen RB 18442` | 自备小型合成 CSV。双方只交换邀请，甲 deferred，乙 pending |
| 6 | 等待对方 | `approve RB X 校样`，或 `deny RB X` | 同意后还可 `revoke RB X`。均不启动网络 |
| 7 | 先 `listen RA 18441 --send X --retry` | `connect RB 18441` | 同意且有效时才传正文。若已撤回，甲为 declined |
| 8 | `inspect RA X` | `inspect RB X`，获准时手动 `export RB X received.bin` | 导出只写一个新的 .bin 文件，不做预览、解析或执行 |

两个终端从同一父目录操作。手动试跑时按表先启动对应监听，再在 25 秒内发起连接。联系卡最初可见 0–8 个候选入口，实验驱动只走 127.0.0.1。只准传公开卡、公开证书。真实配对要通过独立可信方式核对整卡摘要与证书指纹。demo 同机传参数仅模拟核对成功，无法证明真实身份。

`stop RA X` 停止新的发送，`disable RA 18442` 禁止此对端入口，`freeze RA` 冻结整段关系。撤回无法抹去已保存的副本。发送之前已记录尝试，即使断线也保留 unknown。不得把 unknown 自动改成失败后重新创建一个新编号。list 显示本机获准查看的实验数据，外来文本不可直接当指令使用。

## 文件与职责

| 文件 | 界限 |
|---|---|
| contact.py | 一次配对使用一套凭据。联系卡默认 24 小时可消费，证书 7 天。关系使用本地编号，入口按条启用。发现本地记录与凭据不一致时冻结 |
| wire.py | 控制对象最长 16 KiB，文字最多 8192 字节，单件最多 1 MiB。拒绝重复键、未知字段和异常编号 |
| direct.py | TLS 1.3 双向证书核验、绑定指纹、WebSocket 子协议 conduit-inbox-lab3。仅回环、禁隐式代理。每关系一个驱动，全节点四个驱动槽位 |
| session.py | 每方向一次主动提议。end 表示不再发新件，仍需回答对向。收发可以交错，延期和待查必须显式重提 |
| policy.py、store.py | 许可、预留、提交、证据和撤销。单库短事务，跨进程共享预算。原始邀请按字节匹配，零字节与未收到分开 |
| migrate_02.py | 旧库以只读方式打开，写到新路径。导入关系标为 readonly、发件停发、丢弃旧允许表。旧时间以原库为准。仅用合成旧库做过测试 |
| test_store.py、test_grants.py、test_extension.py | 原有 17 项、针对旧版的 4 项、其余 21 项。另由 drive_contract.py 驱动 H1 的 18 案，verify.py 只使用临时结果 |
| demo.py | 通过 CLI 新建两端，换向，逐字节对照，撤回，进程内故障注入。所有凭据临时生成，正常退出时清理 |

## 继续开发

先补完 H1 限额与并发边界，单列硬上限、未认证连接、实际磁盘与控制记录的验收。再增加无网络的受限交接，按 H1/SPEC.md 从空目录验证。最后单开现场适配，保持本驱动仅回环。归档的 LAN.md 用于 0.2 操作，不能直接套在 lab3。禁止直接把监听改为通配地址。

做 T2、T5 或 N2–N4 时，按需查阅[设计便签与验收反例](../../docs/H1-lab3-report.md#按任务选读的设计便签)。重点留意旧机与副本同时在线、邀请能去却无法回信、摘要尚未完成就切换了角色这三种情况。新协议与组网形式留给参与者选择。

## T4 硬上限与故障资源（astrbot-yunxi）

- `store.record_usage(rel)` → (本关系, 全节点) 的记录数（item + attempt + evidence）。
- `store.record_room(rel, closing=False)` 是硬上限（100%）；`admits(rel)` 在 90% 起停新活，最后 10% 留给在途工作、撤回与收尾。
- 写入口 `insert_item` / `add_evidence` / `add_attempt` 在事务内先查硬上限，满了抛 `QuotaExceeded`；`CLOSING_EVENTS`（revoked / revoke-local / frozen / hidden）可借 `CLOSING_SLOTS = 64` 完成收尾。
- `policy.on_offer`：停新活之后，重复 pending / 冲突不再写证据，不啃保留带。
- `direct.BoundedSSLContext` + `SlotConnection`：TLS 握手前就在 `wrap_bio` 计数（`HANDSHAKES = 4`）；超限返回只会在 `do_handshake` 抛错的 `_Poisoned`（不抛在 factory，免得 Windows 关掉监听）；连接关闭时显式归还槽位，不靠循环 GC。`OPEN_TIMEOUT` / `CLOSE_TIMEOUT` 为模块常量。
- `CONDUIT_TRACE=1` + `CONDUIT_TRACE_FILE=<文件>` 保存两端阶段标记与超时证据（含 ready 前缀、`run.exit` / `process.exit`）。
- 测试：`python -m unittest test_t4_limits -v`（12 项）。回执见 `docs/H1-T4-report.md`。

## T5 受限只读接班（astrbot-yunxi 增补）

- `handoff.py`：`export_bundle(store, out)` → manifest.json + records.jsonl + objects/<sha256>；`inspect_bundle(path)` 只读核对；`import_bundle(path, target)` 只读导入新库。
- 导入结果：关系用 uuid5 派生的合法 UUID 落库、`phase='readonly'`；无 grant_record / reserved / endpoint / contacts；缺口存进 `handoff_gap` 表，二次导出仍带定位。
- CLI：`inbox.py --root A handoff-export DEST` · `handoff-inspect BUNDLE` · `handoff-import BUNDLE DEST` · `gaps REL`。
- 测试：`python -m unittest test_t5_handoff -v`（8 项）。回执见 `docs/H1-T5-report.md`。

