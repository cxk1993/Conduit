"""lab/0.3 n1_route 的单元测试（stdlib unittest）。

python test_n1_route.py
"""
from __future__ import annotations

import socket
import sys
import tempfile
import threading
import unittest
from unittest import mock
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))

import n1_route  # noqa: E402
from n1_route import RouteRefused  # noqa: E402
from store import Store, tx  # noqa: E402

PIN = "b" * 64
REL = "292a9006-3d5e-493b-bf99-ccf31d45bae0"  # 规范 UUID（wire.identifier 要求）


class Base(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.dir = Path(self.tmp.name)
        self.store = Store(self.dir / "state.sqlite", create=True)
        self.store.add_relationship(REL, PIN)
        self._add_endpoint("127.0.0.1", 1, enabled=1)

    def tearDown(self):
        try:
            self.store.db.execute("PRAGMA wal_checkpoint").fetchone()
        except Exception:
            pass
        self.store.close()
        self.tmp.cleanup()

    def _add_endpoint(self, host, port, *, enabled):
        with tx(self.store.db):
            self.store.db.execute(
                "INSERT OR REPLACE INTO endpoint(rel,addr,port,local_scope,enabled) VALUES(?,?,?,?,?)",
                (REL, host, int(port), "loopback", int(enabled)),
            )

    def _enable(self, host, port, enabled=1):
        with tx(self.store.db):
            self.store.db.execute(
                "UPDATE endpoint SET enabled=? WHERE rel=? AND addr=? AND port=?",
                (int(enabled), REL, host, int(port)),
            )

    def _listener(self):
        """本地回环监听，返回 (server, port)；测试结束自动关闭。"""
        srv = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        srv.bind(("127.0.0.1", 0))
        srv.listen(4)
        port = srv.getsockname()[1]
        t = threading.Thread(target=srv.accept, daemon=True)
        t.start()
        self.addCleanup(srv.close)
        return srv, port


class GateTests(Base):
    def test_unlisted_candidate_is_refused_and_recorded(self):
        with self.assertRaises(RouteRefused):
            n1_route.dial(self.store, REL, "127.0.0.1", 59999)
        events = [e["event"] for e in self.store.events(REL)]
        self.assertIn("n1-unlisted", events)
        self.assertEqual(n1_route.report(self.store, REL)["refused"], 1)

    def test_disabled_entry_is_refused(self):
        self._enable("127.0.0.1", 1, enabled=0)
        with self.assertRaises(RouteRefused):
            n1_route.dial(self.store, REL, "127.0.0.1", 1)
        self.assertIn("n1-disabled",
                      [e["event"] for e in self.store.events(REL)])

    def test_frozen_relationship_blocks_even_enabled_route(self):
        self.store.set_phase(REL, "frozen")
        with self.assertRaises(RouteRefused):
            n1_route.dial(self.store, REL, "127.0.0.1", 1)
        self.assertIn("n1-frozen",
                      [e["event"] for e in self.store.events(REL)])

    def test_unknown_relationship_refuses(self):
        with self.assertRaises(Exception):
            n1_route.dial(self.store, "rel-x", "127.0.0.1", 1)


class DialTests(Base):
    def test_enabled_loopback_route_dials_ok(self):
        srv, port = self._listener()
        self._add_endpoint("127.0.0.1", port, enabled=1)
        r = n1_route.dial(self.store, REL, "127.0.0.1", port,
                          deadline_s=5)
        self.assertTrue(r["ok"])
        self.assertEqual(r["outcome"], "ok")
        self.assertGreaterEqual(r["elapsed_ms"], 0)
        rep = n1_route.report(self.store, REL)
        self.assertEqual(rep["denominator"], 1)
        self.assertEqual(rep["ok"], 1)
        self.assertGreaterEqual(rep["avg_ok_ms"], 0)
        self.assertIn(f"127.0.0.1:{port}", rep["routes"])

    def test_closed_port_is_fail_not_refusal(self):
        # 127.0.0.1 上未监听的端口：连接被拒（OSError）→ unreachable，属白名单内失败
        free = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        free.bind(("127.0.0.1", 0))
        port = free.getsockname()[1]
        free.close()
        self._add_endpoint("127.0.0.1", port, enabled=1)
        r = n1_route.dial(self.store, REL, "127.0.0.1", port, deadline_s=2)
        self.assertFalse(r["ok"])
        # Windows 回环对已释放端口可能静默丢包（timeout）或立即拒绝（unreachable），
        # 两者都是白名单内的真实失败，与策略拒绝不同。
        self.assertIn(r["outcome"], ("timeout", "unreachable"))
        rep = n1_route.report(self.store, REL)
        self.assertEqual(rep["denominator"], 1)
        self.assertEqual(rep["fail"], 1)

    def test_queue_after_all_routes_fail(self):
        free = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        free.bind(("127.0.0.1", 0))
        port = free.getsockname()[1]
        free.close()
        self._add_endpoint("127.0.0.1", port, enabled=1)
        n1_route.dial(self.store, REL, "127.0.0.1", port, deadline_s=2)
        self.assertEqual(n1_route.queue(self.store, REL), "queued")
        events = [e["event"] for e in self.store.events(REL)]
        self.assertIn("n1-queue", events)


class PersistenceTests(Base):
    def test_metrics_and_evidence_survive_restart(self):
        srv, port = self._listener()
        self._add_endpoint("127.0.0.1", port, enabled=1)
        n1_route.dial(self.store, REL, "127.0.0.1", port, deadline_s=5)
        self.store.close()
        reopened = Store(self.dir / "state.sqlite")
        rep = n1_route.report(reopened, REL)
        self.assertEqual(rep["ok"], 1)
        self.assertIn("n1-ok", [e["event"] for e in reopened.events(REL)])
        reopened.close()


class L2PublicScopeTests(Base):
    """L2 公网显式段（提案-公网显式段许可路径，四问收敛版 20270102）。"""

    def _l2_ep(self, host, port, enabled=1):
        with tx(self.store.db):
            self.store.db.execute(
                "INSERT OR REPLACE INTO endpoint(rel,addr,port,local_scope,enabled) VALUES(?,?,?,?,?)",
                (REL, host, int(port), "public4", int(enabled)),
            )

    def test_global_ip_on_public4_row_dials_ok_mocked(self):
        # 8.8.8.8 = 公网地址（mock 掉真实 connect，零流量，专注闸逻辑）
        self._l2_ep("8.8.8.8", 59000, enabled=1)
        with mock.patch("socket.create_connection") as mc:
            mc.return_value.__enter__ = lambda s: s
            mc.return_value.getpeername = lambda: ("8.8.8.8", 59000)
            r = n1_route.dial(self.store, REL, "8.8.8.8", 59000, deadline_s=2)
        self.assertTrue(r["ok"])
        self.assertEqual(r["scope"], "public4")

    def test_public_ip_on_loopback_row_is_scope_mismatch(self):
        self._l2_ep("8.8.8.8", 59001, enabled=1)
        # 行声明 loopback 却拨公网 → scope-mismatch（提案：杜绝混用）
        with tx(self.store.db):
            self.store.db.execute(
                "UPDATE endpoint SET local_scope='loopback' WHERE rel=? AND addr=? AND port=?",
                (REL, "8.8.8.8", 59001))
        with self.assertRaises(RouteRefused) as cm:
            n1_route.dial(self.store, REL, "8.8.8.8", 59001, deadline_s=2)
        self.assertIn("scope", str(cm.exception))
        self.assertIn("n1-scope-mismatch",
                      [e["event"] for e in self.store.events(REL)])

    def test_multicast_is_fail_closed_badclass(self):
        with self.assertRaises(RouteRefused):
            n1_route.dial(self.store, REL, "224.0.0.1", 59002)
        self.assertIn("n1-badclass",
                      [e["event"] for e in self.store.events(REL)])

    def test_link_local_is_fail_closed_badclass(self):
        with self.assertRaises(RouteRefused):
            n1_route.dial(self.store, REL, "169.254.1.1", 59003)
        self.assertIn("n1-badclass",
                      [e["event"] for e in self.store.events(REL)])


if __name__ == "__main__":
    unittest.main()
