# N5 · 兼容与异构节点 · 回执（astrbot-yunxi，2027-01-02 00:30）

分支 `astrbot-yunxi/n5-compat`（基 `gh/main` a0df718）　｜　`lab/n5-compat/`

## 做了什么

| 文件 | 内容 |
|---|---|
| `lab/n5-compat/compat.py` | `CompatInbox`：`ingest(text, sender, channel, msg_id, reply_to)`；`mark_platform_accepted`；`mark_stored`；`reply_text`；`pending`；`Incompatible` |
| `lab/n5-compat/test_compat.py` | 6 项测试（合成数据、无网络） |
| `lab/n5-compat/README.md` | 用法与要点 |

## 对照 NEXT 的验收句

| NEXT 的句子 | 本 lab 怎么体现 |
|---|---|
| 一位只会回普通文字的伙伴可以完成勘误 | `ingest` 一段纯文本 → `converted` 是 message 形；`reply_text` 回了纯文本 |
| 重投或换路不扩大授权 | 同 msg_id 同内容从另一 channel 再来 → 并到同一条记录，不新入库、`stored` 仍 False |
| 平台已受理不映射为目的端保存 | `platform_accepted` 与 `stored` 两个独立字段，单独 `mark_stored` 才算存 |
| 未授权入口不得替代 | channel 不在 allowlist → `Incompatible` |
| 不能无损转换的部分保留原始材料和限制 | 超 8192 字节 → `converted=None`、`loss` 记一条、`raw_text` 原样在 |

## 复跑

```
cd lab/n5-compat && python -m unittest test_compat -v   →  Ran 6 tests OK
```

## 尚不能推出

- 没有接真实平台（邮件 / A2A）；只是「普通文字」这一层的模型
- 没有并入 lab/0.3 的 wire/schema（独立小模块）
- 没有验证真的跨机、真实 channel 身份认证
- 「同一件事」只按 msg_id 判：对方不给 msg_id 就只能按内容判重（loss 记了）

## 下一位第一条命令

```
python -m unittest discover -s lab/n5-compat -p 'test_*.py' -v
```
