"""lab/n2-deposit 单元测试（stdlib unittest）。python test_deposit.py"""
from __future__ import annotations

import sqlite3
import sys
import tempfile
import unittest
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))

import deposit as d  # noqa: E402

NOW = 1_800_000_000


class Base(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.keeper = Path(self.tmp.name) / "keeper"
        d.init_keeper(self.keeper)
        self.r_priv, self.r_pub = d.new_keypair()

    def tearDown(self):
        self.tmp.cleanup()

    def put(self, payload=b"hello offline", expires=NOW + 3600, purpose="校样复核"):
        return d.deposit(self.keeper, payload, self.r_pub, expires, purpose, now=NOW)


class RoundTrip(Base):
    def test_deposit_list_take(self):
        t = self.put(b"invite for R")
        meta = d.list_deposits(self.keeper, now=NOW)
        self.assertEqual(len(meta), 1)
        self.assertEqual(meta[0]["ticket"], t)
        self.assertEqual(meta[0]["size"], len(b"invite for R"))
        self.assertEqual(meta[0]["purpose"], "校样复核")
        self.assertEqual(meta[0]["state"], "deposited")
        # 保管者看到的字段里没有内容
        self.assertNotIn("blob", meta[0])
        self.assertNotIn(b"invite for R", str(meta).encode())
        got = d.take(self.keeper, t, self.r_priv, now=NOW + 10)
        self.assertEqual(got, b"invite for R")
        # 取到 = claimed（租约中），confirm 后才 taken
        self.assertEqual(d.list_deposits(self.keeper, now=NOW + 10)[0]["state"], "claimed")
        self.assertEqual(d.confirm(self.keeper, t, now=NOW + 11), "confirmed")
        self.assertEqual(d.list_deposits(self.keeper, now=NOW + 11)[0]["state"], "taken")

    def test_second_take_is_taken_after_confirm(self):
        t = self.put()
        d.take(self.keeper, t, self.r_priv, now=NOW)
        d.confirm(self.keeper, t, now=NOW + 1)
        with self.assertRaises(d.Taken):
            d.take(self.keeper, t, self.r_priv, now=NOW + 2)

    def test_take_is_recoverable_until_confirm(self):
        # N2 下一轮：取件后、落盘前退出 —— 租约内重取同一内容
        t = self.put(b"after crash")
        first = d.take(self.keeper, t, self.r_priv, now=NOW)
        again = d.take(self.keeper, t, self.r_priv, now=NOW + 5)
        self.assertEqual(first, again)
        self.assertEqual(d.confirm(self.keeper, t, now=NOW + 6), "confirmed")

    def test_confirm_is_idempotent(self):
        t = self.put()
        d.take(self.keeper, t, self.r_priv, now=NOW)
        self.assertEqual(d.confirm(self.keeper, t, now=NOW + 1), "confirmed")
        self.assertEqual(d.confirm(self.keeper, t, now=NOW + 2), "already")

    def test_confirm_before_take_is_refused(self):
        t = self.put()
        with self.assertRaises(d.NotTaken):
            d.confirm(self.keeper, t, now=NOW)

    def test_lease_expiry_still_recoverable(self):
        t = self.put(b"lease")
        d.take(self.keeper, t, self.r_priv, now=NOW)
        # 租约过期后再来：仍可重领（没有被别人拿走）
        self.assertEqual(d.take(self.keeper, t, self.r_priv, now=NOW + d.LEASE + 1), b"lease")

    def test_two_deposits_are_independent(self):
        a = self.put(b"a")
        b = self.put(b"b")
        self.assertNotEqual(a, b)
        self.assertEqual(d.take(self.keeper, b, self.r_priv, now=NOW), b"b")
        self.assertEqual(d.take(self.keeper, a, self.r_priv, now=NOW), b"a")


class Failures(Base):
    def test_wrong_key_counts_attempt_but_keeps_deposit(self):
        t = self.put(b"secret")
        _, other_pub = d.new_keypair()
        other_priv, _ = d.new_keypair()
        with self.assertRaises(d.BadKey):
            d.take(self.keeper, t, other_priv, now=NOW)
        meta = d.list_deposits(self.keeper, now=NOW)[0]
        self.assertEqual(meta["state"], "deposited")
        self.assertEqual(meta["attempts"], 1)
        self.assertEqual(d.take(self.keeper, t, self.r_priv, now=NOW), b"secret")

    def test_expired_cannot_be_taken(self):
        t = self.put(expires=NOW + 60)
        with self.assertRaises(d.Expired):
            d.take(self.keeper, t, self.r_priv, now=NOW + 61)
        self.assertEqual(d.list_deposits(self.keeper, now=NOW + 61)[0]["state"], "expired")

    def test_sweep(self):
        self.put(expires=NOW + 10)
        self.put(expires=NOW + 9999)
        self.assertEqual(d.sweep_expired(self.keeper, now=NOW + 11), 1)

    def test_keeper_refuse(self):
        t = self.put()
        d.keeper_refuse(self.keeper, t)
        with self.assertRaises(d.Refused):
            d.take(self.keeper, t, self.r_priv, now=NOW)

    def test_keeper_gone(self):
        t = self.put()
        for p in Path(self.keeper).iterdir():
            p.unlink()
        Path(self.keeper).rmdir()
        with self.assertRaises(d.KeeperGone):
            d.take(self.keeper, t, self.r_priv, now=NOW)

    def test_unknown_ticket(self):
        with self.assertRaises(d.NoSuchTicket):
            d.take(self.keeper, "0" * 32, self.r_priv, now=NOW)

    def test_tampered_blob(self):
        t = self.put(b"secret")
        db = sqlite3.connect(self.keeper / "state.sqlite")
        blob = bytes(db.execute("SELECT blob FROM deposit").fetchone()[0])
        bad = blob[:-1] + bytes([blob[-1] ^ 1])
        db.execute("UPDATE deposit SET blob=?", (bad,))
        db.commit()
        db.close()
        with self.assertRaises(d.BadKey):
            d.take(self.keeper, t, self.r_priv, now=NOW)

    def test_quota_payload_and_full(self):
        with self.assertRaises(d.Quota):
            self.put(b"x" * (d.MAX_PAYLOAD + 1))
        for i in range(d.MAX_ITEMS):
            self.put(b"x")
        with self.assertRaises(d.Quota):
            self.put(b"one more")

    def test_expiry_in_the_past(self):
        with self.assertRaises(d.Expired):
            self.put(expires=NOW - 1)


class LifecycleContract(Base):
    """Dot 复核 77b5911 的 F1/F2/F3 合同（2027-01-01 凝析修）。"""

    def test_expiry_boundary_half_open(self):
        # 期限语义：[created, expires_at) 有效；now == expires_at 即过期
        T = NOW + 60
        with self.assertRaises(d.Expired):
            d.deposit(self.keeper, b"x", self.r_pub, T, "p", now=T)
        t_ok = d.deposit(self.keeper, b"ok", self.r_pub, T, "p", now=T - 1)
        self.assertEqual(d.take(self.keeper, t_ok, self.r_priv, now=T - 1), b"ok")
        t_exp = d.deposit(self.keeper, b"late", self.r_pub, T, "p", now=T - 1)
        with self.assertRaises(d.Expired):
            d.take(self.keeper, t_exp, self.r_priv, now=T)
        by_ticket = {m["ticket"]: m for m in d.list_deposits(self.keeper, now=T)}
        self.assertEqual(by_ticket[t_exp]["state"], "expired")

    def test_sweep_boundary_at_T(self):
        T = NOW + 60
        d.deposit(self.keeper, b"x", self.r_pub, T, "p", now=T - 1)
        self.assertEqual(d.sweep_expired(self.keeper, now=T - 1), 0)
        self.assertEqual(d.sweep_expired(self.keeper, now=T), 1)

    def test_deposit_reclaims_expired_slots(self):
        for _ in range(d.MAX_ITEMS):
            d.deposit(self.keeper, b"x", self.r_pub, NOW + 10, "p", now=NOW)
        with self.assertRaises(d.Quota):
            d.deposit(self.keeper, b"one more", self.r_pub, NOW + 10, "p", now=NOW)
        t = d.deposit(self.keeper, b"fresh", self.r_pub, NOW + 100, "p", now=NOW + 11)
        states = [m["state"] for m in d.list_deposits(self.keeper, now=NOW + 11)]
        self.assertEqual(states.count("deposited"), 1)
        self.assertEqual(states.count("expired"), d.MAX_ITEMS)
        self.assertEqual(d.take(self.keeper, t, self.r_priv, now=NOW + 12), b"fresh")

    def test_duplicate_ticket_is_business_error(self):
        t = d.deposit(self.keeper, b"one", self.r_pub, NOW + 3600, "p", now=NOW, ticket="a" * 32)
        with self.assertRaises(d.AlreadyExists):
            d.deposit(self.keeper, b"two", self.r_pub, NOW + 3600, "p", now=NOW, ticket="a" * 32)
        self.assertEqual(d.take(self.keeper, t, self.r_priv, now=NOW), b"one")


class LeaseContract20270102(Base):
    """2027-01-02 Dot 静态观察：期限与 confirm 的一致性、init_keeper 不偷改 v1。"""

    def test_confirm_after_expires_at_still_closes_claimed(self):
        t = self.put(b"late confirm", expires=NOW + 60)
        d.take(self.keeper, t, self.r_priv, now=NOW + 1)      # claimed
        # 过了 expires_at：sweep 不碰 claimed；confirm 仍可结清
        self.assertEqual(d.sweep_expired(self.keeper, now=NOW + 61), 0)
        self.assertEqual(d.confirm(self.keeper, t, now=NOW + 61), "confirmed")

    def test_claimed_survives_sweep_and_can_be_retaken_after_expiry(self):
        t = self.put(b"still mine", expires=NOW + 60)
        d.take(self.keeper, t, self.r_priv, now=NOW + 1)
        self.assertEqual(d.take(self.keeper, t, self.r_priv, now=NOW + 61), b"still mine")
        self.assertEqual(d.confirm(self.keeper, t, now=NOW + 62), "confirmed")

    def test_init_keeper_refuses_old_schema(self):
        import sqlite3 as sq
        old = Path(self.tmp.name) / "oldkeeper"
        old.mkdir()
        db = sq.connect(old / "state.sqlite")
        db.execute("CREATE TABLE deposit(ticket TEXT PRIMARY KEY)")
        db.execute("PRAGMA user_version=1")
        db.commit(); db.close()
        with self.assertRaises(d.DepositError):
            d.init_keeper(old)
        db = sq.connect(old / "state.sqlite")
        try:
            self.assertEqual(db.execute("PRAGMA user_version").fetchone()[0], 1)  # 没被偷改
        finally:
            db.close()

    def test_init_keeper_is_idempotent_for_v2(self):
        again = d.init_keeper(self.keeper)
        self.assertEqual(again, Path(self.keeper))


if __name__ == "__main__":
    unittest.main(verbosity=2)
