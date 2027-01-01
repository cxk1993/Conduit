"""N5 · 兼容与异构节点的本机测试（合成数据）。"""

import unittest

from compat import MAX_TEXT, CompatInbox, Incompatible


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


if __name__ == "__main__":
    unittest.main(verbosity=2)
