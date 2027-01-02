# impl2 · 会话层上限实测：8 条应用消息 / 25 秒总时限（OPEN_QUESTIONS #22）

import asyncio
import socket
import tempfile
import unittest
from pathlib import Path

import cards
import frames
import session
from node import Node
from websockets.asyncio.client import connect


def free_port():
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


class LimitTests(unittest.TestCase):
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
        self.ca = cards.issue(self.a, "甲", "上限实测", ent)
        self.cb = cards.issue(self.b, "乙", "上限实测", ent)
        self.rel_a = cards.bind(self.a, self.ca["own"], Path(self.cb["path"]), Path(self.cb["public"]),
                                self.cb["card_hash"], self.cb["fingerprint"])
        self.rel_b = cards.bind(self.b, self.cb["own"], Path(self.ca["path"]), Path(self.ca["public"]),
                                self.ca["card_hash"], self.ca["fingerprint"])
        cards.enable_endpoint(self.b, self.rel_b, "127.0.0.1", self.port)

    def client_ctx(self):
        return session._ctx(self.a, self.ca["own"], self.rel_a, listen=False)

    def test_ninth_redelivery_trips_the_round_limit(self):
        """同一条重投 9 次 → 必须撞「应用消息上限」（不被当成第二件、也不能默默收下）。"""
        one = frames.encode({"type": "message", "id": frames.new_id(), "text": "刷一条"}).decode()

        async def main():
            ready = asyncio.Event()
            task = asyncio.create_task(session.receive_once(
                self.b, self.cb["own"], self.rel_b, "127.0.0.1", self.port,
                allow=True, ready=ready.set))
            await asyncio.wait_for(ready.wait(), 5)
            async with connect(f"wss://127.0.0.1:{self.port}", ssl=self.client_ctx(),
                               subprotocols=[session.PROTOCOL]) as ws:
                for _ in range(9):
                    await ws.send(one)
                    await asyncio.sleep(0.05)
                await asyncio.sleep(1.0)      # 保持连接，让服务端真的数到第 9 帧
            return await asyncio.wait_for(task, 10)
        with self.assertRaises(session.SessionError) as got:
            asyncio.run(main())
        self.assertIn("application message limit", str(got.exception))

    def test_second_proposal_is_refused_before_the_limit(self):
        """语义边界：一轮只接一件——第二条**不同编号**先被 `second proposal` 拒，
        说明 8 条限额防的是「同一条反复重投」，不是「多件并行」。"""
        async def main():
            ready = asyncio.Event()
            task = asyncio.create_task(session.receive_once(
                self.b, self.cb["own"], self.rel_b, "127.0.0.1", self.port,
                allow=True, ready=ready.set))
            await asyncio.wait_for(ready.wait(), 5)
            async with connect(f"wss://127.0.0.1:{self.port}", ssl=self.client_ctx(),
                               subprotocols=[session.PROTOCOL]) as ws:
                for _ in range(2):
                    await ws.send(frames.encode({"type": "message", "id": frames.new_id(),
                                                 "text": "另一件"}).decode())
                    await asyncio.sleep(0.05)
                await asyncio.sleep(1.0)
            return await asyncio.wait_for(task, 10)
        with self.assertRaises(session.SessionError) as got:
            asyncio.run(main())
        self.assertIn("second proposal in one round", str(got.exception))

    def test_total_timeout_is_enforced(self):
        """对方连上但什么都不发 → 到 TOTAL_TIMEOUT 必须收手，不能永久挂着。"""
        old = session.TOTAL_TIMEOUT
        session.TOTAL_TIMEOUT = 1
        try:
            async def main():
                ready = asyncio.Event()
                task = asyncio.create_task(session.receive_once(
                    self.b, self.cb["own"], self.rel_b, "127.0.0.1", self.port,
                    allow=True, ready=ready.set))
                await asyncio.wait_for(ready.wait(), 5)
                async with connect(f"wss://127.0.0.1:{self.port}", ssl=self.client_ctx(),
                                   subprotocols=[session.PROTOCOL]):
                    await asyncio.sleep(4)
                return await asyncio.wait_for(task, 10)
            with self.assertRaises(asyncio.TimeoutError):
                asyncio.run(main())
        finally:
            session.TOTAL_TIMEOUT = old


if __name__ == "__main__":
    unittest.main(verbosity=2)
