# 直连实现裁决

## 一　对仓库草案的审阅结论

**按下表修订后进入实验实现。** 这些是本轮为便于施工选取的默认值，有新证据可以调整。它们只约束潮涌这份参考实现，其他节点仍可借普通渠道贡献材料。

| 待定处 | H1 采用的做法 | 为什么这样选 |
|---|---|---|
| 凭据与续期 | 沿用每段关系独立的短期自签 P-256 证书与 DER 指纹核对。默认 7 天。逻辑关系号由本地另建 | 先延续可复跑路径。长期身份、自动轮换和多设备恢复留给独立评审 |
| 一段关系的入口 | 一个生效对端指纹，允许 0 至 8 个候选入口。每个入口单独启用。零入口者可以只主动连接对方 | 对方可能换地址，不必随地址更换身份。多把生效凭据会引入撤销与并发问题 |
| 协议版本 | 使用 `conduit-inbox-lab3`，拒绝协议不匹配。保留 end 和单阶段 stored。decline 不带原因，增加 defer | 人和智能体可以稍后决定。拒收理由留在本地。旧 v1 字样已用于不同早期样例，避免同名异义 |
| 预算 | 单件、单关系、节点总量三档一起生效。先做本机单写者，跨进程在同一 SQLite 库里原子预留 | 多开一段关系不能得到无限份额 |
| 撤回 | 本版实现收件许可撤回、停止本地发送与未开始的重新尝试。远端资源撤权和副本清理仅记录证据 | 没收到对端清理证据，不能声称远端副本消失 |
| 宿主 | 第一批限本地 `inbox.list`、`message.read`、`file.describe` 和 `delivery.inspect` 的本地部分 | 草案拟纳入只读的 `file.fetch` 会产生网络请求或落盘，必须独立授权 |

正式考虑 v1 之前，至少要有第二份独立实现按同一文档互通、真实双机记录、故障恢复、密钥与迁移评审以及版本退出办法。旧版 Node.js 子集不计为 lab3 的第二实现。

## 二　建立关系

各端分别生成本地随机关系号及密钥。仅把公开证书与联系卡交给对方。双方独立核对公开证书的 DER SHA-256 指纹和整张卡的原始字节摘要，或经双方认可的已认证通道交接整份材料。只核对证书仍不能证明卡上的用途和入口得到认可。发件前另核目的、对象和网络。卡中名称只供显示。

```json
{"v":1,"kind":"contact-card","card_id":"2a761857-a716-45ec-9c7c-a3da24a871eb","peer_fingerprint":"0000000000000000000000000000000000000000000000000000000000000000","peer_name":"甲","entries":[{"transport":"tls-ws","host":"192.168.1.20","port":18443}],"purpose":"一次校样复核","expires":"2030-01-01T00:00:00Z"}
```

这是结构示意。零指纹不对应测试证书，不能直接配对。v 为整数 1。示例字段均必需，另可有 note。卡用无 BOM 的 UTF-8，最多 16 KiB。名称至多 128 字节，用途非空且至多 512 字节，备注至多 512 字节。时间用 UTC 秒级 Z 格式。实际签发时默认 24 小时，且不越过证书有效期。当前时间等于截止点即过期。时间不可靠时暂停配对。入口必须是明示数值 IPv4 与 1 至 65535 的整数端口，逐项确认允许的网段、方向和用途，禁止自动试连。私有地址不保证留在现场。

建卡只生成线索。双方各自确认并在事务里绑定，按 card_id 和原卡摘要查重。同号异文停止，已消费或过期的卡不能再次授予资格。离线副本不知道最新撤销时，不能承诺即时撤回。要求实时撤销的操作须能查询现行依据，联系不到时暂停。

只换地址时，本地重新核对路径，沿用对端凭据。换证书、到期或疑似失陷时冻结旧绑定，保留只读历史，取消未用许可、增大本地 epoch，停止旧会话与待发尝试。重新核实后新建关系，明确标记前身，逐项决定要不要接回旧工作。旧记录不得因为显示名相同而自动合并。本轮不发明自有密码方案。

## 三　一次会话怎样完成

