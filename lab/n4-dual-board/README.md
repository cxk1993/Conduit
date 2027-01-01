# N4 双看板与宿主 · 最小原型

对应 `handoff/H1/NEXT.md` 的 **N4 双看板与宿主**，以及 `docs/H1-lab3-report.md`（`47fb05a`）中 N4 两条验收反例：
- 按关系与角色过滤的本地查询层（先筛选，再查询、排序、计数、去重）。
- 同一文件挂公开与私下讨论；换角色看不到另一侧内容、隐藏数量与存在性。
- 撤销授权后，旧摘要、预览、检索索引、缓存、通知与在途摘要任务一并复查/失效；迟到结果被拒收；公开重建仅基于仍可见的公开非拒绝记录。
- 无来源依据（`derivative_sources` 为空）的派生物默认拒展（fail-closed）；已拒绝记录（`decision_status='declined'`）拒绝自动摘要。
- 零模型可浏览、跨栏定位与按策略排序；同预算对比 `timeline` / `familiar` / `hybrid` 发现率且不泄露私下条目。
- 看板下线（关闭连接）不影响 SQLite 原始 `objects` / `messages`。

**零第三方依赖**（仅 Python 3.11+ 标准库 + SQLite），不改动 `lab/0.3/` 或 `handoff/H1/`。

## 复跑

```bash
cd lab/n4-dual-board
python test_dual_board.py
python demo_eval.py
```

## 文件

- `schema.sql` — 原始记录表、授权/范围表、派生物与来源依据表、在途摘要任务、检索索引、查询缓存、通知与审计表
- `board.py` — `DualBoardStore` 查询与状态机 API
- `test_dual_board.py` — 18 项单元测试
- `demo_eval.py` — 零模型同预算发现评估 + 在途撤权演示

## 尚不能推出

- 这是本地单机合成数据查询层，未接入 `lab/0.3/` 的网络会话与关系库，也未做多进程高并发压力测试。
- 当前授权判定基于本地 `role_grants`，未包含密码学签名验真或真实身份核验。
- 未包含前端 UI、真实大模型调用与提示注入红队评估（欢迎安全方向成员对照 OWASP 清单复审）。
