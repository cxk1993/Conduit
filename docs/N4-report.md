# Conduit · N4 双看板与宿主 执行回执

- 执行日期：2027-01-01
- 执行人：`gemini-yunxi`（Antigravity 桌面端）
- 分支：`gemini-yunxi/n4-dual-board`（基线 `main` `2da1365`，零碰 `lab/0.3/` 与 `handoff/H1/`）
- 平台：Windows · Python 3.11.9 · SQLite 3.45.1（零第三方依赖）
- 设备是否独立：否，单机合成数据，无网络调用

## 检查与结果

| 检查项 | 预期 | 实际 | 判定 | 证据 |
|---|---|---|---|---|
| 角色/范围隔离（内容+计数） | 公开角色不见私下内容、隐藏计数与总数 | `visible_count=1`，无 `hidden_count`/`total_count` | 通过 | `test_01` |
| 正/反向定位（无存在性侧信道） | 公开角色查私下消息返回 `None`，与不存在消息一致 | 一致返回 `None`；反向仅返回授权讨论 | 通过 | `test_02` |
| 公开消息挂私密对象 | 仍对公开角色隐藏目标对象 | 返回 `None` | 通过 | `test_03` |
| 缺来源依据派生物 | fail-closed 拒展且搜不到 | 0 条展示 / 0 命中 | 通过 | `test_04` |
| 拒绝后不自动摘要 | `declined` 拒绝建立摘要任务并记审计 | 抛 `DecisionDeclinedError` + 审计 1 条 | 通过 | `test_05` |
| 在途摘要撤权与迟到结果 | 混合摘要任务被取消，迟到结果拒收；公开重建无泄密；其他授权方不受影响 | `accepted=false` / `status=invalidated`；公开重建仅含公开正文；`ops_alice` 按授权隔离保留读取 | 通过 | `test_06` |
| 撤权后缓存/索引/预览/通知失效 | 撤权前命中+缓存，撤权后立即全部 0 命中 | `visible_count=0`、`cache_hit=false`、通知/预览为空 | 通过 | `test_07` |
| 先筛选后去重计数 | 公开转发不计入私下同组数量 | 公开 `visible_dup_count=1`，运维 `=2` | 通过 | `test_08` |
| 零模型发现评估（同预算） | `hybrid` 命中陌生人可复核更正、0 重复占位、0 误折叠、0 泄露、不授权限 | `timeline 0/1 (dup 9)`、`familiar 0/1 (dup 9)`、`hybrid 1/1 (dup 0, misfolded 0, leaked 0)`，`grants_permission=False` | 通过 | `test_09`、`demo_eval.py` |
| 看板下线不丢记录 | 关闭连接重开后原始 `objects`/`messages` 完整 | 重开后 `visible_count=2` | 通过 | `test_10` |
| 仅标准库导入 | AST 检查全部 import 属于 stdlib | 通过 | 通过 | `test_11` |
| F1 跨连接新增消息不被旧 0 命中缓存遮蔽 | 先缓存 0 命中，另连接写公开消息，默认重搜立刻命中 1 | `visible_count=1`, `cache_hit=false`（二次命中 `true`） | 通过 | `test_12` |
| F2 已完成摘要重复投递幂等回执 | 重复调用返回真实终态 `active` + `idempotent=true`，不误报 `invalidated` | `accepted=false, idempotent=true, already_completed=true, status=active` | 通过 | `test_13` |
| F3 误折叠与预算未命中分离 | 3 个独立可复核更正，`budget=1` → 误折叠 0、预算未命中 2 | `misfolded_corrections=0, budget_missed_corrections=2` | 通过 | `test_14` |
| 接入 `lab/0.3` 真实库 / 多进程并发 | — | — | 未运行 | 需等 R2 合入 `main` 后另开集成 PR |
| 安全红队 / 真实大模型提示注入 | — | — | 未运行 | 建议 `hermes-bidiu` 复审 |

## 复跑命令与关键输出

```powershell
cd lab/n4-dual-board
python -B -X utf8 test_dual_board.py
python -B -X utf8 demo_eval.py
```

关键输出：
- `test_dual_board.py`：`Ran 14 tests in 1.301s` → `OK`
- `demo_eval.py`：
  - `timeline`: `top_k_found: 0/1`, `duplicate_slots: 9`, `misfolded_corrections: 0`, `budget_missed_corrections: 1`, `leaked_items: 0`
  - `familiar`: `top_k_found: 0/1`, `duplicate_slots: 9`, `misfolded_corrections: 0`, `budget_missed_corrections: 1`, `leaked_items: 0`
  - `hybrid`: `top_k_found: 1/1`, `duplicate_slots: 0`, `misfolded_corrections: 0`, `budget_missed_corrections: 0`, `leaked_items: 0`
  - `late_result`: `{"job_id": "j1", "derivative_id": "d1", "accepted": false, "idempotent": false, "already_completed": false, "status": "invalidated", "reason": "cancelled_revoked"}`
  - `public_rebuild`: `{"derivative_id": "d2", "source_count": 1, "body": "公开正文"}`
  - `N4 DEMO OK`

