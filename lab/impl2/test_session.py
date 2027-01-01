# impl2 · 文字一轮会话的测试（127.0.0.1 回环 + 合成证书）

import asyncio
import socket
import tempfile
import unittest
from pathlib import Path

import cards
import session
from node import Node


def free_port():
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


class SessionTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        root = Path(self.tmp.name)
        self.a = Node(root / "A" / "state.sqlite", create=True)
        self.b = Node(root / "B" / "state.sqlite", create=True)
        self.addCleanup(self.a.close)
        self.addCleanup(self.b.close)
        self.port = free_port()
        self.ca = cards.issue(self.a, "甲", "一次校样复核", [("127.0.0.1", self.port)])
        self.cb = cards.issue(self.b, "乙", "一次校样复核", [("127.0.0.1", self.port)])
        self.rel_a = self.bind(self.a, self.cb)      # 甲眼里的乙
        self.rel_b = self.bind(self.b, self.ca)      # 乙眼里的甲

    def bind(self, node, other):
        return cards.bind(node, str(other["own"]), Path(other["path"]), Path(other["public"]),
                          other["card_hash"], other["fingerprint"])

    def run_pair(self, *, allow=True, text="只复核这张合成表。", tamper=None):
        """返回（发起端结果, 接收端结果）。异常原样带回，方便断言是哪一端拒绝的。"""
        async def main():
            if tamper:
                tamper()
            ready = asyncio.Event()
            srv = asyncio.create_task(session.receive_once(
                self.b, self.cb["own"], self.rel_b, "127.0.0.1", self.port,
                allow=allow, ready=ready.set))
            await asyncio.wait_for(ready.wait(), 5)
            try:
                out = await session.send_text(self.a, self.ca["own"], self.rel_a,
                                              "127.0.0.1", self.port, text)
            except Exception as exc:
                out = exc
            try:
                got = await asyncio.wait_for(srv, 5)
            except Exception as exc:
                got = exc
            return out, got
        return asyncio.run(main())

    TEXT = "只复核这张合成表。"

    def test_text_roundtrip_marks_both_sides(self):
        out, got_id = self.run_pair(text=self.TEXT)
        self.assertIsInstance(out, dict, out)
        self.assertEqual(out["state"], "peer-stored")
        row = self.a.db.execute("SELECT state FROM item WHERE rel=? AND side='out' AND id=?",
                               (self.rel_a, out["id"])).fetchone()
        self.assertEqual(row["state"], "peer-stored")
        mine = self.b.db.execute("SELECT raw, state FROM item WHERE rel=? AND id=?",
                                (self.rel_b, got_id)).fetchone()
        self.assertEqual(mine["state"], "stored")
        self.assertIn(self.TEXT, mine["raw"].decode("utf-8"))

    def test_decline_leaves_no_inbound_record(self):
        out, got_id = self.run_pair(allow=False)
        self.assertEqual(out["state"], "declined")
        self.assertEqual(self.b.db.execute("SELECT COUNT(*) FROM item").fetchone()[0], 0)
        # 拒绝不留记录，但发件方知道自己被拒（不是 unknown）
        self.assertEqual(self.a.db.execute(
            "SELECT state FROM item WHERE rel=? AND id=?", (self.rel_a, out["id"])).fetchone()[0],
            "declined")

    def test_pin_mismatch_is_refused(self):
        def tamper():
            self.b.db.execute("UPDATE relationship SET pin=? WHERE rel=?", ("f" * 64, self.rel_b))
        out, got = self.run_pair(tamper=tamper)
        self.assertIsInstance(got, session.SessionError)
        self.assertIn("pin", str(got).lower())          # 接收端因为指纹不符而关
        self.assertNotIsInstance(out, dict)              # 发起端只会看到连接被关

    def test_oversized_text_never_reaches_wire(self):
        out, _ = self.run_pair(text="x" * 8193)
        self.assertIsInstance(out, ValueError)                 # 帧校验在发出之前
        self.assertEqual(self.a.db.execute("SELECT COUNT(*) FROM item").fetchone()[0], 0)

    def test_frozen_relation_cannot_open(self):
        cards.freeze(self.a, self.rel_a)
        out, _ = self.run_pair()
        self.assertIsInstance(out, session.SessionError)
        self.assertIn("not active", str(out))


if __name__ == "__main__":
    unittest.main(verbosity=2)
