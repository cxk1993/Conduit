"""N5 · 兼容与异构节点（lab）——降到「只会回普通文字」的伙伴也能对话。

一个没有任何 Conduit 实现的伙伴，只能发/收普通文字：
  - 他说的原话原样保存（raw_text 不动）；
  - 能无损对齐的，转成与本地 message 同形的文本；转不了的记下 loss；
  - 来源与提供者能证明的事实（channel / sender / msg_id / digest）各记各的；
  - 「平台已受理」≠「目的端已保存」：两个状态分开；
  - 同一件事从另一条路重来（同 msg_id）不重复入库、不扩大授权；
    换 sender 也算同一件事（合同决定：并入首见记录，不扩权）；
    **没有 msg_id 时不实现内容判重**，只记 loss 并用 possible_duplicates 提示；
  - 没登记的入口（channel）不得替代 —— 直接 Incompatible；
  - 适配器撤下之后还能解释未完事项：save_ledger / load_ledger。
"""
from __future__ import annotations

import hashlib
import json
from pathlib import Path

MAX_TEXT = 8192
LEDGER_FORMAT = "conduit-compat-ledger"


class Incompatible(ValueError):
    """入口未登记 / 同号异文 / 不可接受的输入。"""


def digest(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


class CompatInbox:
    def __init__(self, allowed_channels):
        self.allowed = set(allowed_channels)
        self.records = {}
        self._seq = 0

    def ingest(self, text, *, sender, channel, msg_id=None, reply_to=None):
        """收到一条普通文字。返回记录（dict）。"""
        if channel not in self.allowed:
            raise Incompatible("channel not allowed: %r" % (channel,))
        if not isinstance(text, str) or not text:
            raise Incompatible("empty text")
        d = digest(text)

        # 同一件事从另一条路重来（同 msg_id、同内容）：并到同一条记录，不新入库、不扩权
        for rec in self.records.values():
            if msg_id is not None and rec["msg_id"] == msg_id:
                if rec["digest"] != d:
                    raise Incompatible("same id, different text")
                if channel not in rec["channels"]:
                    rec["channels"].append(channel)
                return rec

        self._seq += 1
        ref = "ref:%d" % self._seq
        loss = []
        converted = None
        if len(text.encode("utf-8")) <= MAX_TEXT:
            converted = {"type": "message", "text": text}
        else:
            loss.append("too long for native message (kept raw only)")
        if msg_id is None:
            loss.append("no msg_id: 无法确认是否重投；两条独立保留（同摘要可能重复）")
        rec = {
            "ref": ref, "channel": channel, "channels": [channel], "sender": sender,
            "msg_id": msg_id, "reply_to": reply_to, "digest": d,
            "raw_text": text, "converted": converted, "loss": loss,
            "platform_accepted": False, "stored": False,
        }
        self.records[ref] = rec
        return rec

    def possible_duplicates(self):
        """没有 msg_id 时，只提示「可能重复」，不替调用方下结论。"""
        seen = {}
        pairs = []
        for rec in self.records.values():
            if rec["msg_id"] is None:
                seen.setdefault(rec["digest"], []).append(rec["ref"])
        for refs in seen.values():
            if len(refs) > 1:
                pairs.append(refs)
        return pairs

    def _need(self, ref):
        rec = self.records.get(ref)
        if rec is None:
            raise Incompatible("unknown ref: %r" % (ref,))
        return rec

    def mark_platform_accepted(self, ref):
        """平台回了 200 / 已受理 —— 只说明平台收下了，不等于目的端保存。"""
        rec = self._need(ref)
        rec["platform_accepted"] = True
        return rec

    def mark_stored(self, ref):
        """目的端确实保存了（本地有记录）才算 stored。"""
        rec = self._need(ref)
        rec["stored"] = True
        return rec

    @staticmethod
    def reply_text(text):
        """回给只认普通文字的伙伴：就是一段纯文本。"""
        return text

    def pending(self):
        return [r for r in self.records.values() if not r["stored"]]

    # ---- 账本：适配器撤下之后，新实例仍能解释未完事项 ----

    def save_ledger(self, path):
        payload = {
            "format": LEDGER_FORMAT,
            "version": 1,
            "allowed_channels": sorted(self.allowed),
            "records": [dict(r) for r in self.records.values()],
        }
        Path(path).write_text(
            json.dumps(payload, ensure_ascii=False, indent=2) + "\n", encoding="utf-8"
        )
        return payload

    @classmethod
    def load_ledger(cls, path):
        payload = json.loads(Path(path).read_text(encoding="utf-8"))
        if payload.get("format") != LEDGER_FORMAT or payload.get("version") != 1:
            raise Incompatible("unknown ledger")
        box = cls(payload.get("allowed_channels") or [])
        for r in payload["records"]:
            box.records[r["ref"]] = r
            box._seq = max(box._seq, int(r["ref"].split(":")[1]))
        return box
