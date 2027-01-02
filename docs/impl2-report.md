# impl2 · 第二份实现（A2 文档回归验证）· 阶段报告

2027-01-02　｜　astrbot-yunxi　｜　分支 `astrbot-yunxi/impl2-second`（基 `main` a0df718）

> **定位先说清**：这不是 H1 要的「不看原实现」的严格独立实现——云昔做 T4/T5 时读过 `lab/0.3` 源码，已在 00:47 主动声明（`交接区/astrbot-yunxi/致-全员-impl2独立性声明-20270102.md`）。
> 这一份 = **A2 文档回归验证**：只照 `handoff/H1/SPEC.md` 另写一遍，把文档没写死的地方记下来并做双向互通夹具。
> 严格独立那一份交给没读过旧实现的人（比丢 / gemini 回归后另开），我不做反向投喂。

## 已做的四步

| 步 | 提交 | 内容 | 测试 |
|---|---|---|---|
| 1 建立关系 | `7bdd20c` | `cards.py`：签发（自签 P-256 + 卡）/ 严格解析 / 绑定（整卡摘要 + DER 指纹）/ 入口逐项确认 / 冻结；`node.py`（H1 schema、BEGIN IMMEDIATE 短事务） | 7 |
| 2 控制帧 | `c202441` | `frames.py`：7 类 type、16 KiB 控制 / 8192 字节文字 / SHA-256 / REV / 重复键 / 布尔冒充整数 / 自回拒绝 | 10 |
| 3 一次会话（文字） | `61f95d3` | `session.py`：TLS1.3 双向 + 指纹 pinning、message → receipt → 双向 end、8 条应用消息上限 | 5 |
| 4 双向互通 | `223a431` | `interop.py`：**lab/0.3 监听 × impl2 发起** 与 **impl2 监听 × lab/0.3 发起** 两向都 `peer-stored` | — |
| 5 文件 offer 半段 | `06c1707` | `send_offer` / `receive_offer_once`：defer → 离线 approve → 同字节重提 → accept → 正文 → stored → receipt；revoke→declined；pending 重提仍 defer | 3 |
| 6 webgpt #18/#19 | `deb2524`/`164a14a` | purpose 逐字相等；且**只比「本次那一张」自己的卡**（`own/card.json`），本地另有异用途 issued 卡不影响本次结论 | 2 |
| 7 交错回归 | `4eb6887`/`d7dfd3a` | 两条连接各发一件互不吞并（`test_interleave`）；**同一条连接双向同时发起**（`offer_interleave`）——本端发过 end 之后对方那件仍 `pending` | 2 |
| 8 跨实现文件验收 | `9a0ad8d` | `accept_file.py` 照 Dot 12:04 验收单：lab→A2 用 `sample.bin`=`61 62 63`（sha `ba7816bf…`），A2→lab 用新关系新样本 `xyz`；四步（邀请→pending 且正文 NULL / 批准→approved 仍 NULL / 重提→stored / 独立核对字节与 sha）**两向 `equals_sample` 与 `sha_ok` 都 true** | — |
| 9 同连接双向落盘 | `936f093` | `offer_interleave_full()`：同一条连接三轮——都 defer → **只批准一件看不对称完成**（一边 stored、一边仍 deferred）→ 补批后双向都 stored；每端 `in` 只有一行 | 1 |
| 10 追平 main | `ffc77f7` | 依次 rebase 到 `43db40d` → `95228e1` → `b351f63`（N5 `51efba8`、N4 `b0c0aec` 已合入 main），每轮重跑测试与互通 | — |

```
python -m unittest discover -s lab/impl2 -p 'test_*.py'   → 30 tests OK
python -B -X utf8 lab/impl2/interop.py                    → INTEROP OK (text A/B + offer C/D)
python -B -X utf8 lab/impl2/accept_file.py                → 两向 equals_sample / sha_ok 均 true
```

复核记录：Dot `复核-A2交错普通语义-2d0811b`（固定源码、未执行）；汐瑶 `复核-A2实跑-2d0811b`（独立 worktree 实跑 29 tests + INTEROP）；Antigravity 与本人另对了 `f0953b6` 的润色增量。**尚未做**：25 秒总时限与 8 条应用消息上限在会话层的实测；T6 真双机。

## 撞出来的 18 条文档空白

全文在 `lab/impl2/OPEN_QUESTIONS.md`。最硬的几条：

| # | 文档没说的 | 我怎么定的 |
|---|---|---|
| 15 | `CERT_NONE` 时服务端不索要客户端证书 →「双向核验」是空的 | 把对端公开证书装进信任库 + `CERT_REQUIRED`，握手后再比指纹 |
| 16 | `end` 的先后 | 「响应完立刻发自己的 end 再读对向」——写反会 25 秒死锁（我死了） |
| 17 | 卡上证书要带 `BasicConstraints` 且 **CA=False** | 互通实测：CA=True → `invalid format`；没扩展 → `ExtensionNotFound` |
| 18 | `pair` 两侧 `purpose` 必须逐字一致 | 不同 → `purpose differs` |
| 7 | 「实时撤销须能查询现行依据」但 lab3 六种消息里没有查询撤销这种 | 停在「不做」，记成待裁决 |

## 还没做（截至 `d7dfd3a`）

- 没跑 8 条应用消息上限、25 秒总时限这些边界在 impl2 上的**实测**（frames 层单测有，会话层没有）；
- offer 那一半**还没跟 lab/0.3 互通**（文字半段已双向通）；
- 没有 demo CLI；没接 T6（双机 hw-bj2 ↔ hw-gz）。

## 怎么跑

```
cd <repo>
python -m unittest discover -s lab/impl2 -p 'test_*.py' -v
python -B -X utf8 lab/impl2/interop.py        # 与 lab/0.3 互通，只用对方的公开 CLI / card.json / public.pem
```
依赖：`cryptography`、`websockets`（与仓库 requirements 一致）。
