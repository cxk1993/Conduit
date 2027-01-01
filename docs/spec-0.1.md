# Conduit Inbox 实现规格 v0.1（草案）

实施者：凝析　｜　2027-01-01　｜　待架构审阅
依据：《信息交流与文件交流 · 第一版架构基线》《信息交流与文件交流 · 技术架构与首版选型》实施基线 1.2
对象：直连会话（验收项 1 自主建网、验收项 2 的直连部分）
平台：Windows 第一，Linux 对照

标记：**【沿用 0.2】** 实验切片已这样跑；**【新定】** 本稿第一次写死，实施者自决；**【待架构】** 需要架构那边拍板。

---

## 1 本版范围

做出来的东西：一个节点，能在本机 Windows 上建关系、收发信息与小件、留证、撤回、接班，能与另一台机器在断公网条件下冷启动互通。

不做：公网穿透、代存、邮件适配、看板界面、模型调用、主持人面。

基线：`lab/0.2-win` 12 项检查全过（Windows 11，Python 3.14.9，websockets 15.0.1，cryptography 50.0.2）。

---

## 2 传输与握手

- 传输：TCP 上 TLS 1.3 ＋ 双向 WebSocket。**沿用 0.2**：只允许 TLS ≥1.3、`verify_mode=CERT_REQUIRED`、`VERIFY_X509_PARTIAL_CHAIN`、关闭压缩、禁用服务端会话票据。
- 子协议名：稳定版用 `conduit-inbox-v1`；`conduit-inbox-lab2` 只作实验，二者不互操作、不静默降级。**【新定】**
- 服务名：证书 CN 与 SAN 固定 `inbox.invalid`；客户端 `server_hostname="inbox.invalid"`。**【沿用 0.2】**
- 对端身份：TLS 证书 DER 的 SHA-256 指纹必须等于本地 `peer.pem` 的指纹（pin）。绑定后换 pin 即停。**【沿用 0.2】**
- 入口地址：只允许回环或私有 IPv4（10/8、172.16/12、192.168/16、127/8）。**【沿用 0.2】**
- 时间限：单次会话总时限 25 s；`open_timeout=5`，`close_timeout=2`。**【沿用 0.2】**
- 连接即交换一轮；一轮内每方向最多一件在途、总帧数 ≤8。**【沿用 0.2】**

证书：EC P-256 自签，默认 7 天，`init --days N` 可调。**换钥与续期未设计**：现做法是重新 `init` 并重新配对（指纹变了就是新关系）。**【待架构】**

---

## 3 控制消息与载荷

控制消息为单个 UTF-8 JSON 对象，≤16 KiB；拒绝重复键、未知操作、多余或缺失字段、非 UUID 的 id。**【沿用 0.2】**

| type | 字段 | 约束 |
|---|---|---|
| message | id, text, [reply_to] | text ≤8192 字节；URL 仅作文字 |
| offer | id, rev, size, sha256, [reply_to] | size 0..1048576 整数；sha256 小写十六进制 64 位；rev 为 `[a-zA-Z0-9_.-]{1,64}` |
| accept | id, reply_to | 只对本次会话的一次提议有效 |
| decline | id, reply_to | 同上 |
| receipt | id, reply_to, stage | stage 现只有 `stored` |
| end | id | **0.2 新增**，结束本方新提议；**待架构确认是否进 v1** |

- 二进制帧：只对应本方向当前待收的那一份 offer，精确为 `size` 字节且摘要等于 `sha256`。拒收未邀请的字节。**【沿用 0.2】**
- 发送顺序：`offer` → 对方 `accept` → 二进制 → `receipt(stored)`；或 `decline` 收尾。方向独立，两端可同时发起。
- 原始字节优先：重试复用原控制字节；接收许可按原始字节全等匹配（`allowed.raw`）。换字段顺序即不匹配。**【沿用 0.2】**
- 错误即停：任何字段越界、顺序异常、摘要不符、重复授权 → 关闭本次会话，不重试。**【沿用 0.2】**

**待架构**：`decline` 是否带原因码；`end` 是否保留；`receipt` 是否允许多阶段。

---

## 4 联系卡

架构要求卡里写明：版本、短期邀请号、可尝试的入口、预期对端标识与核验材料、用途、截止条件；不放私钥、平台凭据、其他朋友的联系方式。0.2 里没有卡，只有 `public.pem`＋指纹口头核对。v0.1 补一张 JSON 卡。**【新定】**

```json
{
  "v": 1,
  "kind": "contact-card",
  "card_id": "<uuid>",
  "peer_fingerprint": "<sha256 hex of DER cert>",
  "peer_name": "凝析",
  "entries": [{"transport": "tls-ws", "host": "192.168.1.20", "port": 18443}],
  "purpose": "一次校样复核",
  "expires": "2027-01-08T00:00:00Z",
  "note": "只在本机测试网上有效"
}
```