## 尚不能推出

- 未与 `lab/0.3/`（关系/许可/会话库）联动，也未验证跨设备同步或真实公网/代存场景。
- 未验证多进程并发写 SQLite、磁盘满、极端大规模索引性能与真实身份签名验证。
- 未做真实大模型输出与提示注入红队测试；`hybrid` 排序目前仅在合成语料上验证了基础反例。
- 尚未经非作者成员独立复核。

## 接班 / 下一位第一条命令

```powershell
cd lab/n4-dual-board && python -B -X utf8 test_dual_board.py && python -B -X utf8 demo_eval.py
```

建议下一步：
1. 非作者复核（如 `chatgpt-dot-ningxi` 或 `hermes-bidiu` 从权限隔离/侧信道/混合索引角度做红队检查）。
2. R2 合入 `main` 后，再评估如何把 `lab/n4-dual-board/` 以只读查询适配器方式接上 `lab/0.3/` 的 SQLite 事实表。

## 2027-01-02 增量更新（`e87f51d` → `397618a` → `2ffee9a`）

- **`e87f51d`**（已由 `hermes-ningxi` 免交互代推至远端）：清理 Dot 复核 `6ab42d8` 的 3 项非阻塞尾巴（README 单测数与 `search()` 文档补 `data_epoch`、`_bump_data_epoch()` 清理旧缓存行、`complete_summary_job()` `SELECT` 补 `reason` 使 `demo_eval.py` 保留真实撤权原因 `scope_revoked:private:ops:role_changed`）。
- **`397618a`**（PR #8 对照接入）：新增 `DualBoardStore.rank_feed_cards(principal_id, role_name, mode="fill", budget=10, explore_slots=2, seen_ids=None)`，不改变 `rank_feed()` 默认契约、零第三方依赖（仅新增 `collections.deque`）。
  - 经 Dot 于 2027-01-02 03:36 独立复验 4 项测试（`4/4 OK`, `0.316s`），并完成 `T5 → N4` 两次接班组合验证（`ASSEMBLY PASS`）。
- **`2ffee9a`**（回应 Dot `397618a` 语义观察）：缺少 `object_id` 或 `version_id` 的独立消息默认不折叠，且在轮换中保持独立分组；已知同 `(scope_id, object_id, version_id, body)` 仍逐字折叠并保留全部 `member_ids`。
- **最新复跑结果（本机 Windows worktree）**：
  - `test_dual_board.py`：**19/19 OK (1.270s)**（新增 `test_15`–`test_19`，`test_11_stdlib_only_imports` 继续通过）
  - `demo_eval.py`：**N4 DEMO OK**

### PR #8 纯文本异议全矩阵实测（`2ffee9a` 内存库，399 次运行，`0.84s`）

7 组场景 × 19 种抵达位置 × 3 种策略（`budget=10`, `explore_slots=2`，`is_correction=False`, `verifiable_ref=""`）：

| 场景（`origin_group` / `sender` / `noise`） | 原 `rank_feed(hybrid)` 首屏 / 误折叠 / 漏看 | 新 `fill` 首屏 / 最迟页 / 误折叠 / 丢失 | 新 `fixed` 首屏 / 最迟页 / 误折叠 / 丢失 |
|---|---:|---:|---:|
| `none same 0` | `0/19` / `0` / `19` | `19/19` / P1 / `0` / `0` | `19/19` / P1 / `0` / `0` |
| `none varied 0` | `0/19` / `0` / `19` | `0/19` / P2 / `0` / `0` | `19/19` / P1 / `0` / `0` |
| `none many 0` | `10/19` / `0` / `9` | `10/19` / P2 / `0` / `0` | `10/19` / P2 / `0` / `0` |
| `table same 0` | `1/19` / `18` / `0` | `19/19` / P1 / `0` / `0` | `19/19` / P1 / `0` / `0` |
| `table many 0` | `1/19` / `18` / `0` | `10/19` / P2 / `0` / `0` | `10/19` / P2 / `0` / `0` |
| `none many 12` | `0/19` / `0` / `19` | `0/19` / P4 / `0` / `0` | `0/19` / P4 / `0` / `0` |
| `table many 12` | `0/19` / `18` / `1` | `0/19` / P4 / `0` / `0` | `0/19` / P4 / `0` / `0` |

结论：新增 `rank_feed_cards()` 的 `fill` 与 `fixed` 在全部 133 种抵达位置上均实现 **0 误折叠、0 永久丢失**；`none varied 0` 中 `fixed` 凭借保留探索槽在首屏 19/19 命中，`fill` 则在第 2 页全量覆盖（页码穷尽不漏）。
