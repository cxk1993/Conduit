"""T4 · 硬上限 / 未认证并发 / 超时 / 磁盘满（本机回环，合成数据）。

对照 H1 的预算段：控制记录与事件每关系 4096、全节点 16384，最后 10% 留给
在途工作、撤回与收尾；达到硬限就暂停并报告，不静默丢记录。
"""

import asyncio
import sqlite3
import unittest
from unittest.mock import patch

from websockets.asyncio.client import connect
from websockets.asyncio.server import serve as ws_serve

import direct
from policy import Receiver, utc_plus
from store import QuotaExceeded
from test_store import BODY, ID, Base, offer


class RecordCeilingTests(Base):
    def test_hard_ceiling_raises_quota_exceeded(self):
        rel_used, _ = self.store.record_usage("rel-1")
        with patch("store.REL_RECORDS", rel_used + 3):
            for _ in range(3):
                self.store.add_evidence("rel-1", "probe")
            with self.assertRaises(QuotaExceeded):
                self.store.add_evidence("rel-1", "probe")

    def test_admits_stops_at_ninety_percent(self):
        rel_used, _ = self.store.record_usage("rel-1")
        with patch("store.REL_RECORDS", rel_used + 20):
            while self.store.admits("rel-1"):
                self.store.add_evidence("rel-1", "fill")
            self.assertFalse(self.store.admits("rel-1"))
            self.assertEqual(self.r.on_offer(offer()), "decline")
            self.assertIsNone(self.r.row)

    def test_revoke_still_works_in_reserve_band(self):
        self.assertEqual(self.r.on_offer(offer()), "defer")
        self.assertEqual(self.r.approve("校样", utc_plus()), "local")
        rel_used, _ = self.store.record_usage("rel-1")
        with patch("store.REL_RECORDS", rel_used + 20):
            while self.store.admits("rel-1"):
                self.store.add_evidence("rel-1", "fill")
            self.assertFalse(self.store.admits("rel-1"))
            self.r.revoke()
            self.assertEqual(self.r.state, "revoked")
            self.assertEqual(self.store.grant("rel-1", ID)["state"], "revoked")

    def test_freeze_still_works_in_reserve_band(self):
        self.assertEqual(self.r.on_offer(offer()), "defer")
        rel_used, _ = self.store.record_usage("rel-1")
        with patch("store.REL_RECORDS", rel_used + 20):
            while self.store.admits("rel-1"):
                self.store.add_evidence("rel-1", "fill")
            self.store.freeze("rel-1")
            self.assertEqual(self.store.relationship("rel-1")["phase"], "frozen")

    def test_stage_blocked_when_band_entered(self):
        from session import stage

        rel_used, _ = self.store.record_usage("rel-1")
        with patch("store.REL_RECORDS", rel_used + 20):
            while self.store.admits("rel-1"):
                self.store.add_evidence("rel-1", "fill")
            with self.assertRaises(ValueError):
                stage(self.store, "rel-1", "message", "blocked by budget")

    def test_disk_full_rolls_back_commit(self):
        self.r.on_offer(offer())
        self.r.approve("校样", utc_plus())
        self.r.on_offer(offer())  # accept → window open, reserved
        pages = self.store.db.execute("PRAGMA page_count").fetchone()[0]
        self.store.db.execute("PRAGMA max_page_count=%d" % pages)
        with self.assertRaises(sqlite3.OperationalError):
            for _ in range(20000):
                self.store.add_evidence("rel-1", "fill")
        with self.assertRaises(sqlite3.OperationalError):
            self.r.on_bytes(BODY)
        self.assertEqual(self.r.state, "approved")
        self.assertIsNone(self.r.row["bytes"])
        self.assertTrue(self.store.live_grant("rel-1", ID))

    def test_repeated_pending_does_not_consume_reserve_band(self):
        """F1 反例：90% 停新活之后，重复的 pending 回执不再写证据、不吃保留带。"""
        self.assertEqual(self.r.on_offer(offer()), "defer")
        used = self.store.record_usage("rel-1")[0]
        with patch("store.REL_RECORDS", used + 10):
            while self.store.admits("rel-1"):
                self.store.add_evidence("rel-1", "fill")
            before = self.store.record_usage("rel-1")[0]
            for _ in range(20):
                self.assertEqual(self.r.on_offer(offer()), "defer")
            self.assertEqual(self.store.record_usage("rel-1")[0], before)
            self.r.revoke()
            self.assertEqual(self.r.state, "revoked")

    def test_revoke_works_at_hard_ceiling_via_closing_slots(self):
        """F1 反例：到达 100% 硬限之后，撤回仍要走得通（收尾槽位）。"""
        self.assertEqual(self.r.on_offer(offer()), "defer")
        used = self.store.record_usage("rel-1")[0]
        with patch("store.REL_RECORDS", used + 5):
            while self.store.record_room("rel-1"):
                self.store.add_evidence("rel-1", "fill")
            self.assertFalse(self.store.record_room("rel-1"))
            self.r.revoke()
            self.assertEqual(self.r.state, "revoked")
            self.assertGreater(self.store.record_usage("rel-1")[0], used + 5)

    def test_freeze_works_at_hard_ceiling_via_closing_slots(self):
        used = self.store.record_usage("rel-1")[0]
        with patch("store.REL_RECORDS", used + 5):
            while self.store.record_room("rel-1"):
                self.store.add_evidence("rel-1", "fill")
            self.store.freeze("rel-1")
            self.assertEqual(self.store.relationship("rel-1")["phase"], "frozen")


