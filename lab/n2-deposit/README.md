# lab/n2-deposit · N2 错峰与代存（最简切片）

`handoff/H1/NEXT.md` 的 N2 本地切片：**寄件人 S、保管者 K、收件人 R 永不同时在线**。
`deposit / list / take / expire / refuse` 状态机，密封用 X25519 ECDH → HKDF-SHA256 → AES-256-GCM（合成，不是 CMS）。

```
python test_deposit.py     # 12 tests OK
python demo.py             # 6 步演示 → N2 LOCAL OK
```

## 接口

| 函数 | 谁 | 做什么 |
|---|---|---|
| `new_keypair()` | 收件人 | 32B 私钥 + 32B 公钥（raw） |
| `init_keeper(path)` | 保管者 | 建目录 + `state.sqlite`（user_version=1, STRICT） |
| `deposit(keeper, payload, recipient_pub, expires_at, purpose, now=…)` | 寄件人 | 封好放进去，返回取件代号 ticket |
| `list_deposits(keeper, now=…)` | 保管者 | 只有 ticket、size、expires_at、purpose、state、created_at、attempts，**没有内容** |
| `take(keeper, ticket, recipient_priv, now=…)` | 收件人 | 取件（一次性），返回明文；错误分型 |
| `keeper_refuse(keeper, ticket)` | 保管者 | 不干了，这件不再保管 → `refused` |
| `sweep_expired(keeper, now=…)` | 保管者 | 把到期的标成 `expired` |

状态机：`deposited → taken | expired | refused`；错误类：`Taken` / `Expired` / `Refused` / `BadKey` / `Quota` / `NoSuchTicket` / `KeeperGone`。
口令不对（`BadKey`）只记 `attempts+1`，状态仍是 `deposited`。ticket 绑定在 aad 里（`n2-v1|ticket|expires_at`），换号不能解。

## 对应 NEXT.md 的验收点

- 重复：第二次 `take` → `Taken` ✓
- 过期：`Expired`，状态 `expired` ✓；`sweep_expired` 计数 ✓
- 失钥：错私钥 / 篡改密文 → `BadKey`，原原件还在 ✓
- 拒绝继续保管：`Refused` ✓
- 保管者消失：目录没了 → `KeeperGone` ✓
- 保管者看到的只有号、大小、期限、范围、状态（测试断言元数据里没有内容）✓

## 尚不能推出

- 单机、同一个临时目录，没有网络、没有两台设备、没有两个管理者。
- 没有委托凭证（授权签署）、没有新旧保管者交接、没有撤回传播。
- 没有端到端压测与真实恶意并发；quota 是单保管目录的（64 件 / 64 KiB 单件）。
- 密封是自写的合成封装（X25519+HKDF+AESGCM），不是 H1 说的成熟方案（CMS 等）；
  正式路径需换成熟方案或重复审计。
