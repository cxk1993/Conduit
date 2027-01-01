"""Lab3 regression suite. No external network or shared accounts."""

import asyncio
import sqlite3
import threading
from concurrent.futures import ThreadPoolExecutor
from unittest.mock import patch

import contact
import direct
from policy import Receiver, utc_plus
from session import exchange, stage
from store import Store
from test_store import BODY, ID, Base, offer
from wire import control, decode, digest, encode, new_id


class PolicyTests(Base):
    def test_rollback_approval(self):
        self.r.on_offer(offer())
        with patch.object(self.store, "put_grant", side_effect=sqlite3.OperationalError):
            with self.assertRaises(sqlite3.OperationalError):
                self.r.approve("校样", utc_plus())
        self.assertEqual(self.r.state, "pending")
        self.assertIsNone(self.store.grant("rel-1", ID))

    def test_rollback_commit(self):
        self.r.on_offer(offer())
        self.r.approve("校样", utc_plus())
        self.r.on_offer(offer())
        with patch.object(self.store, "add_evidence", side_effect=sqlite3.OperationalError):
            with self.assertRaises(sqlite3.OperationalError):
                self.r.on_bytes(BODY)
        self.assertEqual(self.r.state, "approved")
        self.assertIsNone(self.r.row["bytes"])
        self.assertTrue(self.store.live_grant("rel-1", ID))
        self.r.drop()
        self.assertFalse(self.store.reserved("rel-1"))

    def test_shared_last_three_bytes(self):
        self.store.add_relationship("rel-2", "d" * 64)
        barrier = threading.Barrier(2)

        def compete(rel):
            with Store(self.dir / "state.sqlite") as st:
                r = Receiver(st, rel, ID)
                r.on_offer(offer())
                r.approve("校样", utc_plus())
                barrier.wait(timeout=8)
                return r.on_offer(offer())

        with patch("store.NODE_BYTES", 3), ThreadPoolExecutor(2) as workers:
            self.assertCountEqual(workers.map(compete, ["rel-1", "rel-2"]), ["accept", "decline"])
        self.assertEqual(self.store.db.execute("SELECT SUM(n) FROM reserved").fetchone()[0], 3)

    def test_session_limit(self):
        with (
            direct.slot(self.dir),
            direct.slot(self.dir),
            direct.slot(self.dir),
            direct.slot(self.dir),
        ):
            with self.assertRaises(ValueError), direct.slot(self.dir):
                self.fail("fifth session admitted")

    def test_record_budget(self):
        with patch("store.REL_RECORDS", 2):
            self.assertEqual(self.r.on_offer(offer()), "decline")
            self.assertIsNone(self.r.row)

    def test_zero_bytes(self):
        raw = encode(dict(decode(offer()), size=0, sha256=digest(b"")))
        self.r.on_offer(raw)
        self.r.approve("校样", utc_plus())
        self.assertEqual(self.r.on_offer(raw), "accept")
        self.assertEqual(self.r.on_bytes(b""), "commit")
        self.assertEqual(self.r.row["bytes"], b"")

    def test_wrong_session(self):
        self.r.on_offer(offer())
        self.r.approve("校样", utc_plus())
        self.r.on_offer(offer())
        self.assertFalse(self.store.store_bytes("rel-1", ID, BODY, session_id="elsewhere", epoch=1))
        self.assertTrue(self.store.live_grant("rel-1", ID))

    def test_readonly_cannot_stage(self):
        self.store.set_phase("rel-1", "readonly")
        with self.assertRaises(ValueError):
            stage(self.store, "rel-1", "message", "blocked")

    def test_conflicting_reproposal(self):
        self.r.on_offer(offer())
        self.assertEqual(self.r.on_offer(offer("r2")), "conflict")
        self.assertEqual(self.r.row["raw"], offer())
        self.assertEqual(self.store.events("rel-1")[-1]["detail_digest"], digest(offer("r2")))

    def test_strict_json(self):
        for bad in [
            offer().replace(b'"size":3', b'"size":3,"size":3'),
            offer().replace(b'"size":3', b'"size":true'),
            encode(dict(decode(offer()), extra="no")),
            encode(dict(decode(offer()), size=1048577)),
        ]:
            with self.subTest(bad=bad), self.assertRaises(ValueError):
                control(bad)


