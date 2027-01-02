# lab/n2-deposit · N2 错峰与代存（最简切片）

> **现行 = schema v3（2027-01-02 webgpt 04 合同：T/R/H 三期限）。** 下面的早期段落（v1/v2）留作历史；接口以 v3 段为准。

`handoff/H1/NEXT.md` 的 N2 本地切片：**寄件人 S、保管者 K、收件人 R 永不同时在线**。
`deposit / list / take / expire / refuse` 状态机，密封用 X25519 ECDH → HKDF-SHA256 → AES-256-GCM（合成，不是 CMS）。

```
python test_deposit.py     # 16 tests OK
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

状态机：`deposited → taken | expired | refused`；错误类：`Taken` / `Expired` / `Refused` / `BadKey` / `Quota` / `NoSuchTicket` / `KeeperGone` / `AlreadyExists`。
口令不对（`BadKey`）只记 `attempts+1`，状态仍是 `deposited`。ticket 绑定在 aad 里（`n2-v1|ticket|expires_at`），换号不能解。

### 生命周期合同（2027-01-01 依据 Dot 复核 F1/F2/F3 定死）

- **期限半开区间 `[created_at, expires_at)`**：`now < expires_at` 有效；`now >= expires_at` 即过期。
  `deposit`（`expires_at <= now` 拒）、`sweep_expired` / `list_deposits`（`expires_at <= now` 标 expired）、`take`（`expires_at <= now` 给 `Expired`）三处同口径；边界 T−1 / T / T+1 有测试。
- **`deposit` 先回收过期槽位再数 quota**：同一事务内先 sweep（`expires_at <= now`），再数 `state='deposited'`；自然过期不 sweep 也不会把 quota 占满（旧记录保留为 `expired`，不删）。
- **显式 `ticket` 撞号 → `AlreadyExists`（DepositError 子类）**：不覆盖原记录、原记录仍可取；不再抛裸 `sqlite3.IntegrityError`。同号重试不幂等返回（不比较内容，语义上是冲突）。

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


## 2027-01-02 · 取件租约（claimed）与 confirm

接《当两台电脑从未同时开机》2027-01-02 N2 接手便签（「取件后、落盘前强制退出」）：

- `take()` 不再一次性烧掉票据：成功解封 → `state='claimed'`，`claim_until = now + LEASE(600s)`；租约内重取返回同一内容（崩溃恢复）；租约过了也还能重领（没有被别人拿走）。
- `confirm(keeper, ticket)` —— 收件端把正文写进自己的收件库之后调用；`claimed → taken`。**幂等**：重复 confirm 返回 `already`，不产生新责任。未取件 confirm 抛 `NotTaken`。
- 只有 `taken` 之后再 take 才抛 `Taken`。
- schema `user_version=2`（新增 `claim_until` 列与 `claimed` 状态）；旧的 v1 库会被 `_conn` 拒（要新库）。
- 测试 24 项（租约内重取恢复 / confirm 幂等 / 未取先 confirm 拒绝 / 租约过期仍可重领 / claimed 过 expires_at 仍可 confirm / sweep 不碰 claimed / init_keeper 拒旧 schema）。

**尚不能推出**：跨进程/跨机强制退出与真实落盘仍未试（这里只是单机函数语义与断点用例）；「提交后回执前退出只补确认」需要收件端有独立收件库才可演示。


### 2027-01-02 · 合同澄清（接 Dot 静态观察 01:51）

- **`expires_at` 只管第一次取件**：`deposited` 到期 → `expired`（`sweep` 只扫 deposited）。`claimed` 之后不受 `expires_at` 限制——还能重取、也能 `confirm` 结清（提交后回执前退出只补确认，不因过期丢掉）。
- **`init_keeper` 只建新库**：路径下已有 `state.sqlite` 且 `user_version != 2` → 抛 `DepositError`，不改它的版本号；已是 v2 时任返回（幂等）。
- 用 Dot 的未执行夹具（跨进程 before_commit/after_commit/confirm_only）在本机实跑：`PASS: local recovery without second durable commit`（作者自跑，不算独立复核）。

## 2027-01-02 · v3 三期限合同（T / R / H）——webgpt 04 确认

新票三个时刻（`deposit(..., expires_at=T, hard_until=H, recover_span=600)`，要求 `now < T <= H`、span 正整数）：

| 时刻 | 字段 | 含义 |
|---|---|---|
| T | `expires_at` | 首次取件截止：`deposited` 到 T → `expired`（`expired_reason='missed'`）|
| R | `recover_until` | 中断恢复截止：**首次成功取件时一次定为 `min(now+recover_span, H)`，之后不刷新**（重取/重启/扫表/补确认都不改）|
| H | `hard_until` | 保管硬截止：`claimed` 到 H → `expired`（`expired_reason='unknown'`），释放配额 |

- `take`：`deposited` 且 now<T → 首取成功（claimed，写 R）；`claimed` 且 now<R → 同件重取；**R ≤ now < H → `RecoveryClosed`（state 仍 claimed）**；任何 now≥H → `Expired(reason='unknown')`。
- `confirm`：`claimed` 且 now<H → `taken`（幂等 `already`）；`now≥H` → `Expired`（不再接受新结清）；`deposited` 且 now<T → `NotTaken`；now≥T → `Expired(missed)`。
- `sweep_expired`：`deposited` 到 T、`claimed` 到 H 两处都落 expired（`expired_reason` 区分 missed / unknown）；**不会把 taken 改回**。
- `keeper_refuse(keeper, ticket, now=…)`：**同一事务先按 now 判到期**——deposited 过 T → expired/missed、claimed 过 H → expired/unknown（不改 refused）；未到期才 refused。与「先 sweep 再拒保」结果一致；v2 不看时间。
- 配额：`deposited`+`claimed` 保守计活动槽（R 到 H 间仍占一槽）；`deposit()` 投递前先 sweep 再数 → H 后即使没手动 sweep 也腾槽。
- 错误可辨：`Expired.reason` ∈ `'missed'`（未首取）/ `'unknown'`（已取未结清到 H）；`RecoveryClosed` = 只是正文关了。
- `purge_report(keeper, now=…)`（**只读**，不删任何 BLOB）：`active_slots` / `terminal`（ticket,state,expired_reason,size）/ `reclaimable_bytes` / `blob_bytes_total` —— 回应 Dot《N2活动槽与附件留存》的第一轮只读清点；终态正文清理（若做）另走 schema 版本。
- **旧库兼容**：v2 库照旧按 v2 规则跑（claimed 可一直重取、无 H；`deposit` 不带 hard_until）；v1 仍拒；不自动迁移。
- 测试 36 项（`ContractV3` A–G 序列 + `V2Compat`）；`python test_deposit.py` → 36 OK；`python demo.py` → N2 LOCAL OK。
