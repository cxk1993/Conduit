# impl2 · #23 拨号侧 fail-closed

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


class ScopeGateTests(unittest.TestCase):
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
        self.ca = cards.issue(self.a, "甲", "闸门口径", ent)
        self.cb = cards.issue(self.b, "乙", "闸门口径", ent)
        self.rel_a = cards.bind(self.a, self.ca["own"], Path(self.cb["path"]), Path(self.cb["public"]),
                                self.cb["card_hash"], self.cb["fingerprint"])
        self.rel_b = cards.bind(self.b, self.cb["own"], Path(self.ca["path"]), Path(self.ca["public"]),
                                self.ca["card_hash"], self.ca["fingerprint"])

    def test_known_scope_is_dialable(self):
        self.assertEqual(session.assert_dialable(self.a, self.rel_a, "127.0.0.1", self.port), "loopback")

    def test_unknown_scope_refuses_to_dial(self):
        """历史行/接班导入若带未知写法，本端不拨（fail-closed）。"""
        with self.a.txn():
            self.a.db.execute("UPDATE endpoint SET local_scope='private' WHERE rel=? AND port=?",
                              (self.rel_a, self.port))
        with self.assertRaises(session.SessionError) as got:
            asyncio.run(session.send_text(self.a, self.ca["own"], self.rel_a, "127.0.0.1", self.port, "刷一条"))
        self.assertIn("refuse to dial", str(got.exception))

    def test_unrecorded_endpoint_refuses(self):
        with self.assertRaises(session.SessionError):
            session.assert_dialable(self.a, self.rel_a, "127.0.0.1", self.port + 1)


if __name__ == "__main__":
    unittest.main(verbosity=2)