class HandshakeTests(Base):
    def test_unauthenticated_concurrent_handshakes_are_capped(self):
        """F2：TLS 还没完成的连接也计入未认证并发上限；超限的握手失败、连接关闭。"""
        import ssl

        import contact

        own = contact.issue(self.store, "S", "校样", [])["own"]
        folder = self.dir / own

        class Limited(direct.BoundedSSLContext):
            limit = 2
            live = 0

        ctx = Limited(ssl.PROTOCOL_TLS_SERVER)
        ctx.minimum_version = ssl.TLSVersion.TLSv1_3
        ctx.load_cert_chain(folder / "public.pem", folder / "key.pem")

        async def main():
            async def handler(ws):
                await ws.close()

            async with ws_serve(handler, "127.0.0.1", 0, ssl=ctx) as server:
                port = server.sockets[0].getsockname()[1]
                conns = []
                for _ in range(4):
                    reader, writer = await asyncio.open_connection("127.0.0.1", port)
                    conns.append((reader, writer))
                    await asyncio.sleep(0.05)
                self.assertEqual(Limited.live, 2)      # TLS 握手未完成也计数
                closed = 0
                for reader, writer in conns[2:]:       # 后两条被毒化 → 连接被关
                    try:
                        data = await asyncio.wait_for(reader.read(1), timeout=1)
                        closed += 1 if data == b"" else 0
                    except asyncio.TimeoutError:
                        pass
                self.assertEqual(closed, 2)
                for _, writer in conns:
                    writer.close()
                await asyncio.sleep(0.6)
                self.assertEqual(Limited.live, 0)

        asyncio.run(main())

    def test_successful_connections_return_their_slots(self):
        """复核新发现：成功握手的连接关闭后要立刻归还槽位，不靠 GC。"""
        import ssl as _ssl

        import contact

        own = contact.issue(self.store, "S", "校样", [])["own"]
        folder = self.dir / own

        class Limited(direct.BoundedSSLContext):
            limit = 2
            live = 0

        ctx = Limited(_ssl.PROTOCOL_TLS_SERVER)
        ctx.minimum_version = _ssl.TLSVersion.TLSv1_3
        ctx.load_cert_chain(folder / "public.pem", folder / "key.pem")
        cctx = _ssl.create_default_context()
        cctx.check_hostname = False
        cctx.verify_mode = _ssl.CERT_NONE

        async def main():
            async def handler(ws):
                await ws.send("ok")
                await ws.close()

            async with ws_serve(handler, "127.0.0.1", 0, ssl=ctx,
                                create_connection=direct.SlotConnection) as server:
                port = server.sockets[0].getsockname()[1]
                for _ in range(6):          # limit=2，连 6 次都要成
                    async with connect("wss://127.0.0.1:%d" % port, ssl=cctx) as ws:
                        self.assertEqual(await ws.recv(), "ok")
                self.assertEqual(Limited.live, 0)

        asyncio.run(main())

    def test_silent_connection_times_out(self):
        async def main():
            async def handler(ws):
                await ws.close()

            async with ws_serve(
                handler, "127.0.0.1", 0, open_timeout=0.3
            ) as server:
                port = server.sockets[0].getsockname()[1]
                reader, writer = await asyncio.open_connection("127.0.0.1", port)
                try:
                    data = await asyncio.wait_for(reader.read(16), timeout=3)
                    self.assertEqual(data, b"")
                finally:
                    writer.close()

        asyncio.run(main())


if __name__ == "__main__":
    unittest.main(verbosity=2)
