# N5 · 兼容与异构节点（lab）

给「只会回普通文字」的伙伴留一条降级通道：没有 Conduit 实现，也收得下、回得了。

- `compat.py` —— `CompatInbox`：`ingest` / `mark_platform_accepted` / `mark_stored` / `reply_text` / `pending` / `conflicts` / `possible_duplicates` / `project_for_board` / `save_ledger` / `load_ledger`
- `test_compat.py` —— 16 项（原 10 项 + N5 Block A/B 与旧账本兼容 6 项）

## 跑

```bash
cd lab/n5-compat
python -m unittest test_compat -v
```

只用标准库。

## 要点

- **来源与提供者能证明的事实**：`source_scope` / `source_scope_explicit` / `channel` / `sender` / `msg_id` / `reply_to` / `version` / `digest` 各记各的；原文 `raw_text` 不动。
- **能对齐的才转**：`converted = {"type":"message","text":原文}`；超出 8192 字节就不转，记 `loss`（原件保留）。
- **平台已受理 ≠ 目的端已保存**：`platform_accepted` 与 `stored` 两个独立状态；`pending()` 看没存的。
- **Block A · 来源编号域隔离**：按 `(source_scope, msg_id)` 匹配；未显式传入 `source_scope` 时默认取 `sender`（`source_scope_explicit=False`），因此不同来源各自发出 `msg_id="1"`、同文“同意”时不再被吞并；显式共享同一 `source_scope` 时仍保留原合同（换 `sender` 并入首见记录且不扩权）。**调用约定：只要 `msg_id` 来自外部平台，请显式传入 `source_scope`，避免依赖 `sender` 默认值。**
- **Block B · 同域同号下回复目标 / 版本冲突**：同一 `(source_scope, msg_id)` 同文，但 `reply_to` 或 `version` 改变时，不继承首件 `stored` 状态与回复关系，单独保留冲突/候选修订记录（`conflict_of` / `conflict_reason` / `needs_review=True` / `stored=False`），可通过 `conflicts()` 与 `pending()` 查看；对同一冲突候选的真实重投仍保持幂等。
- **同域同号异文** → `Incompatible`。
- **未登记的入口** → `Incompatible`（不得替代）。
- **没有 msg_id 不替调用方下结论**：两条独立保留，`loss` 写明「无法确认是否重投」，`possible_duplicates()` 只提示同摘要可能重复；**内容判重未实现**（只是记限制）。
- **未知 ref**：`mark_platform_accepted` / `mark_stored` 抛 `Incompatible`（不是裸 KeyError）。
- **N4 只读投影**：`project_for_board()` 返回每条记录的只读摘要，明确区分已结清、待办与冲突候选，不把前一条结清等同于后一条结清。
- **撤下适配器仍能解释未完事项**：`save_ledger(path)` 落成账本 **v2**（`format`/`version=2`/`allowed_channels`/`records`），新实例 `CompatInbox.load_ledger(path)` 完整恢复来源域、版本、冲突关系、待核状态、原文、损失与两态；兼容读取 **v1** 旧账本，不凭空还原已吞并项，并在 `loss` 中显式追加 `legacy v1 ledger: source_scope/version unknown`（**v1 账本仅用于读取历史，`source_scope=None`；后续新入库件请携带显式 `source_scope`**）；其他格式/版本 → `Incompatible`。
