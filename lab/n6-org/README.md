# lab/n6-org · 组织与冲突（最简切片）

`handoff/H1/NEXT.md` N6 的本地切片：**只为确实排他的工作声明范围、任期、代理权限；
唯一占用由有权资源端在同一事务里判。两份真实而冲突的声明相遇 → 只冻该时段，其他照常。**

```
python test_org.py     # 12 tests OK
python demo.py         # 8 步演示 → N6 LOCAL OK
```

## 合同

- `org`：`active` / `dissolved`
- `representative`：有 `term_until`；到期后其发出的代理一起失效
- `delegation`：`scope` 为 `*` 或 `slot:<slot>`，有 `until`；到期即无授权（`NoAuthority`）
- `slot`：`free` → `held` ｜`free`→`held` 后另一组织来要 →`contested`
- `claim`：`granted` / `contested` / `rejected`
- `conflict`：`open` → `resolved`
- 冲突处理：`resolve(slot, winner, rule=…)` 必须给非空 `rule`；无规则抛 `NoConflict`，时段保持 `contested`
- 普通交流 `say/inbox` 与组织状态无关（解散、冲突都不影响）

## 对应 NEXT.md 的验收点

| NEXT 要求 | 这里 |
|---|---|
| 同一时段两份矛盾声明相遇，相关执行暂停 | 第二份 → `conflict`，slot `contested`，谁也没得手 ✓ |
| 其他通信继续 | 另一时段可申请；私信照常 ✓ |
| 组织解散或代表退出后仍可独立恢复获准私人关系 | `dissolve` 后不能再申请，已授出时段与私信不受影响 ✓ |
| 没有可承认的共同结果就保持冲突 | 无 `rule` → `NoConflict`，保持 `contested` ✓ |

## 尚不能推出

- 单机同库、合成数据；没有网络、没有多设备、没有签署与验签
- `rule` 只是调用方给的字符串：没有实现成员表决 / 签署 / 账本
- `resolve` 不重验 winner 所属组织当前状态（裁决正当性在 `rule` 的约定方，不在本切片）
- 没有实现「代表退出后指定继承人」与申诉
- 仲裁 / 争议解决 / 跨组织 GA（`Fabric` 类）都没做


## 2027-01-02 · 裁决记录与执行许可分开（use）

接《怎样再次找到云昔》T5×N6 段（「一次裁决到底裁定了什么」）：

- `resolve(..., rule, rule_version="v1", resolved_by="caller", now=...)` 把规则文本、版本、裁决者、时间写进 `conflict` 行 —— 只记裁决。
- 新 `use(slot, org, agent, now=...)`——**实际动用前由资源端复查**：名额归这个组织（`NotHolder`）、组织 active（`OrgDissolved`）、此人此刻仍有授权（`NoAuthority`）；过则记 `use_log`。
  - 2027-01-02：`use()` 的槽位/组织/授权三读已移进同一个 `BEGIN IMMEDIATE` 事务（与 `use_log` INSERT 同事务），收口复核备注的 TOCTOU。
- 旧 v1 库：`Node()` 会抛 `OrgError("schema version mismatch")`（不自动迁移，需新建 v2 库）。
- 对应那三句话：裁决时 C 的委托已过期（110）→ 记录还在、今天不能动用；组织可另派有现时授权的人履约；
- schema v2：`conflict` 加 `rule / rule_version / resolved_by`；新表 `use_log`。
- 测试 15 项（+3）。

**尚不能推出**：规则文本仍只是调用方给的字符串，没有独立验证裁决者/规则执行；到期/换人只是本地时间参数。
