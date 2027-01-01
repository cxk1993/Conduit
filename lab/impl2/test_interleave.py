# impl2 · 两方向交错的文件收发回归（Dot 03:33 指派；两件工作互不吞并）

import asyncio
import socket
import tempfile
import unittest
from pathlib import Path

import cards
import session
from node import Node

DATA_A = b"a-side file, work-a\n"
DATA_B = b"b-side file, work-b\n"


def free_port():
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


class InterleaveTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        root = Path(self.tmp.name)
        self.a = Node(root / "A" / "state.sqlite", create=True)
        self.b = Node(root / "B" / "state.sqlite", create=True)
        self.addCleanup(self.a.close)
        self.addCleanup(self.b.close)
        self.p1, self.p2 = free_port(), free_port()
        both = [("127.0.0.1", self.p1), ("127.0.0.1", self.p2)]
        self.ca = cards.issue(self.a, "甲", "两项并行", both)
        self.cb = cards.issue(self.b, "乙", "两项并行", both)
        self.rel_a = cards.bind(self.a, self.ca["own"], Path(self.cb["path"]), Path(self.cb["public"]),
                                self.cb["card_hash"], self.cb["fingerprint"])
        self.rel_b = cards.bind(self.b, self.cb["own"], Path(self.ca["path"]), Path(self.ca["public"]),
                                self.ca["card_hash"], self.ca["fingerprint"])

    def one_round(self, sn, son, srl, ln, lon, lrl, port, data=b"", mid=None):
        async def main():
            ready = asyncio.Event()
            srv = asyncio.create_task(session.receive_offer_once(ln, lon, lrl, "127.0.0.1", port,
                                                                 ready=ready.set))
            await asyncio.wait_for(ready.wait(), 5)
            out = await session.send_offer(sn, son, srl, "127.0.0.1", port, data, mid=mid)
            got = await asyncio.wait_for(srv, 5)
            return out, got
        return asyncio.run(main())

    def test_two_parallel_offers_do_not_swallow_each_other(self):
        # 1) 甲→乙 一件，乙→甲 另一件：两轮各自 defer，编号必须相互独立
        out_a, mid_a = self.one_round(self.a, self.ca["own"], self.rel_a,
                                      self.b, self.cb["own"], self.rel_b, self.p1, DATA_A)
        self.assertEqual(out_a["state"], "deferred")
        out_b, mid_b = self.one_round(self.b, self.cb["own"], self.rel_b,
                                      self.a, self.ca["own"], self.rel_a, self.p2, DATA_B)
        self.assertEqual(out_b["state"], "deferred")
        self.assertNotEqual(mid_a, mid_b)

        # 2) 两边各自离线批准**自己收到的那件**
        session.approve_offer(self.b, self.rel_b, mid_a)
        session.approve_offer(self.a, self.rel_a, mid_b)

        # 3) 各自重提同字节 → 两件各自 stored，互不影响
        self.assertEqual(self.one_round(self.a, self.ca["own"], self.rel_a, self.b, self.cb["own"],
                                        self.rel_b, self.p1, mid=mid_a)[0]["state"], "peer-stored")
        self.assertEqual(self.one_round(self.b, self.cb["own"], self.rel_b, self.a, self.ca["own"],
                                        self.rel_a, self.p2, mid=mid_b)[0]["state"], "peer-stored")

        q = "SELECT id,state,bytes FROM item WHERE rel=? AND side=? AND id=?"
        # 乙手里只有甲那一件（work-a），甲手里只有乙那一件（work-b）
        ra = self.b.db.execute(q, (self.rel_b, "in", mid_a)).fetchone()
        rb = self.a.db.execute(q, (self.rel_a, "in", mid_b)).fetchone()
        self.assertEqual((ra[1], bytes(ra[2])), ("stored", DATA_A))
        self.assertEqual((rb[1], bytes(rb[2])), ("stored", DATA_B))
        self.assertIsNone(self.b.db.execute(q, (self.rel_b, "in", mid_b)).fetchone())
        self.assertIsNone(self.a.db.execute(q, (self.rel_a, "in", mid_a)).fetchone())
        # 发件侧各自结清自己那件，不串
        self.assertEqual(self.a.db.execute("SELECT state FROM item WHERE rel=? AND id=?",
                                           (self.rel_a, mid_a)).fetchone()[0], "peer-stored")
        self.assertEqual(self.b.db.execute("SELECT state FROM item WHERE rel=? AND id=?",
                                           (self.rel_b, mid_b)).fetchone()[0], "peer-stored")


if __name__ == "__main__":
    unittest.main(verbosity=2)
