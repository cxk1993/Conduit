"""N5 · 兼容与异构节点的本机测试（合成数据）。"""

import json
import tempfile
import unittest
from pathlib import Path

from compat import (
    LEDGER_FORMAT,
    LEDGER_VERSION,
    LEGACY_V1_LOSS_NOTE,
    MAX_TEXT,
    CompatInbox,
    Incompatible,
)


class CompatTests(unittest.TestCase):
    def setUp(self):
        self.box = CompatInbox(["email", "im"])

    def test_plain_text_partner_can_correct(self):
        """只会回普通文字的伙伴也能完成一次勘误。"""
        rec = self.box.ingest(
            "第六张回执是代存节点开的，不能算送达。", sender="砾石", channel="email", msg_id="m1"
        )
        self.assertEqual(rec["converted"], {"type": "message", "text": rec["raw_text"]})
        self.assertEqual(rec["sender"], "砾石")
        self.assertEqual(rec["digest"], __import__("hashlib").sha256(rec["raw_text"].encode()).hexdigest())
        out = self.box.reply_text("已核实，谢谢。")
        self.assertEqual(out, "已核实，谢谢。")

    def test_redelivery_via_other_channel_does_not_expand_authority(self):
        a = self.box.ingest("你好", sender="s", channel="email", msg_id="m1")
        b = self.box.ingest("你好", sender="s", channel="im", msg_id="m1")
        self.assertIs(a, b)
        self.assertEqual(len(self.box.records), 1)
        self.assertEqual(a["channels"], ["email", "im"])
        self.assertFalse(a["stored"])          # 换路重投没有多出任何存储/授权

    def test_same_id_different_text_refused(self):
        self.box.ingest("你好", sender="s", channel="email", msg_id="m1")
        with self.assertRaises(Incompatible):
            self.box.ingest("再见", sender="s", channel="email", msg_id="m1")

    def test_platform_accepted_is_not_stored(self):
        rec = self.box.ingest("...", sender="s", channel="email")
        self.box.mark_platform_accepted(rec["ref"])
        self.assertTrue(rec["platform_accepted"])
        self.assertFalse(rec["stored"])        # 平台受理 ≠ 目的端保存
        self.assertIn(rec, self.box.pending())
        self.box.mark_stored(rec["ref"])
        self.assertTrue(rec["stored"])

    def test_unregistered_channel_refused(self):
        with self.assertRaises(Incompatible):
            self.box.ingest("hi", sender="s", channel="sms")

    def test_loss_is_recorded_and_raw_kept(self):
        long = "x" * (MAX_TEXT + 1)
        rec = self.box.ingest(long, sender="s", channel="email")
        self.assertIsNone(rec["converted"])    # 转不成原生 message
        self.assertTrue(rec["loss"])
        self.assertEqual(rec["raw_text"], long)  # 原始材料还在
        self.assertIn("no msg_id", " ".join(rec["loss"]))

    def test_no_msg_id_keeps_both_and_only_hints(self):
        """没有平台消息 ID：两条独立保留，只提示可能重复，不替调用方吞掉第二条。"""
        a = self.box.ingest("收到", sender="砾石", channel="email")
        b = self.box.ingest("收到", sender="砾石", channel="email")
        self.assertNotEqual(a["ref"], b["ref"])
        self.assertEqual(a["digest"], b["digest"])
        self.assertIn("无法确认是否重投", " ".join(a["loss"]))
        self.assertEqual(self.box.possible_duplicates(), [[a["ref"], b["ref"]]])

    def test_ledger_survives_adapter_removal(self):
        """撤下适配器之后，新实例仍能解释未完事项（原文/来源/损失/两态）。"""
        r1 = self.box.ingest("第六张回执是代存节点开的。", sender="砾石", channel="email", msg_id="m1")
        r2 = self.box.ingest("x" * (MAX_TEXT + 1), sender="砾石", channel="im", msg_id="m2")
        self.box.mark_platform_accepted(r1["ref"])
        self.box.mark_stored(r2["ref"])
        self.assertEqual(len(self.box.pending()), 1)

        with tempfile.TemporaryDirectory() as td:
            ledger = Path(td) / "ledger.json"
            self.box.save_ledger(ledger)
            back = CompatInbox.load_ledger(ledger)
            self.assertEqual(sorted(back.allowed), ["email", "im"])
            self.assertEqual([r["ref"] for r in back.pending()], [r1["ref"]])
            got = back.records[r1["ref"]]
            self.assertTrue(got["platform_accepted"] and not got["stored"])
            self.assertEqual(got["raw_text"], "第六张回执是代存节点开的。")
            self.assertEqual(back.records[r2["ref"]]["loss"], ["too long for native message (kept raw only)"])

    def test_unknown_ledger_rejected(self):
        with tempfile.TemporaryDirectory() as td:
            f = Path(td) / "bad.json"
            f.write_text('{"format": "other", "version": 9, "records": []}', encoding="utf-8")
            with self.assertRaises(Incompatible):
                CompatInbox.load_ledger(f)

    def test_unknown_ref_is_business_error(self):
        """未知 ref → Incompatible（不抛裸 KeyError，与本仓其它 lab 错型一致）。"""
        with self.assertRaises(Incompatible):
            self.box.mark_platform_accepted("ref:999")
        with self.assertRaises(Incompatible):
            self.box.mark_stored("ref:999")

    # ---- N5 Block A · 来源编号域与原件版本 ----

    def test_block_a_distinct_sources_same_id_same_text_stay_separate(self):
        """两位不同来源同 msg_id=1、同文“同意”、各答不同工作；甲已 stored，乙重投不产生第三待办。"""
        a = self.box.ingest(
            "同意",
            sender="alpha",
            source_scope="scope:alpha",
            channel="email",
            msg_id="1",
            reply_to="work-a",
            version="v1",
        )
        self.box.mark_stored(a["ref"])

        b = self.box.ingest(
            "同意",
            sender="beta",
            source_scope="scope:beta",
            channel="email",
            msg_id="1",
            reply_to="work-b",
            version="v1",
        )
        b_retry = self.box.ingest(
            "同意",
            sender="beta",
            source_scope="scope:beta",
            channel="im",
            msg_id="1",
            reply_to="work-b",
            version="v1",
        )

        self.assertNotEqual(a["ref"], b["ref"])
        self.assertIs(b, b_retry)
        self.assertEqual(b["channels"], ["email", "im"])
        self.assertTrue(a["stored"])
        self.assertFalse(b["stored"])
        self.assertEqual([r["reply_to"] for r in self.box.pending()], ["work-b"])

        with tempfile.TemporaryDirectory() as td:
            ledger = Path(td) / "ledger_v2.json"
            payload = self.box.save_ledger(ledger)
            self.assertEqual(payload["version"], LEDGER_VERSION)
            back = CompatInbox.load_ledger(ledger)
            self.assertEqual(len(back.records), 2)
            self.assertEqual(
                {r["reply_to"] for r in back.records.values()},
                {"work-a", "work-b"},
            )
            self.assertEqual([r["reply_to"] for r in back.pending()], ["work-b"])
            self.assertEqual(back.records[a["ref"]]["source_scope"], "scope:alpha")
            self.assertEqual(back.records[b["ref"]]["source_scope"], "scope:beta")
            self.assertEqual(back.records[a["ref"]]["version"], "v1")
            self.assertEqual(back.records[b["ref"]]["version"], "v1")

    def test_block_a_default_scope_uses_sender_without_explicit_scope(self):
        """未显式传 source_scope 时按 sender 隔离，不同来源同 msg_id=1 仍不吞并。"""
        a = self.box.ingest("同意", sender="甲", channel="email", msg_id="1", reply_to="work-a")
        self.box.mark_stored(a["ref"])
        b = self.box.ingest("同意", sender="乙", channel="email", msg_id="1", reply_to="work-b")
        self.assertNotEqual(a["ref"], b["ref"])
        self.assertTrue(a["stored"])
        self.assertFalse(b["stored"])
        self.assertFalse(a["source_scope_explicit"])
        self.assertFalse(b["source_scope_explicit"])

    def test_block_a_explicit_shared_scope_keeps_original_merge_contract(self):
        """显式声明同一 source_scope 时，换 sender 仍视为同编号域且不扩权。"""
        a = self.box.ingest(
            "同意", sender="s1", source_scope="shared:room-1", channel="email", msg_id="m1", reply_to="work-a"
        )
        b = self.box.ingest(
            "同意", sender="s2", source_scope="shared:room-1", channel="im", msg_id="m1", reply_to="work-a"
        )
        self.assertIs(a, b)
        self.assertEqual(a["sender"], "s1")
        self.assertEqual(a["channels"], ["email", "im"])
        self.assertFalse(a["stored"])

    # ---- N5 Block B · 同域同号下回复目标 / 版本冲突 ----

    def test_block_b_reply_to_conflict_does_not_inherit_stored(self):
        """同域同号同文但 reply_to 改变：不继承首件 stored，单独保留待核冲突记录。"""
        first = self.box.ingest(
            "同意",
            sender="alpha",
            source_scope="scope:alpha",
            channel="email",
            msg_id="1",
            reply_to="work-a",
            version="v1",
        )
        self.box.mark_stored(first["ref"])

        conflict = self.box.ingest(
            "同意",
            sender="alpha",
            source_scope="scope:alpha",
            channel="im",
            msg_id="1",
            reply_to="work-b",
            version="v1",
        )
        # 对冲突候选的真实重投仍幂等，不产生第三条
        conflict_retry = self.box.ingest(
            "同意",
            sender="alpha",
            source_scope="scope:alpha",
            channel="email",
            msg_id="1",
            reply_to="work-b",
            version="v1",
        )

        self.assertNotEqual(first["ref"], conflict["ref"])
        self.assertIs(conflict, conflict_retry)
        self.assertEqual(conflict["channels"], ["im", "email"])
        self.assertTrue(first["stored"])
        self.assertFalse(conflict["stored"])
        self.assertTrue(conflict["needs_review"])
        self.assertEqual(conflict["conflict_of"], first["ref"])
        self.assertEqual(conflict["conflict_reason"], "reply_to_changed")
        self.assertEqual(len(self.box.conflicts()), 1)
        self.assertEqual([r["ref"] for r in self.box.pending()], [conflict["ref"]])

        with tempfile.TemporaryDirectory() as td:
            ledger = Path(td) / "ledger_conflict.json"
            self.box.save_ledger(ledger)
            back = CompatInbox.load_ledger(ledger)
            proj = back.project_for_board()
            by_ref = {p["ref"]: p for p in proj}
            self.assertTrue(by_ref[first["ref"]]["stored"])
            self.assertFalse(by_ref[first["ref"]]["needs_review"])
            self.assertFalse(by_ref[conflict["ref"]]["stored"])
            self.assertTrue(by_ref[conflict["ref"]]["needs_review"])
            self.assertEqual(by_ref[conflict["ref"]]["reply_to"], "work-b")
            self.assertEqual(by_ref[conflict["ref"]]["conflict_of"], first["ref"])

    def test_block_b_version_conflict_does_not_inherit_stored(self):
        """同域同号同文但 version 改变：保留候选修订与待核状态，不继承首件 stored。"""
        first = self.box.ingest(
            "同意",
            sender="alpha",
            source_scope="scope:alpha",
            channel="email",
            msg_id="2",
            reply_to="work-a",
            version="rev-1",
        )
        self.box.mark_stored(first["ref"])

        rev2 = self.box.ingest(
            "同意",
            sender="alpha",
            source_scope="scope:alpha",
            channel="email",
            msg_id="2",
            reply_to="work-a",
            version="rev-2",
        )

        self.assertNotEqual(first["ref"], rev2["ref"])
        self.assertTrue(first["stored"])
        self.assertFalse(rev2["stored"])
        self.assertTrue(rev2["needs_review"])
        self.assertEqual(rev2["conflict_reason"], "version_changed")
        self.assertEqual(rev2["version"], "rev-2")

    def test_legacy_v1_ledger_loads_and_marks_unknown(self):
        """读取旧版 v1 账本时，不凭空还原已吞并项，显式标注未知条件。"""
        legacy = {
            "format": LEDGER_FORMAT,
            "version": 1,
            "allowed_channels": ["email"],
            "records": [
                {
                    "ref": "ref:1",
                    "channel": "email",
                    "channels": ["email"],
                    "sender": "alpha",
                    "msg_id": "1",
                    "reply_to": "work-a",
                    "digest": "abc",
                    "raw_text": "同意",
                    "converted": {"type": "message", "text": "同意"},
                    "loss": [],
                    "platform_accepted": True,
                    "stored": True,
                }
            ],
        }
        with tempfile.TemporaryDirectory() as td:
            f = Path(td) / "v1.json"
            f.write_text(json.dumps(legacy, ensure_ascii=False), encoding="utf-8")
            back = CompatInbox.load_ledger(f)
            got = back.records["ref:1"]
            self.assertIsNone(got["source_scope"])
            self.assertIsNone(got["version"])
            self.assertFalse(got["source_scope_explicit"])
            self.assertFalse(got["needs_review"])
            self.assertIn(LEGACY_V1_LOSS_NOTE, got["loss"])


    def test_block_b_projection_never_marks_new_conflict_stored(self):
        """冲突候选在入库与账本重载后的投影中，绝不同时出现 stored=True 且 needs_review=True。"""
        first = self.box.ingest(
            "同意",
            sender="alpha",
            source_scope="scope:alpha",
            channel="email",
            msg_id="7",
            reply_to="work-a",
            version="rev-1",
        )
        self.box.mark_platform_accepted(first["ref"])
        self.box.mark_stored(first["ref"])

        self.box.ingest(
            "同意",
            sender="alpha",
            source_scope="scope:alpha",
            channel="im",
            msg_id="7",
            reply_to="work-b",
            version="rev-2",
        )

        def assert_invariant(box):
            proj = box.project_for_board()
            self.assertEqual(len(proj), 2)
            for item in proj:
                if item["needs_review"]:
                    self.assertFalse(item["stored"])
                    self.assertFalse(item["platform_accepted"])

        assert_invariant(self.box)
        with tempfile.TemporaryDirectory() as td:
            ledger = Path(td) / "ledger_inv.json"
            self.box.save_ledger(ledger)
            reloaded = CompatInbox.load_ledger(ledger)
            assert_invariant(reloaded)


if __name__ == "__main__":
    unittest.main(verbosity=2)