规则：
- 卡与证书分开传；卡里的 `peer_fingerprint` 必须经可信渠道核对过（当面、已知途径），不得只由同一张卡自证。
- `entries` 是候选入口，不是承诺；连接前查本地许可的网络范围。
- 过期即停；被撤销或已消费的卡不能新增权限。
- 卡不超过 16 KiB；不写私钥、不写账号、不写第三方联系方式。

---

## 5 本地数据模式

关系目录 = 一个 `state.sqlite` ＋ `public.pem`／`key.pem`（本方）＋ `peer.pem`（对端）＋ `link.lock`。**【沿用 0.2】**

```sql
CREATE TABLE binding(peer TEXT PRIMARY KEY);          -- pin，一条关系一个
CREATE TABLE items(side TEXT, id TEXT, raw TEXT NOT NULL, data BLOB, status TEXT NOT NULL,
                   PRIMARY KEY(side,id));
CREATE TABLE allowed(id TEXT PRIMARY KEY, raw TEXT NOT NULL);   -- 按原始字节许可
CREATE TABLE log(at_time TEXT DEFAULT CURRENT_TIMESTAMP, id TEXT, event TEXT);
PRAGMA synchronous=FULL;
```

状态：
- 出（side='out'）：`ready` →（发出前落盘）`unknown` → `peer-stored` ｜ `declined`
- 入（side='in'）：`stored`；冲突/重复/拒收只进 `log`（`repeat`／`conflict`／`denied`／`accept`）
- 撤回：`revoke` 删 `allowed` 行；四段式（意愿、停止尝试、撤销访问、请求清理）里的后三段尚未建模。**【待架构／下一版】**

**待补**：迁移导出（JSON Lines）字段表；`attempt` 计数目前靠 `log` 里 `attempt-body` 行计数（测试如此断言）。

---

## 6 适配器契约

第一版只实现一个传输适配器：`tls-ws-direct`（本规格第 2 节）。接口按下面收口，后续 iroh／libp2p／邮件各自实现同一形状。**【新定】**

```python
class TransportAdapter(Protocol):
    name: str                      # "tls-ws-direct"
    def capabilities(self) -> dict # {"server": bool, "client": bool, "networks": ["loopback","private4"], "max_bytes": 1048576}
    async def listen(self, host, port, *, on_exchange) -> None
    async def connect(self, host, port, *, key=None) -> None
```

能力便签只是声明；当前授权与实际结果得另查。

---

## 7 命令与宿主接口

0.2 命令：`init [--days N]`、`pair`、`show`、`log`、`text`、`file`、`allow`、`revoke`、`export`、`listen`、`connect`。**沿用 0.2**

宿主接口（尚未实现，架构文档的草案）：`inbox.list`、`message.read`、`file.describe`、`file.fetch`、`digest.request`、`reply.draft`／`send.commit`、`delivery.inspect`、`work.stop`。首版接进 Hermes 时先给只读的前四个。

---

## 8 双机验收规程（Windows 优先）

**准备**
1. 两台 Windows 机，各自 `init`，记录指纹；走 `E:\...` 本地目录，不放同步盘。
2. 断公网：禁用外网网卡／防火墙默认拒绝出站，仅留私有网段或直连线。记录断开方式。
3. 另备工具记录外联：`netstat -ano` 快照、防火墙日志或 Wireshark 过滤。

**步骤**
1. 交换 `public.pem` 与指纹（当面或已知渠道）→ 互相 `pair`。
2. A `listen <私有IP> <端口>`，B `connect`，发一条文字。核对 A `show` 有 `in`、B 状态 `peer-stored`。
3. 反向再来一次（换监听者）。
4. 发一件小文件：`file` → `allow` → `connect` → `export` → 字节比对。
5. 换地址：A 换端口后再连，旧地址应失败，新地址成功。
6. 拒绝一次：不 `allow`，确认对端 `declined` 且零字节载荷。
7. 换监听方向、停一个角色重启再接入（对应 0.2 第 5–6 项）。
8. 全程抓外联目标：应只有对端私有地址与端口，没有 DNS、没有外网 IP。

**通过判据**
- 两端状态与 0.2 的 12 项一致（文字、双向、文件、拒绝、恢复、同号异文、摘要不符、字段校验、pin 变更）。
- 外联目标集合 ⊆ {对端私有地址:端口}；出现任何未列入的地址即失败。
- 记录表：时间、监听地址、对端地址、外联目标、字节数、结果，一行一次。

---

## 9 未决（需架构）

1. 凭据：继续 X.509 P-256 短期证书＋指纹 pin，还是转长期密钥（Ed25519）＋可轮换凭据。
2. 协议字段：`decline` 原因码、`end` 是否入 v1、`receipt` 多阶段。
3. 第一版是否做「一段关系多凭据、多入口」；预算做到哪一档（每关系／每对象／全局）。
4. 稳定协议要不要对外发 v1，还是继续 lab 编号。
