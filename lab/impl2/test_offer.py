# impl2 · 文件 offer 一拍（defer → 离线 approve → 重提 → accept → 正文 → stored）

import asyncio
import socket
import tempfile
import unittest
from pathlib import Path

import cards
import session
from node import Node

DATA = b"id,minute\nA,660\nB,670\n"


def free_port():
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


class OfferTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        root = Path(self.tmp.name)
        self.a = Node(root / "A" / "state.sqlite", create=True)
        self.b = Node(root / "B" / "state.sqlite", create=True)
        self.addCleanup(self.a.close)
        self.addCleanup(self.b.close)
        self.port = free_port()
        self.ca = cards.issue(self.a, "甲", "校样", [("127.0.0.1", self.port)])
        self.cb = cards.issue(self.b, "乙", "校样", [("127.0.0.1", self.port)])
        self.rel_a = cards.bind(self.a, self.ca["own"], Path(self.cb["path"]),
                                Path(self.cb["public"]), self.cb["card_hash"], self.cb["fingerprint"])
        self.rel_b = cards.bind(self.b, self.cb["own"], Path(self.ca["path"]),
                                Path(self.ca["public"]), self.ca["card_hash"], self.ca["fingerprint"])

    def roundtrip(self, data=DATA, mid=None):
        async def main():
            ready = asyncio.Event()
            srv = asyncio.create_task(session.receive_offer_once(
                self.b, self.cb["own"], self.rel_b, "127.0.0.1", self.port, ready=ready.set))
            await asyncio.wait_for(ready.wait(), 5)
            try:
                out = await session.send_offer(self.a, self.ca["own"], self.rel_a,
                                               "127.0.0.1", self.port, data, mid=mid)
            except Exception as exc:
                out = exc
            try:
                got = await asyncio.wait_for(srv, 5)
            except Exception as exc:
                got = exc
            return out, got
        return asyncio.run(main())

    def test_offer_defer_approve_retry_stores(self):
        out, mid = self.roundtrip()
        self.assertEqual(out["state"], "deferred")
        row = self.b.db.execute("SELECT * FROM item WHERE rel=? AND id=?", (self.rel_b, mid)).fetchone()
        self.assertEqual(row["state"], "pending")
        self.assertIsNone(row["bytes"])

        session.approve_offer(self.b, self.rel_b, mid)
        out2, _ = self.roundtrip(mid=mid)
        self.assertEqual(out2["state"], "peer-stored")
        row = self.b.db.execute("SELECT * FROM item WHERE rel=? AND id=?", (self.rel_b, mid)).fetchone()
        self.assertEqual(row["state"], "stored")
        self.assertEqual(bytes(row["bytes"]), DATA)
        a_row = self.a.db.execute("SELECT state FROM item WHERE rel=? AND id=?", (self.rel_a, mid)).fetchone()
        self.assertEqual(a_row["state"], "peer-stored")

    def test_revoke_leads_to_decline(self):
        out, mid = self.roundtrip()
        self.assertEqual(out["state"], "deferred")
        session.revoke_offer(self.b, self.rel_b, mid)
        out2, _ = self.roundtrip(mid=mid)
        self.assertEqual(out2["state"], "declined")
        self.assertEqual(self.b.db.execute(
            "SELECT state FROM item WHERE rel=? AND id=?", (self.rel_b, mid)).fetchone()[0], "revoked")

    def test_retry_without_approval_stays_deferred(self):
        out, mid = self.roundtrip()
        self.assertEqual(out["state"], "deferred")
        out2, _ = self.roundtrip(mid=mid)
        self.assertEqual(out2["state"], "deferred")


if __name__ == "__main__":
    unittest.main(verbosity=2)
