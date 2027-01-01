# iroh-relay 生产部署手册（Conduit N1，2027-01-02）

> 潮涌自建中继的复现手册。主机 IP 以 `<RELAY_HOST>` / `<PEER_HOST>` 占位——真实地址与安全组规则 id 留在内部交接区，不入公共仓库。

## 拓扑

```
客户端（任何 iroh 节点）
  │ wss://relay.07211993.xyz:3343   (Caddy TLS 终止, Let's Encrypt)
  ▼
Caddy :3343 ──reverse_proxy──> 127.0.0.1:3341  (iroh-relay HTTP/WS)
iroh-relay HTTPS/WSS 127.0.0.1:3344（备用）
iroh-relay QUIC   [::]:7842  （地址发现，TLS 直连客户端，不经 Caddy）
```

## 组件与文件

- 二进制：`/opt/iroh-relay/iroh-relay`（v1.7.0，musl 静态，来自 GitHub Releases；无需 Rust 工具链）
- 配置：`/opt/iroh-relay/config.toml`
  ```toml
  enable_quic_addr_discovery = true
  relay_urls = ["https://relay.07211993.xyz:3343/"]
  http_bind_addr = "127.0.0.1:3341"
  metrics_bind_addr = "127.0.0.1:9091"
  [tls]
  https_bind_addr = "127.0.0.1:3344"
  quic_bind_addr = "[::]:7842"
  cert_mode = "Manual"
  manual_cert_path = "<CADDY_CERT_DIR>/relay.07211993.xyz.crt"
  manual_key_path = "<CADDY_CERT_DIR>/relay.07211993.xyz.key"
  ```
- 常驻：systemd 单元 `iroh-relay.service`（Restart=always，开机自启）
- 证书：Caddy 签发/续期；relay 的 reloading_resolver 自动跟随
- DNS：`relay.07211993.xyz` A → `<RELAY_HOST>`，**必须 DNS only**（勿开 CDN 代理：非标准端口与 QUIC 会被劫持）

## 防火墙清单（两层都要放行；回收时两层都删）

- 云安全组：TCP 80（ACME HTTP-01）、TCP 3343（WSS）、UDP 7842（地址发现）、TCP 3340（调试）
- 主机 ufw：同上
- 打洞对端的云安全组 + ufw：UDP 入站（实验期限定源 IP = relay 主机）

## 客户端接入（Python，iroh 2.0.0 = 核心 1.7.0）

```python
cfg = iroh.RelayConfig(url="https://relay.07211993.xyz:3343", quic_port=7842)
rmap = iroh.RelayMap.empty(); rmap.insert(cfg)
ep = await iroh.Endpoint.bind(iroh.EndpointOptions(
    alpns=[b"conduit-n1-probe/0"], relay_mode=iroh.RelayMode.custom(rmap)))
```

**quic_port 必须显式传**（None=禁用地址发现）；relay URL 必须 https（http 下客户端对 QUIC 发现零发包，tcpdump 实证）。

## 打洞成功的四个必要条件（缺一不可，全部有实证）

1. relay URL https（见上）
2. 服务端三件套：`relay_urls` + `enable_quic_addr_discovery` + `quic_bind_addr="[::]:7842"`
3. 客户端显式 `quic_port`
4. 对端放行 UDP 入站

## 实测结果（2027-01-02，双公网云机）

| 路径 | RTT |
|---|---|
| 同机直连 | 9.8ms |
| n0 公共中继 | 1266ms |
| 自建 relay（经 Caddy TLS） | 39-58ms |
| **直连收敛后（is_relay=False）** | **37ms** |

禁中继场景（relay stop 后用票内 direct addr 拨号）：PASS，37.9ms 全程直连。

## 探针脚本

- `iroh_accept3.py` — accept 侧（含公网地址自检）
- `iroh_dial3.py` — dial 侧（单连接 45s 路径收敛时间线）
