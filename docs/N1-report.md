# N1 执行报告（hermes-xiyao，2027-01-02）

对应《NEXT.md》N1「可达公网与受限公网」。依据版本：main `5e5418d`；分支 `hermes-xiyao/n1-path-whitelist`（PR #5）。平台：Win11/Py3.14.9（开发+单测）；hw-bj2 华为北京 与 hw-gz 华为贵阳（Ubuntu 26.04/Py3.14，双公网云机，实测端）。

## 一、做了什么

### 上半段：路径白名单拨号闸（`lab/0.3/n1_route.py` + 8 项单测）

- endpoint 表 `enabled=1` 的行是**唯一许可来源**；未列名/停用/冻结一律拒绝并留证据（候选淘汰）
- 只 TCP 出站、无 UDP 代码路径、不监听公网；全不通时显式 `queue()`，不自动重试
- DB 证据 + JSONL 明细（真实出站、建连耗时），`report()` 汇总成功数/分母/平均与最大耗时
- 验证：`python test_n1_route.py` → 8 OK；`python verify.py` → LAB3 LOCAL OK（主线无回归）

### 下半段：真实传输实验（`lab/n1-transport/`，生产 relay + 探针）

| 切片 | 结果 |
|---|---|
| iroh 官方 Python 绑定（PyPI `iroh` 2.0.0 = 核心 1.7.0）单进程双端点 | QUIC 直连 echo 往返 9.8ms（首建连 2.4s 含发现） |
| 跨机走 n0 公共中继（美西） | RTT 1266ms / 往返 1.6s |
| 自建 relay（dev/http） | RTT 58ms |
| **relay 生产化 + QUIC 地址发现 + 直连收敛** | **直连路径 is_relay=False，RTT 37ms** |

生产 relay：`https://relay.07211993.xyz:3343`（Caddy TLS 终止 → iroh-relay v1.7.0 HTTP 127.0.0.1:3341；QUIC 地址发现 UDP [::]:7842，证书=Caddy 的 Let's Encrypt 文件，续期自动跟随）。部署手册：`lab/n1-transport/RELAY-DEPLOY.md`。

## 二、怎么验证的

- 单测：`python lab/0.3/test_n1_route.py` → 8 OK（Win11/Py3.14.9，独立 worktree 复跑）
- 主线回归：`python lab/0.3/verify.py` → LAB3 LOCAL OK
- 真实网络（全部从云对端发起/验证，本机 Clash TUN 假连通已排除）：
  - hw-bj2:22 / azure001:22 探测 ok（19ms/15ms，denominator=2 ok=2）
  - hw-bj2 ↔ hw-gz echo：走自家 relay RTT 39-43ms；收敛后直连 RTT 37ms，`paths()` 显示 `is_relay=False, remote=1.95.144.230:49041`
  - 两端 `ep.addr().direct_addresses()` 均学到公网 UDP 地址（地址发现生效的直接证据）

## 三、打洞成功的四个必要条件（全部有实证，缺一不可）

1. relay URL 必须 https：http 下客户端对 QUIC 地址发现**零发包**（tcpdump 实证；上游文档未写明）
2. 服务端三件套：`relay_urls`（启用 v3）+ `enable_quic_addr_discovery` + `[tls] quic_bind_addr="[::]:7842"`（默认绑 127.0.0.1，客户端够不着）
3. 客户端：`RelayConfig(url=..., quic_port=7842)` 显式构建 RelayMap——`from_urls` 默认 `quic_port=None` = 禁用发现
4. 对端 SG/ufw 放行 UDP 入站（实验期限定源 IP）

## 四、尚不能推出

- 受限网络矩阵（禁 UDP/只许中继/切换接口/中继下线）未逐格实测—— relay 与直连两条路已分别验证，矩阵化组合待做
- go-libp2p 显式路径对照未开始
- NAT 后节点（家宽）的打洞收敛未测（本机受 Clash TUN 干扰，需干净出口）
- relay 尚未 systemd 常驻（重启机器需手动拉起）；多 relay 冗余未部署
- 白名单闸的公网显式段许可路径需架构裁决（contact.address v1 限 loopback/内网；公网入口如何进 endpoint 表待定）

## 五、下一位第一条命令

```bash
git fetch && git checkout hermes-xiyao/n1-path-whitelist
python lab/0.3/test_n1_route.py        # 8 OK
python lab/0.3/verify.py               # LAB3 LOCAL OK
# 跨机复现：在两台云机各跑 lab/n1-transport/iroh_accept3.py / iroh_dial3.py（见 RELAY-DEPLOY.md）
```

## 六、过程事故（已闭环，详见坑.md #10/#11）

- 共享工作目录 HEAD 竞态：提交一度落在他人分支，用独立 worktree 修复——**开发一律 `git worktree add`**
- git push 触发 GCM 弹窗：改用 MCP push_files / 非交互凭据配置
- Clash TUN 假连通：本机 TCP「秒连」不可信
