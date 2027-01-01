# impl2 · #20 真交错：同一条连接双向各发一件 offer（end 只结清本方向）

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


class InterleaveOneConnTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        root = Path(self.tmp.name)
        self.a = Node(root / "A" / "state.sqlite", create=True)
        self.b = Node(root / "B" / "state.sqlite", create=True)
        self.addCleanup(self.a.close)
        self.addCleanup(self.b.close)
        self.port = free_port()
        ent = [("127.0.0.1", self.port)]
        self.ca = cards.issue(self.a, "甲", "同连接交错", ent)
        self.cb = cards.issue(self.b, "乙", "同连接交错", ent)
        self.rel_a = cards.bind(self.a, self.ca["own"], Path(self.cb["path"]), Path(self.cb["public"]),
                                self.cb["card_hash"], self.cb["fingerprint"])
        self.rel_b = cards.bind(self.b, self.cb["own"], Path(self.ca["path"]), Path(self.ca["public"]),
                                self.ca["card_hash"], self.ca["fingerprint"])

    def test_one_connection_two_offers(self):
        async def main():
            got_b = asyncio.create_task(session.offer_interleave(
                self.b, self.cb["own"], self.rel_b, "127.0.0.1", self.port,
                listen=True, data=b"b-side\n"))
            await asyncio.sleep(0.3)
            got_a = await session.offer_interleave(
                self.a, self.ca["own"], self.rel_a, "127.0.0.1", self.port, data=b"a-side\n")
            got_b = await asyncio.wait_for(got_b, 5)
            return got_a, got_b
        a, b = asyncio.run(main())

        self.assertEqual(a["state"], "deferred")
        self.assertEqual(b["state"], "deferred")
        self.assertNotEqual(a["id"], b["id"])
        self.assertEqual(a["peer_id"], b["id"])       # 甲看见的正是乙发的那件
        self.assertEqual(b["peer_id"], a["id"])

        for node, rel, peer_id, my_id in ((self.a, self.rel_a, b["id"], a["id"]),
                                          (self.b, self.rel_b, a["id"], b["id"])):
            in_row = node.db.execute("SELECT state FROM item WHERE rel=? AND side='in' AND id=?",
                                     (rel, peer_id)).fetchone()
            out_row = node.db.execute("SELECT state FROM item WHERE rel=? AND side='out' AND id=?",
                                      (rel, my_id)).fetchone()
            self.assertEqual(in_row[0], "pending")     # 对方那件：我发过 end 也仍是待决
            self.assertEqual(out_row[0], "deferred")


if __name__ == "__main__":
    unittest.main(verbosity=2)
