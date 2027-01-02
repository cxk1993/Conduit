"""N5 · 兼容与异构节点（lab）——降到「只会回普通文字」的伙伴也能对话。

一个没有任何 Conduit 实现的伙伴，只能发/收普通文字：
  - 他说的原话原样保存（raw_text 不动）；
  - 能无损对齐的，转成与本地 message 同形的文本；转不了的记下 loss；
  - 来源与提供者能证明的事实（source_scope / channel / sender / msg_id / reply_to / version / digest）各记各的；
  - 「平台已受理」≠「目的端已保存」：两个状态分开；
  - 编号域按 (source_scope, msg_id) 隔离：未显式提供 source_scope 时默认取 sender，
    避免不同来源同样 msg_id=1、同文“同意”时被悄悄吞并；
  - 同一编号域内同号同文但 reply_to 或 version 改变：不继承首件 stored 状态与回复关系，
    单独保留冲突/候选修订记录与待核状态（needs_review=True）；
    **没有 msg_id 时不实现内容判重**，只记 loss 并用 possible_duplicates 提示；
  - 没登记的入口（channel）不得替代 —— 直接 Incompatible；
  - 适配器撤下之后还能解释未完事项：save_ledger / load_ledger（v2，兼容读取 v1 并标注未知）。
"""
from __future__ import annotations

import hashlib
import json
from pathlib import Path

MAX_TEXT = 8192
LEDGER_FORMAT = "conduit-compat-ledger"
LEDGER_VERSION = 2
LEGACY_V1_LOSS_NOTE = "legacy v1 ledger: source_scope/version unknown"


class Incompatible(ValueError):
    """入口未登记 / 同域同号异文 / 不可接受的输入。"""