class CardTests(Base):
    def setUp(self):
        super().setUp()
        self.own = contact.issue(self.store, "A", "校样", [])["own"]
        self.peer = Store(self.dir / "B" / "state.sqlite", create=True)
        self.addCleanup(self.peer.close)
        self.card = contact.issue(self.peer, "B", "校样", [("127.0.0.1", 18443)])
        folder = self.dir / "B" / self.card["own"]
        self.public = folder / "public.pem"
        self.path = folder / "card.json"

    def bind(self, fp=None, card_hash=None):
        return contact.pair(
            self.store,
            self.own,
            self.path,
            self.public,
            card_hash or self.card["card_hash"],
            fp or self.card["fingerprint"],
        )

    def test_wrong_pin(self):
        with self.assertRaises(ValueError):
            self.bind(fp="0" * 64)
        self.bind()

    def test_replaced(self):
        self.path.write_bytes(self.path.read_bytes() + b" ")
        with self.assertRaises(ValueError):
            self.bind()

    def test_expired(self):
        raw = encode(dict(decode(self.path.read_bytes()), expires="2001-01-01T00:00:00Z"))
        self.path.write_bytes(raw)
        with self.assertRaises(ValueError):
            self.bind(card_hash=digest(raw))

    def test_wrong_purpose(self):
        raw = encode(dict(decode(self.path.read_bytes()), purpose="另一项工作"))
        self.path.write_bytes(raw)
        with self.assertRaises(ValueError):
            self.bind(card_hash=digest(raw))

    def test_consumed(self):
        self.bind()
        with self.assertRaises(ValueError):
            self.bind()
        self.own = contact.issue(self.store, "A", "校样", [])["own"]
        with self.assertRaises(ValueError):
            self.bind()

    def test_endpoint_not_enabled(self):
        rel = self.bind()
        with patch("direct.connect") as dial:
            with self.assertRaisesRegex(ValueError, "disabled"):
                asyncio.run(direct.run(self.store, rel, False, "127.0.0.1", 18443))
            dial.assert_not_called()
        with self.assertRaises(ValueError):
            contact.endpoint(self.store, rel, "127.0.0.1", 18444, True)

    def test_freeze_stops_work(self):
        rel = self.bind()
        key = stage(self.store, rel, "message", "A")
        r = Receiver(self.store, rel, ID)
        r.on_offer(offer())
        self.assertEqual(r.approve("other", utc_plus()), "stop")
        self.assertEqual(r.approve("校样", utc_plus()), "local")
        (self.dir / rel / "peer.pem").write_bytes((self.dir / self.own / "public.pem").read_bytes())
        with self.assertRaises(ValueError):
            contact.credentials(self.store, rel)
        self.assertEqual(self.store.relationship(rel)["phase"], "frozen")
        self.assertEqual(self.store.grant(rel, ID)["state"], "revoked")
        self.assertTrue(self.store.item(rel, "out", key)["stopped"])


class FakeStream:
    def __init__(self, frames):
        self.frames = iter(frames)
        self.sent = []

    async def send(self, data):
        self.sent.append(data)

    async def recv(self):
        return next(self.frames)


class SessionTests(Base):
    def test_stop_before_first_attempt(self):
        k = stage(self.store, "rel-1", "offer", BODY)
        self.store.set_stopped("rel-1", "out", k)
        ws = FakeStream([])
        with self.assertRaises(ValueError):
            asyncio.run(exchange(ws, self.store, "rel-1", k, False, lambda: None))
        self.assertFalse(ws.sent)

    def test_unexpected_body(self):
        with self.assertRaises(ValueError):
            asyncio.run(
                exchange(FakeStream([BODY]), self.store, "rel-1", None, False, lambda: None)
            )
        self.assertEqual(self.r.state, "empty")

    def test_mismatched_receipt(self):
        k = stage(self.store, "rel-1", "message", "A")
        ws = FakeStream(
            [encode(dict(type="receipt", id=new_id(), stage="stored", reply_to=ID)).decode()]
        )
        with self.assertRaises(ValueError):
            asyncio.run(exchange(ws, self.store, "rel-1", k, False, lambda: None))
        self.assertEqual(self.store.item("rel-1", "out", k)["state"], "unknown")

    def test_repeat_accept(self):
        k = stage(self.store, "rel-1", "offer", BODY)
        ws = FakeStream(
            [encode(dict(type="accept", id=new_id(), reply_to=k)).decode() for _ in range(2)]
        )
        with self.assertRaises(ValueError):
            asyncio.run(exchange(ws, self.store, "rel-1", k, False, lambda: None))
        self.assertEqual(ws.sent.count(BODY), 1)
