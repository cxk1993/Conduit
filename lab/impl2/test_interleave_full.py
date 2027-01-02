# impl2 · #20 补：同一条连接里双向都走到 stored + 完成顺序不对称（一边先结清）

import asyncio
import socket
import tempfile
import unittest
from pathlib import Path

import cards
import session
from node import Node

DATA_A = b"a-side work-a body\n"
DATA_B = b"b-side work-b body\n"


def free_port():
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


class FullInterleaveTests(unittest.TestCase):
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
        self.ca = cards.issue(self.a, "甲", "同连接双向落盘", ent)
        self.cb = cards.issue(self.b, "乙", "同连接双向落盘", ent)
        self.rel_a = cards.bind(self.a, self.ca["own"], Path(self.cb["path"]), Path(self.cb["public"]),
                                self.cb["card_hash"], self.cb["fingerprint"])
        self.rel_b = cards.bind(self.b, self.cb["own"], Path(self.ca["path"]), Path(self.ca["public"]),
                                self.ca["card_hash"], self.ca["fingerprint"])

    def round(self, mid_a=None, mid_b=None):
        async def main():
            task = asyncio.create_task(session.offer_interleave_full(
                self.b, self.cb["own"], self.rel_b, "127.0.0.1", self.port,
                listen=True, data=DATA_B, mid=mid_b))
            await asyncio.sleep(0.3)
            a = await session.offer_interleave_full(
                self.a, self.ca["own"], self.rel_a, "127.0.0.1", self.port, data=DATA_A, mid=mid_a)
            b = await asyncio.wait_for(task, 10)
            return a, b
        return asyncio.run(main())

    def state(self, node, rel, side, mid):
        row = node.db.execute("SELECT state, bytes FROM item WHERE rel=? AND side=? AND id=?",
                              (rel, side, mid)).fetchone()
        return row["state"], (None if row["bytes"] is None else bytes(row["bytes"]))

    def test_same_connection_both_directions_reach_stored(self):
        # 第一轮：同连接双向首提 → 各自 defer，正文都为 NULL
        a, b = self.round()
        ida, idb = a["id"], b["id"]
        self.assertEqual((a["mine"], b["mine"]), ("deferred", "deferred"))
        self.assertEqual((a["peer_done"], b["peer_done"]), ("deferred", "deferred"))
        self.assertIsNone(self.state(self.b, self.rel_b, "in", ida)[1])
        self.assertIsNone(self.state(self.a, self.rel_a, "in", idb)[1])

        # 只批准乙收到的那件 → 第二轮：甲那件 stored，乙那件仍 deferred（完成顺序不对称）
        session.approve_offer(self.b, self.rel_b, ida)
        a2, b2 = self.round(mid_a=ida, mid_b=idb)
        self.assertEqual(a2["mine"], "peer-stored")     # 甲 → 乙 已收妥
        self.assertEqual(a2["peer_done"], "deferred")   # 乙那件被我延后，但我仍答完了它
        self.assertEqual(b2["mine"], "deferred")
        self.assertEqual(b2["peer_done"], "stored")
        self.assertEqual(self.state(self.b, self.rel_b, "in", ida), ("stored", DATA_A))

        # 第三轮：补批准乙那件 → 双向都 stored（同一条连接能承载两方向各一件）
        session.approve_offer(self.a, self.rel_a, idb)
        a3, b3 = self.round(mid_a=ida, mid_b=idb)
        self.assertEqual(a3["mine"], "peer-stored")
        self.assertEqual(b3["mine"], "peer-stored")

        # 终态：两端各自一件入站存了正文，一件出站结清；没有互相吞并
        self.assertEqual(self.state(self.b, self.rel_b, "in", ida), ("stored", DATA_A))
        self.assertEqual(self.state(self.a, self.rel_a, "in", idb), ("stored", DATA_B))
        self.assertEqual(self.state(self.a, self.rel_a, "out", ida)[0], "peer-stored")
        self.assertEqual(self.state(self.b, self.rel_b, "out", idb)[0], "peer-stored")
        # 甲没有乙那件的「入站第二行」，反之亦然（没被复制/串号）
        self.assertEqual(self.a.db.execute(
            "SELECT count(*) c FROM item WHERE rel=? AND side='in'", (self.rel_a,)).fetchone()["c"], 1)
        self.assertEqual(self.b.db.execute(
            "SELECT count(*) c FROM item WHERE rel=? AND side='in'", (self.rel_b,)).fetchone()["c"], 1)


if __name__ == "__main__":
    unittest.main(verbosity=2)
