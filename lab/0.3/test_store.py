"""lab/0.3 store + policy 的单元测试（stdlib unittest）。

python test_store.py
"""
from __future__ import annotations

import hashlib
import json
import sqlite3
import sys
import tempfile
import unittest
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))

from policy import Receiver, utc_plus  # noqa: E402
from store import Store, connect  # noqa: E402

ID = "18b7cee2-1048-43ca-96fb-006c0ba8aaff"
PIN = "b" * 64
BODY = b"abc"


def offer(rev="r1"):
    return json.dumps({"type": "offer", "id": ID, "rev": rev, "size": len(BODY),
                       "sha256": hashlib.sha256(BODY).hexdigest()},
                      separators=(",", ":")).encode()


class Base(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.dir = Path(self.tmp.name)
        self.store = Store(self.dir / "state.sqlite", create=True)
        self.store.add_relationship("rel-1", PIN)
        self.r = Receiver(self.store, "rel-1", ID)

    def tearDown(self):
        try:
            self.store.close()
        except Exception:
            pass
        # 先跑 addCleanup（例如 CardTests 的 peer.close），再删临时目录。
        # Windows 上 sqlite 句柄未关时 TemporaryDirectory.cleanup 会报 WinError 32。
        self.doCleanups()
        self.tmp.cleanup()


class SchemaTests(Base):
    def test_version_and_refuse_legacy(self):
        self.assertEqual(self.store.db.execute("PRAGMA user_version").fetchone()[0], 3)
        legacy = self.dir / "legacy.sqlite"
        db = sqlite3.connect(legacy)
        db.execute("CREATE TABLE binding(peer TEXT PRIMARY KEY)")
        db.commit()
        db.close()
        with self.assertRaises(RuntimeError):
            connect(legacy)

    def test_refuse_existing_new_path(self):
        with self.assertRaises(FileExistsError):
            Store(self.dir / "state.sqlite", create=True)


class LifecycleTests(Base):
    def test_restart_keeps_state(self):
        self.assertEqual(self.r.on_offer(offer()), "defer")
        self.store.close()
        self.store = Store(self.dir / "state.sqlite")
        r2 = Receiver(self.store, "rel-1", ID)
        self.assertEqual(r2.state, "pending")
        self.assertEqual(r2.approve("校样", utc_plus(24)), "local")
        self.assertEqual(r2.state, "approved")

    def test_empty_and_unreceived_are_different(self):
        # 没有这一行 = 没收过；有行且 bytes 为空 = 已见未收
        self.assertIsNone(self.store.item("rel-1", "in", ID))
        self.assertEqual(self.r.on_offer(offer()), "defer")
        row = self.store.item("rel-1", "in", ID)
        self.assertEqual(row["state"], "pending")
        self.assertIsNone(row["bytes"])
        # 零字节正文和未收也能分开
        self.assertEqual(self.r.approve("校样", utc_plus(24)), "local")
        self.assertEqual(self.r.on_offer(offer()), "accept")
        self.assertEqual(self.r.on_bytes(b""), "close")   # 摘要不符
        self.assertIsNone(self.store.item("rel-1", "in", ID)["bytes"])

    def test_empty_payload_is_a_real_commit(self):
        raw = json.dumps({"type": "offer", "id": ID, "rev": "r1", "size": 0,
                          "sha256": hashlib.sha256(b"").hexdigest()},
                         separators=(",", ":")).encode()
        self.assertEqual(self.r.on_offer(raw), "defer")
        self.r.approve("空件", utc_plus(24))
        self.assertEqual(self.r.on_offer(raw), "accept")
        self.assertEqual(self.r.on_bytes(b""), "commit")
        row = self.store.item("rel-1", "in", ID)
        self.assertEqual(row["state"], "stored")
        self.assertEqual(bytes(row["bytes"]), b"")

    def test_conflict_keeps_original(self):
        self.r.on_offer(offer())
        self.r.approve("校样", utc_plus(24))
        self.r.on_offer(offer())
        self.assertEqual(self.r.on_bytes(BODY), "commit")
        self.assertEqual(self.r.on_changed(offer("r2")), "conflict")
        row = self.store.item("rel-1", "in", ID)
        self.assertEqual(json.loads(bytes(row["raw"]))["rev"], "r1")
        self.assertEqual(bytes(row["bytes"]), BODY)
        self.assertTrue(any(e["event"] == "conflict" for e in self.store.events("rel-1", ID)))

    def test_revoke_does_not_erase_stored(self):
        self.r.on_offer(offer())
        self.r.approve("校样", utc_plus(24))
        self.r.on_offer(offer())
        self.r.on_bytes(BODY)
        self.assertEqual(self.r.revoke(), "local")
        row = self.store.item("rel-1", "in", ID)
        self.assertEqual(row["state"], "stored")
        self.assertEqual(self.store.grant("rel-1", ID)["state"], "spent")

    def test_revoke_before_body_declines(self):
        self.r.on_offer(offer())
        self.r.approve("校样", utc_plus(24))
        self.r.on_offer(offer())
        self.r.revoke()
        self.assertEqual(self.r.state, "revoked")
        self.assertEqual(self.r.on_bytes(BODY), "decline")
        self.assertIsNone(self.store.item("rel-1", "in", ID)["bytes"])

    def test_digest_mismatch_no_write(self):
        self.r.on_offer(offer())
        self.r.approve("校样", utc_plus(24))
        self.r.on_offer(offer())
        self.assertEqual(self.r.on_bytes(b"abd"), "close")
        self.assertIsNone(self.store.item("rel-1", "in", ID)["bytes"])
        self.assertEqual(self.store.count_commits("rel-1", ID), 0)

    def test_no_window_means_close(self):
        self.r.on_offer(offer())
        self.r.approve("校样", utc_plus(24))
        self.assertEqual(self.r.on_bytes(BODY), "close")   # 没发 accept 就送正文

    def test_drop_keeps_approval_but_ends_window(self):
        self.r.on_offer(offer())
        self.r.approve("校样", utc_plus(24))
        self.assertEqual(self.r.on_offer(offer()), "accept")
        self.assertEqual(self.r.drop(), "offline")
        self.assertEqual(self.r.state, "approved")
        self.assertEqual(self.r.on_bytes(BODY), "close")
        self.assertIsNone(self.store.reserved("rel-1", ID))

    def test_frozen_relationship_stops(self):
        self.r.on_offer(offer())
        self.r.approve("校样", utc_plus(24))
        self.assertEqual(self.r.pin_changed(), "stop")
        self.assertEqual(self.r.state, "approved")   # 旧事实还在
        self.assertEqual(self.r.on_offer(offer()), "stop")

    def test_hide_blocks_receipt(self):
        self.r.on_offer(offer())
        self.r.approve("校样", utc_plus(24))
        self.r.on_offer(offer())
        self.r.on_bytes(BODY)
        self.assertEqual(self.r.ack(), "receipt")
        self.r.hide()
        self.assertEqual(self.r.ack(), "stop")
        self.assertEqual(self.r.on_offer(offer()), "decline")

    def test_full_at_commit_time_declines(self):
        self.r.on_offer(offer())
        self.r.approve("校样", utc_plus(24))
        self.r.on_offer(offer())
        self.r.set_full()
        self.assertEqual(self.r.on_bytes(BODY), "decline")
        self.assertEqual(self.r.state, "approved")


class BudgetTests(Base):
    def test_reservation_is_exclusive(self):
        self.r.on_offer(offer())
        self.r.approve("校样", utc_plus(24))
        self.r.on_offer(offer())
        self.assertIsNotNone(self.store.reserved("rel-1", ID))
        with self.assertRaises(sqlite3.IntegrityError):
            self.store.reserve("another-session", "rel-1", ID, 3, utc_plus(1))

    def test_drop_releases_reservation(self):
        self.r.on_offer(offer())
        self.r.approve("校样", utc_plus(24))
        self.r.on_offer(offer())
        self.r.drop()
        self.assertIsNone(self.store.reserved("rel-1", ID))
        self.assertEqual(self.r.on_offer(offer()), "accept")   # 可以再次占位


class MigrationTests(unittest.TestCase):
    """lab 0.2 的 state.sqlite → lab 0.3 新库；只读旧库，不复制旧放行。"""

    def test_migrate_02(self):
        import migrate_02
        with tempfile.TemporaryDirectory() as d:
            d = Path(d)
            old = d / "old.sqlite"
            db = sqlite3.connect(old)
            db.executescript("""
                CREATE TABLE binding(peer TEXT PRIMARY KEY);
                CREATE TABLE items(side TEXT, id TEXT, raw TEXT NOT NULL, data BLOB,
                                   status TEXT NOT NULL, PRIMARY KEY(side,id));
                CREATE TABLE allowed(id TEXT PRIMARY KEY, raw TEXT NOT NULL);
                CREATE TABLE log(at_time TEXT DEFAULT CURRENT_TIMESTAMP, id TEXT, event TEXT);
            """)
            db.execute("INSERT INTO binding VALUES(?)", (PIN,))
            raw = offer().decode()
            db.execute("INSERT INTO items VALUES('in',?,?,?,'stored')", (ID, raw, BODY))
            db.execute("INSERT INTO items VALUES('out',?,?,?,'peer-stored')",
                       ("11111111-1111-4111-8111-111111111111", raw, BODY))
            db.execute("INSERT INTO allowed VALUES(?,?)", (ID, raw))
            db.execute("INSERT INTO log(id,event) VALUES(?,?)", (ID, "stored"))
            db.commit()
            db.close()

            new = d / "new.sqlite"
            stats = migrate_02.migrate(old, new)
            self.assertEqual(stats["items"], 2)
            self.assertEqual(stats["allowed_dropped"], 1)

            s = Store(new)
            rel = s.db.execute("SELECT rel FROM relationship").fetchone()["rel"]
            self.assertEqual(s.db.execute("SELECT COUNT(*) FROM item").fetchone()[0], 2)
            self.assertEqual(s.db.execute("SELECT COUNT(*) FROM grant_record").fetchone()[0], 0)
            self.assertGreaterEqual(s.db.execute("SELECT COUNT(*) FROM evidence").fetchone()[0], 1)
            row = s.item(rel, "in", ID)
            self.assertEqual(row["state"], "stored")
            self.assertEqual(bytes(row["bytes"]), BODY)
            s.close()
            with self.assertRaises(FileExistsError):
                migrate_02.migrate(old, new)   # 不覆盖已有新库


if __name__ == "__main__":
    unittest.main(verbosity=2)