def digest(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def _copy_record(rec: dict) -> dict:
    out = dict(rec)
    out["channels"] = list(rec.get("channels") or [])
    out["loss"] = list(rec.get("loss") or [])
    return out


class CompatInbox:
    def __init__(self, allowed_channels):
        self.allowed = set(allowed_channels)
        self.records = {}
        self._seq = 0

    def ingest(
        self,
        text,
        *,
        sender,
        channel,
        msg_id=None,
        reply_to=None,
        source_scope=None,
        version=None,
    ):
        """收到一条普通文字。返回记录（dict）。"""
        if channel not in self.allowed:
            raise Incompatible("channel not allowed: %r" % (channel,))
        if not isinstance(text, str) or not text:
            raise Incompatible("empty text")
        d = digest(text)
        source_scope_explicit = source_scope is not None
        effective_scope = str(source_scope) if source_scope_explicit else sender

        conflict_of = None
        conflict_reason = None
        needs_review = False

        if msg_id is not None:
            # 1) 寻找同编号域 (source_scope, msg_id) 下的主记录
            primary = None
            for rec in self.records.values():
                if (
                    rec.get("conflict_of") is None
                    and rec.get("source_scope") == effective_scope
                    and rec.get("msg_id") == msg_id
                ):
                    primary = rec
                    break

            if primary is not None:
                if primary["digest"] != d:
                    raise Incompatible("same id, different text")

                reply_changed = primary.get("reply_to") != reply_to
                version_changed = primary.get("version") != version

                if not reply_changed and not version_changed:
                    # 真实重投（同域、同号、同文、同回复目标、同版本）：幂等，不扩权
                    if channel not in primary["channels"]:
                        primary["channels"].append(channel)
                    return primary

                # Block B：同域同号同文，但 reply_to 或 version 冲突
                # 先检查同一候选是否已存在（对冲突候选本身的真实重投保持幂等）
                for rec in self.records.values():
                    if (
                        rec.get("conflict_of") == primary["ref"]
                        and rec.get("source_scope") == effective_scope
                        and rec["digest"] == d
                        and rec.get("reply_to") == reply_to
                        and rec.get("version") == version
                    ):
                        if channel not in rec["channels"]:
                            rec["channels"].append(channel)
                        return rec

                conflict_of = primary["ref"]
                needs_review = True
                if reply_changed and version_changed:
                    conflict_reason = "reply_to_and_version_changed"
                elif reply_changed:
                    conflict_reason = "reply_to_changed"
                else:
                    conflict_reason = "version_changed"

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
        if conflict_of is not None:
            loss.append(
                "conflict with %s: %s (kept pending for review; did not inherit stored)"
                % (conflict_of, conflict_reason)
            )
        rec = {
            "ref": ref,
            "channel": channel,
            "channels": [channel],
            "sender": sender,
            "source_scope": effective_scope,
            "source_scope_explicit": source_scope_explicit,
            "msg_id": msg_id,
            "reply_to": reply_to,
            "version": version,
            "digest": d,
            "raw_text": text,
            "converted": converted,
            "loss": loss,
            "platform_accepted": False,
            "stored": False,
            "conflict_of": conflict_of,
            "conflict_reason": conflict_reason,
            "needs_review": needs_review,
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

    def conflicts(self):
        return [r for r in self.records.values() if r.get("conflict_of") is not None]

    def project_for_board(self):
        """提供给下游看板（如 N4）的只读投影，区分已结清、待办与冲突候选。"""
        out = []
        for rec in self.records.values():
            out.append(
                {
                    "ref": rec["ref"],
                    "source_scope": rec.get("source_scope"),
                    "source_scope_explicit": bool(rec.get("source_scope_explicit")),
                    "sender": rec["sender"],
                    "msg_id": rec["msg_id"],
                    "reply_to": rec.get("reply_to"),
                    "version": rec.get("version"),
                    "digest": rec["digest"],
                    "channels": list(rec.get("channels") or []),
                    "platform_accepted": bool(rec.get("platform_accepted")),
                    "stored": bool(rec.get("stored")),
                    "needs_review": bool(rec.get("needs_review")),
                    "conflict_of": rec.get("conflict_of"),
                    "conflict_reason": rec.get("conflict_reason"),
                    "loss": list(rec.get("loss") or []),
                }
            )
        return out

    # ---- 账本：适配器撤下之后，新实例仍能解释未完事项 ----

    def save_ledger(self, path):
        payload = {
            "format": LEDGER_FORMAT,
            "version": LEDGER_VERSION,
            "allowed_channels": sorted(self.allowed),
            "records": [_copy_record(r) for r in self.records.values()],
        }
        Path(path).write_text(
            json.dumps(payload, ensure_ascii=False, indent=2) + "\n", encoding="utf-8"
        )
        return payload

    @classmethod
    def load_ledger(cls, path):
        payload = json.loads(Path(path).read_text(encoding="utf-8"))
        version = payload.get("version")
        if payload.get("format") != LEDGER_FORMAT or version not in (1, LEDGER_VERSION):
            raise Incompatible("unknown ledger")
        box = cls(payload.get("allowed_channels") or [])
        for raw_rec in payload["records"]:
            rec = _copy_record(raw_rec)
            if version == 1:
                rec.setdefault("source_scope", None)
                rec.setdefault("source_scope_explicit", False)
                rec.setdefault("version", None)
                rec.setdefault("conflict_of", None)
                rec.setdefault("conflict_reason", None)
                rec.setdefault("needs_review", False)
                if LEGACY_V1_LOSS_NOTE not in rec["loss"]:
                    rec["loss"].append(LEGACY_V1_LOSS_NOTE)
            else:
                rec.setdefault("source_scope_explicit", False)
                rec.setdefault("version", None)
                rec.setdefault("conflict_of", None)
                rec.setdefault("conflict_reason", None)
                rec.setdefault("needs_review", False)
            box.records[rec["ref"]] = rec
            box._seq = max(box._seq, int(rec["ref"].split(":")[1]))
        return box