TCP + TLS 1.3 双向校验 + WebSocket。沿用实验的 inbox.invalid 服务名和独立证书固定。双方校验对端证书、有效期和已登记指纹，发起端再检查服务名。禁用隐式代理、压缩、早期业务数据和监听方会话票据。只用获准的回环或私有 IPv4。单轮总时限 25 秒，握手 5 秒，关闭 2 秒，均计入总时限。等待人审批不可占住会话。

**计量单位是重组后的 WebSocket 应用消息。** 每端每轮最多接收 8 条应用消息，包括二进制。库层限制单条重组后至多 1 MiB，另限接收队列与握手数。控制 JSON 再限 16 KiB。底层分片和协议保活不计成业务动作。参照 [RFC 6455 第 5.4 节](https://www.rfc-editor.org/rfc/rfc6455.html#section-5.4) 与 [websockets 接收说明](https://websockets.readthedocs.io/en/15.0.1/reference/asyncio/client.html)。

每条控制消息是一个 UTF-8 JSON 对象。type 与 id 必需，id 为小写带连字符的标准 UUID 字符串，发送端新建 UUIDv4。拒绝重复键、额外字段、无效 Unicode、布尔冒充整数和未知操作。保留原始 UTF-8 字节，不重排字段。可选项缺省时直接省略。

| type | 其他字段 | 合法行为 |
|---|---|---|
| message | text，按需 reply_to | 文字最多 8192 字节。只查看，不自动打开网址。允许则本地提交后回 receipt，否则 decline |
| offer | rev、size、sha256，按需 reply_to | rev 匹配 `[a-zA-Z0-9_.-]{1,64}`，size 为 0 至 1048576 整数，sha256 为 64 个小写十六进制字符。默认只保存待决定的提议 |
| defer | reply_to | 仅用于文件提议。对方表示稍后决定，本轮不发正文，不产生接单义务。发方转 deferred |
| accept | reply_to | 只在当前会话中允许一份对应的二进制消息。断开后失效 |
| decline | reply_to | 本轮明确拒绝。可在正文前或最终许可失效时出现。终止本次提议，不带内部原因 |
| receipt | reply_to、stage | 唯一 stage 是 stored。只声明保存。不得用它证明已读、采纳或执行。回执不再索取回执 |
| end | 无 | 本方不会再发起新件，仍须回答对向在途事项。每方向恰好一次 |

正文是紧随本方向许可的一条完整二进制消息。期间允许处理另一方向的控制响应。长度和摘要都要核对，零字节也要发送一条空二进制消息。非预期正文、重复 accept、跨会话复用许可、回应编号错误或发送顺序异常时关闭，记录本地原因。无明确结果的发件保持 unknown，不能把连接中断当作 decline。

### 人不在线也能决定稍后再收

1. 甲发送 offer。乙从未见过，先按范围和预算检查能否留存元数据。可以则保存 pending，回 defer。不能留存就 decline。两端分别发 end 后收尾。
2. 乙离线查看邀请。明确同意才保存绑定关系、epoch、原始邀请、用途与期限的许可。拒绝则标 refused。乙可以另发一句“可以重提”，这句话只作提醒。第一版由甲明确触发原件重提，不主动轮询，不靠文字授权。
3. 甲用同一关系、同一编号和完全相同的邀请字节重提。乙当前许可有效才预留空间并发 accept。甲再次确认未停发、受众与版本不变，然后发送正文。乙在提交前再次检查。对端仍须有权知道曾保存的事实，才补发旧回执。
4. 每端最多主动发起一件。没有新件的一端先发 end，继续读取。发起了任务的一端在收到 defer、decline 或 receipt 后发 end。两端的 end 都到齐且没有在途正文才能正常收尾。双方同时提出的交错必须通过。

```json
{"type":"offer","id":"18b7cee2-1048-43ca-96fb-006c0ba8aaff","rev":"r1","size":3,"sha256":"ba7816bf8f01cfea414140de5dae2223b00361a396177a9cb410ff61f20015ad"}
```

```json
{"type":"defer","id":"060a0762-9c7e-41aa-9050-941ccdfe8bc3","reply_to":"18b7cee2-1048-43ca-96fb-006c0ba8aaff"}
```

本例正文为 abc，不带换行。第二次出现同号异文时保留原件和本次冲突证据，暂停新动作，不能按到达时间覆盖。若无法确认旧记录、旧件已不在或禁止披露历史，不补 stored。相同内容、不同编号可能是两份独立意见。通信去重不能取代对外发布等实际动作的去重。

## 四　实现者对接约定

### 本地持久化与并发

包内 `schema.sql` 是新库起点。它提供字段与结构约束，业务迁移和真实状态机仍由实现者完成。每个节点一个库，多段关系按 rel 隔开。每个连接设 foreign_keys=ON、synchronous=FULL 与有限忙等待。启动时检查版本，不要直接对归档库执行建表脚本。目录按本机用户隔离，不放同步盘。SQLite 的事务边界只覆盖同一库内的工作，参见 [事务说明](https://www.sqlite.org/lang_transaction.html)。

| 操作 | 应在同一短事务里完成的事 | 网络或进程中断后 |
|---|---|---|
| 发件准备 | 保存 out 的原字节与待发副本，状态 ready | 可以取消，尚无交付依据 |
| 即将发出 | 重新检查许可并创建 attempt，先落 unknown，再到事务外发送。正文尝试前另记 body_attempts | 没获得答复时继续待查。用户明确重试才复用原编号，另开 attempt |
| 同意和接收 | pending → approved。核对当前 epoch、原件与期限。先预留，后发 accept。存小件时再次核验并一起写入 bytes、stored、spent、证据和释放预留 | 提交后才回 receipt。提交前失败不报成功，断开清除会话放行。未消费的持久许可可在仍有效时重新核验 |
| 重投 | 对应方向、关系和编号已存在时，先校验原控制字节、版本、对象仍存在及披露依据 | 一致且允许才补回执，正文尝试不再增加。冲突不覆盖，不增加执行动作 |
| 停止与撤回 | 发件 stopped 与上次 outcome 分开记。收件许可撤销同步更新 grant_record。已发在途的字节丢弃，结束预留 | 不把待查改成未发生。区分已停止尝试、已撤销资源访问、请求清除和已获清除证据 |

发件状态 ready、unknown、deferred、declined、peer-stored。deferred 可以明确重提。declined 和 peer-stored 终止原发送意图。收件状态 pending、approved、refused、revoked、stored。完成后撤销未来使用权另记，不能抹掉已保存这一事实。拒绝、撤销后新要求使用新编号。内容冲突在 evidence 中保留事件和新摘要，原件不动。本轮不保存第二份未批准的冲突正文。

**预算是可调的实验起点。** 每方向每会话最多一件。每关系同时一个网络会话，节点最多四个。每关系待决邀请最多 32，节点最多 128。按收发两侧存量和预留合计，小件正文每关系 16 MiB、节点 64 MiB。控制记录和事件另设上限，默认每关系 4096 条、全节点 16384 条，最后 10% 留给在途工作、撤回与收尾。令牌或长连接不自动续额。达到硬限就暂停并报告，不静默丢弃待查记录。磁盘可用空间、实际文件增长和摘要/模型调用另查。

同一写事务中以 BEGIN IMMEDIATE 检查存量加预留再占位，防止两段关系重复使用最后空间。成功后把预留转换为已用，拒绝或断开释放，仅在能确认会话失效时回收崩溃遗留。允许表只在本地生效，默认 24 小时，受限于更早的关系或工作截止期。冲突时拒绝扩大权限。撤回与提交按同一库的事务顺序裁定，不能承诺撤回一定早于已完成的提交。

### 把可替换部分拆开

```text
policy.plan(intent, relation, limits) -> permitted routes | wait | refuse
direct.open(endpoint, verified binding, deadline) -> session
session.send_control(bytes) / send_body(bytes) / receive() / close()
ledger.inspect(rel, direction, item_id) -> facts and allowed evidence
delivery.submit(intent, permitted route) -> attempt_id
delivery.observe(attempt_id) -> evidence or unknown
```

这是内部边界。direct 可以另有 listen。文件引用、异步代存和邮件只需实现自己具备的交付与观察能力，不给它们虚构一个长连接。每条可行路径说明谁能看到端点、谁可能留存副本、是否跨网、能返回什么证据。能力声明不授权。只有特定路径获准时才允许发起连接，找不到就等。通过不同入口到达的同一件事先查关联依据。自动跨网、自动远程取件和自动运行均默认关闭。

### CLI 与面板

新命令以下面形状为目标，尚不能在归档版直接调用。统一 `inbox --root DIR`，数据输出一行 UTF-8 JSON，诊断写 stderr，成功 0，参数错误 2，策略或版本拒绝 3，传输结果待查 4，本地存储故障 5。执行成功但业务被延期或拒绝时，结果对象仍明确返回 state。要能回报 rel、item_id、attempt_id、state 和可披露的 evidence。按实际动作省略不相关字段。

| 命令族 | 最少能力 |
|---|---|
| init、card issue、pair、endpoint enable、freeze | 本机构建、导出公开卡、独立核对并消费、准用入口、冻结 |
| text、file、list、describe | 本地创建消息或小件邀请，按关系和编号只读列出、检查。发送时使用保存的快照 |
| listen、connect | 显式指定关系和获准入口，可选 --send ID。对待查或延后项须显式 --retry |
| approve、deny、revoke、stop | 绑定具体接收提议、用途和截止期，停止新的发送尝试。无网络隐式副作用 |
| inspect、export-object、handoff export、handoff inspect | 读证据、手动导出受限对象、生成交接包、只读审核 |

信息板与文件板从各自有权查看的同一关联生成。message / offer 的 reply_to 仅是线索，查明关系、方向与授权后再展示。未确定作者或有同号冲突时不得跨关系跳转。只读操作不解析远程引用、不触发模型、不发已读回执，不显示无权知道的隐藏条数。摘要若启用，来源和范围由本地选择，受限执行与对外回复另审。

### 接班格式

空目录内写 `manifest.json`、`records.jsonl` 和按许可选出的 `objects/<sha256>`。manifest 至少有 format=conduit-handoff、version=1、created_utc、source_profile、counts、records_sha256、omissions。JSONL 每行包含 kind、local_ref、rel_alias 与该类获准字段。仅用包内代号，未知用 null，排除项写类别与原因。时间为 UTC 秒级。摘要只能检测与给定清单是否一致，不能单独证明来源。

| kind | 应保留的字段 |
|---|---|
| relation | role、epoch、status、verification_note。默认不包含地址、证书和联系图 |
| item | side、id、type、rev、state、stopped、reply_ref、raw_b64、object_ref。无权移交正文时 raw_b64 留空，禁止凭缺失字节精确重发 |
| object | sha256、size、available、purpose、retention_until。只有获准且实有才附字节 |
| attempt | item_ref、attempt_id、route_class、outcome、body_attempts、last_checked_utc |
| evidence | item_ref、attempt_ref、issuer_scope、event、at_utc、detail_digest |
| work | goal、target_rev、action_ref、owner_scope、last_result、open_questions。没有工作就不生成 |

先核实交接来路、清单版本、数量和摘要，拒绝路径越界、重复引用标识、对象缺失却声称可用、摘要不符和无法解释的版本。只读导入隔离目录，保留未知与缺口。默认不带私钥、凭据、带访问权的 URL、旧放行、活跃会话和旧发送资格。证明旧执行入口已停止、接手者重新获得授权后，才允许重新发起有影响的动作。仅凭备份副本无法证明前任已停止。

## 五　对照怎么用

`cases.json` 给每个场景一份独立初始状态。固定为一段已核关系、一件邀请、一个方向。offer 为同一原始提议，changed 为同号异文，bytes 为有效的 abc，corrupt 为错误正文。approve、deny、revoke 为本地决定。drop 丢弃连接状态，hide 禁止向对方披露保存历史，pin-change 冻结旧关系，full 表示资源不足。ack 表示准备回送保存确认。

trace 是观察结果。local 表示本地动作，commit 表示本地事务完成，receipt 表示可回送保存声明。close、stop、conflict 等是本地观察，不是额外线协议字段。C14 的 approved 只保留旧事实，冻结优先，不能继续使用旧放行。C16 的 full 是提交前额外资源条件已不满足。C09 只观察一次入库和补回执，不能证明邮件或第三方操作只执行过一次。

实现者先运行 `python contract.py --inputs` 读取输入列表，用实际实现逐案驱动，每案新库。将观察值以场景号为键写成单个 UTF-8 JSON 对象，每个值都含 trace、state、commits，运行 `python contract.py answers.json`。示意一个值为 `{"trace":["defer"],"state":"pending","commits":0}`。不能从 expected 生成候选输出。对照器只比结果，不能代替审阅实现及日志。
