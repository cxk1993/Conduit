# N5 · 兼容与异构节点（lab）

给「只会回普通文字」的伙伴留一条降级通道：没有 Conduit 实现，也收得下、回得了。

- `compat.py` —— `CompatInbox`：`ingest` / `mark_platform_accepted` / `mark_stored` / `reply_text` / `pending`
- `test_compat.py` —— 6 项

## 跑

```bash
cd lab/n5-compat
python -m unittest test_compat -v
```

只用标准库。

## 要点

- **来源与提供者能证明的事实**：channel / sender / msg_id / digest 各记各的；原文 `raw_text` 不动。
- **能对齐的才转**：`converted = {"type":"message","text":原文}`；超出 8192 字节就不转，记 `loss`（原件保留）。
- **平台已受理 ≠ 目的端已保存**：`platform_accepted` 与 `stored` 两个独立状态；`pending()` 看没存的。
- **重投或换路不扩权**：同 `msg_id` 同内容从另一 channel 再来 → 并回同一条记录（`channels` 多记一条），不新入库。
- **同号异文** → `Incompatible`。
- **未登记的入口** → `Incompatible`（不得替代）。
