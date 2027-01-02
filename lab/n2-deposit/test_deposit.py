"""lab/n2-deposit 单元测试（stdlib unittest）。python test_deposit.py

2027-01-02 v3：T(expires_at) / R(recover_until) / H(hard_until) 三期限合同（webgpt 04）。
"""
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

OLD_V2_DDL = """
CREATE TABLE deposit(
 ticket TEXT PRIMARY KEY,
 blob BLOB NOT NULL,
 size INTEGER NOT NULL CHECK(size >= 0),
 expires_at INTEGER NOT NULL,
 purpose TEXT NOT NULL,
 state TEXT NOT NULL CHECK(state IN ('deposited','claimed','taken','expired','refused')),
 created_at INTEGER NOT NULL,
 attempts INTEGER NOT NULL DEFAULT 0,
 claim_until INTEGER NOT NULL DEFAULT 0
) STRICT;
PRAGMA user_version=2;
"""


class Base(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.keeper = Path(self.tmp.name) / "keeper"
        d.init_keeper(self.keeper)
        self.r_priv, self.r_pub = d.new_keypair()

    def tearDown(self):
        self.tmp.cleanup()

    def put(self, payload=b"hello offline", expires=NOW + 3600, purpose="校样复核",
            hard=None, span=d.DEFAULT_RECOVER_SPAN):
        return d.deposit(self.keeper, payload, self.r_pub, expires, purpose, now=NOW,
                         hard_until=(expires + 3600) if hard is None else hard,
                         recover_span=span)

    def meta(self, t):
        return next(m for m in d.list_deposits(self.keeper, now=NOW - 1) if m["ticket"] == t)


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

    def test_recovery_closed_after_R_still_confirmable(self):
        # v3：R 之后 take 抛 RecoveryClosed（仍 claimed），H 之前 confirm 仍可结清
        t = self.put(b"lease", expires=NOW + 5000, hard=NOW + 9000, span=600)
        d.take(self.keeper, t, self.r_priv, now=NOW)               # R = NOW+600
        with self.assertRaises(d.RecoveryClosed):
            d.take(self.keeper, t, self.r_priv, now=NOW + 601)
        self.assertEqual(self.meta(t)["state"], "claimed")
        self.assertEqual(d.confirm(self.keeper, t, now=NOW + 602), "confirmed")

    def test_two_deposits_are_independent(self):
        a = self.put(b"a")
        b = self.put(b"b")
        self.assertNotEqual(a, b)
        self.assertEqual(d.take(self.keeper, b, self.r_priv, now=NOW), b"b")
        self.assertEqual(d.take(self.keeper, a, self.r_priv, now=NOW), b"a")


class Failures(Base):
    def test_wrong_key_counts_attempt_but_keeps_deposit(self):
        t = self.put(b"secret")
        other_priv, _ = d.new_keypair()
        with self.assertRaises(d.BadKey):
            d.take(self.keeper, t, other_priv, now=NOW)
        meta = self.meta(t)
        self.assertEqual(meta["state"], "deposited")
        self.assertEqual(meta["attempts"], 1)
        self.assertEqual(d.take(self.keeper, t, self.r_priv, now=NOW), b"secret")

    def test_expired_cannot_be_taken(self):
        t = self.put(expires=NOW + 60)
        with self.assertRaises(d.Expired) as cm:
            d.take(self.keeper, t, self.r_priv, now=NOW + 61)
        self.assertEqual(cm.exception.reason, "missed")
        self.assertEqual(self.meta(t)["state"], "expired")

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
    """Dot 复核 77b5911 的 F1/F2/F3 合同。"""

    def test_expiry_boundary_half_open(self):
        T = NOW + 60
        H = T + 1000
        with self.assertRaises(d.Expired):
            d.deposit(self.keeper, b"x", self.r_pub, T, "p", now=T, hard_until=H)
        t_ok = d.deposit(self.keeper, b"ok", self.r_pub, T, "p", now=T - 1, hard_until=H)
        self.assertEqual(d.take(self.keeper, t_ok, self.r_priv, now=T - 1), b"ok")
        t_exp = d.deposit(self.keeper, b"late", self.r_pub, T, "p", now=T - 1, hard_until=H)
        with self.assertRaises(d.Expired):
            d.take(self.keeper, t_exp, self.r_priv, now=T)
        by_ticket = {m["ticket"]: m for m in d.list_deposits(self.keeper, now=T)}
        self.assertEqual(by_ticket[t_exp]["state"], "expired")

    def test_sweep_boundary_at_T(self):
        T = NOW + 60
        d.deposit(self.keeper, b"x", self.r_pub, T, "p", now=T - 1, hard_until=T + 1000)
        self.assertEqual(d.sweep_expired(self.keeper, now=T - 1), 0)
        self.assertEqual(d.sweep_expired(self.keeper, now=T), 1)

    def test_deposit_reclaims_expired_slots(self):
        for _ in range(d.MAX_ITEMS):
            d.deposit(self.keeper, b"x", self.r_pub, NOW + 10, "p", now=NOW,
                      hard_until=NOW + 1000)
        with self.assertRaises(d.Quota):
            d.deposit(self.keeper, b"one more", self.r_pub, NOW + 10, "p", now=NOW,
                      hard_until=NOW + 1000)
        t = d.deposit(self.keeper, b"fresh", self.r_pub, NOW + 100, "p", now=NOW + 11,
                      hard_until=NOW + 1000)
        states = [m["state"] for m in d.list_deposits(self.keeper, now=NOW + 11)]
        self.assertEqual(states.count("deposited"), 1)
        self.assertEqual(states.count("expired"), d.MAX_ITEMS)
        self.assertEqual(d.take(self.keeper, t, self.r_priv, now=NOW + 12), b"fresh")

    def test_duplicate_ticket_is_business_error(self):
        t = d.deposit(self.keeper, b"one", self.r_pub, NOW + 3600, "p", now=NOW,
                      ticket="a" * 32, hard_until=NOW + 9000)
        with self.assertRaises(d.AlreadyExists):
            d.deposit(self.keeper, b"two", self.r_pub, NOW + 3600, "p", now=NOW,
                      ticket="a" * 32, hard_until=NOW + 9000)
        self.assertEqual(d.take(self.keeper, t, self.r_priv, now=NOW), b"one")

    def test_init_keeper_refuses_old_schema(self):
        old = Path(self.tmp.name) / "oldkeeper"
        old.mkdir()
        db = sqlite3.connect(old / "state.sqlite")
        db.execute("CREATE TABLE deposit(ticket TEXT PRIMARY KEY)")
        db.execute("PRAGMA user_version=1")
        db.commit(); db.close()
        with self.assertRaises(d.DepositError):
            d.init_keeper(old)
        db = sqlite3.connect(old / "state.sqlite")
        try:
            self.assertEqual(db.execute("PRAGMA user_version").fetchone()[0], 1)
        finally:
            db.close()

    def test_init_keeper_is_idempotent_for_v3(self):
        again = d.init_keeper(self.keeper)
        self.assertEqual(again, Path(self.keeper))


class ContractV3(Base):
    """webgpt 04 合同 §三：同一张 A 票的连续过程 + B–G 反例。"""

    T = NOW + 200
    H = NOW + 300

    def v3(self, payload=b"body", T=None, H=None, span=20):
        return d.deposit(self.keeper, payload, self.r_pub,
                         self.T if T is None else T, "p", now=NOW,
                         hard_until=self.H if H is None else H, recover_span=span)

    def test_A_main_sequence(self):
        t = self.v3()
        with self.assertRaises(d.NotTaken):
            d.confirm(self.keeper, t, now=NOW + 198)                 # 未取 → NotTaken
        self.assertEqual(d.take(self.keeper, t, self.r_priv, now=NOW + 199), b"body")
        self.assertEqual(self.meta(t)["recover_until"], NOW + 219)   # R = min(199+20,300)=219
        self.assertEqual(d.take(self.keeper, t, self.r_priv, now=NOW + 218), b"body")
        self.assertEqual(self.meta(t)["recover_until"], NOW + 219)   # 重取不刷新 R
        with self.assertRaises(d.RecoveryClosed):
            d.take(self.keeper, t, self.r_priv, now=NOW + 219)       # R 到：正文停
        self.assertEqual(self.meta(t)["state"], "claimed")           # 仍是 claimed
        self.assertEqual(d.sweep_expired(self.keeper, now=NOW + 220), 0)
        self.assertEqual(d.confirm(self.keeper, t, now=NOW + 230), "confirmed")  # H 前可结清
        self.assertEqual(d.confirm(self.keeper, t, now=NOW + 231), "already")
        self.assertEqual(d.sweep_expired(self.keeper, now=NOW + 300), 0)  # 不把 taken 抹掉
        self.assertEqual(self.meta(t)["state"], "taken")

    def test_B_no_first_take_by_T(self):
        t = self.v3()
        with self.assertRaises(d.Expired) as cm:
            d.take(self.keeper, t, self.r_priv, now=NOW + 200)       # now == T 即过期
        self.assertEqual(cm.exception.reason, "missed")
        self.assertEqual(self.meta(t)["state"], "expired")

    def test_B_directly_vs_swept_are_same(self):
        t1 = self.v3()
        t2 = self.v3()
        d.sweep_expired(self.keeper, now=NOW + 200)                  # 先扫
        with self.assertRaises(d.Expired):
            d.take(self.keeper, t1, self.r_priv, now=NOW + 200)      # 已扫 → Expired
        with self.assertRaises(d.Expired):
            d.take(self.keeper, t2, self.r_priv, now=NOW + 200)      # 未扫但过期 → Expired
        self.assertEqual(self.meta(t2)["expired_reason"], "missed")

    def test_C_early_claim_R_before_T(self):
        t = self.v3(span=20)
        self.assertEqual(d.take(self.keeper, t, self.r_priv, now=NOW + 120), b"body")
        self.assertEqual(self.meta(t)["recover_until"], NOW + 140)
        with self.assertRaises(d.RecoveryClosed):
            d.take(self.keeper, t, self.r_priv, now=NOW + 140)       # R 到，尽管 T 未到
        self.assertEqual(d.confirm(self.keeper, t, now=NOW + 150), "confirmed")

    def test_D_R_capped_by_H(self):
        # R 被截到 H；在 H 处 confirm / take / sweep 三个独立副本都不能新增成功
        t_take = self.v3(H=NOW + 205)
        self.assertEqual(d.take(self.keeper, t_take, self.r_priv, now=NOW + 199), b"body")
        self.assertEqual(self.meta(t_take)["recover_until"], NOW + 205)
        with self.assertRaises(d.Expired):
            d.take(self.keeper, t_take, self.r_priv, now=NOW + 205)
        t_confirm = self.v3(H=NOW + 205)
        d.take(self.keeper, t_confirm, self.r_priv, now=NOW + 199)
        with self.assertRaises(d.Expired) as cm:
            d.confirm(self.keeper, t_confirm, now=NOW + 205)
        self.assertEqual(cm.exception.reason, "unknown")
        t_sweep = self.v3(H=NOW + 205)
        d.take(self.keeper, t_sweep, self.r_priv, now=NOW + 199)
        self.assertEqual(d.sweep_expired(self.keeper, now=NOW + 205), 1)
        self.assertEqual(self.meta(t_sweep)["state"], "expired")

    def test_E_H_releases_quota_even_without_sweep(self):
        keep = d.MAX_ITEMS
        try:
            d.MAX_ITEMS = 2
            t = self.v3(H=NOW + 205)
            d.take(self.keeper, t, self.r_priv, now=NOW + 199)       # claimed 占一槽
            self.v3()                                                # 第二槽
            with self.assertRaises(d.Quota):
                self.v3()                                            # 满
            d.deposit(self.keeper, b"after H", self.r_pub, NOW + 400, "p", now=NOW + 206,
                      hard_until=NOW + 500, recover_span=10)         # 投递前 sweep 腾出槽
            self.assertEqual(d.sweep_expired(self.keeper, now=NOW + 206), 0)  # 已释放不重复计
        finally:
            d.MAX_ITEMS = keep

    def test_G_confirm_retry_after_taken(self):
        t = self.v3()
        d.take(self.keeper, t, self.r_priv, now=NOW + 199)
        self.assertEqual(d.confirm(self.keeper, t, now=NOW + 200), "confirmed")
        self.assertEqual(d.confirm(self.keeper, t, now=NOW + 250), "already")
        self.assertEqual(d.confirm(self.keeper, t, now=NOW + 500), "already")  # 证据还在 → already

    def test_validation_T_le_H_and_positive_span(self):
        with self.assertRaises(ValueError):
            self.v3(T=NOW + 300, H=NOW + 200)
        with self.assertRaises(ValueError):
            self.v3(span=0)
        with self.assertRaises(ValueError):
            d.deposit(self.keeper, b"x", self.r_pub, self.T, "p", now=NOW)  # 缺 H


class RefuseOrderV3(Base):
    """webgpt 06 §2 / 游击提醒：拒保先按同一事务的有效时间判到期，结果不依赖先没先 sweep。"""

    def test_refuse_after_T_is_expired_missed(self):
        t = d.deposit(self.keeper, b"b", self.r_pub, NOW + 200, "p", now=NOW,
                      hard_until=NOW + 300)
        d.keeper_refuse(self.keeper, t, now=NOW + 250)
        m = self.meta(t)
        self.assertEqual(m["state"], "expired")
        self.assertEqual(m["expired_reason"], "missed")

    def test_refuse_after_H_claimed_is_expired_unknown(self):
        t = d.deposit(self.keeper, b"b", self.r_pub, NOW + 200, "p", now=NOW,
                      hard_until=NOW + 300)
        d.take(self.keeper, t, self.r_priv, now=NOW + 199)
        d.keeper_refuse(self.keeper, t, now=NOW + 300)
        m = self.meta(t)
        self.assertEqual(m["state"], "expired")
        self.assertEqual(m["expired_reason"], "unknown")

    def test_refuse_before_deadline_is_refused(self):
        t = d.deposit(self.keeper, b"b", self.r_pub, NOW + 200, "p", now=NOW,
                      hard_until=NOW + 300)
        d.keeper_refuse(self.keeper, t, now=NOW + 100)
        self.assertEqual(self.meta(t)["state"], "refused")

    def test_refuse_result_independent_of_sweep_order(self):
        a = d.deposit(self.keeper, b"a", self.r_pub, NOW + 200, "p", now=NOW,
                      hard_until=NOW + 300)
        b = d.deposit(self.keeper, b"b", self.r_pub, NOW + 200, "p", now=NOW,
                      hard_until=NOW + 300)
        d.sweep_expired(self.keeper, now=NOW + 250)     # a 先被 sweep
        d.keeper_refuse(self.keeper, a, now=NOW + 250)  # 已 expired → 不动
        d.keeper_refuse(self.keeper, b, now=NOW + 250)  # 未 sweep → 自己判到期
        ma, mb = self.meta(a), self.meta(b)
        self.assertEqual((ma["state"], ma["expired_reason"]), ("expired", "missed"))
        self.assertEqual((mb["state"], mb["expired_reason"]), ("expired", "missed"))


class PurgeReportV3(Base):
    """Dot《N2活动槽与附件留存》：只读清点终态可释放逻辑字节，不删 BLOB。"""

    def test_purge_report_lists_terminal_without_deleting(self):
        t_taken = d.deposit(self.keeper, b"aaaa", self.r_pub, NOW + 200, "p", now=NOW,
                            hard_until=NOW + 300)
        d.take(self.keeper, t_taken, self.r_priv, now=NOW + 199)
        d.confirm(self.keeper, t_taken, now=NOW + 230)
        t_missed = d.deposit(self.keeper, b"bb", self.r_pub, NOW + 200, "p", now=NOW,
                             hard_until=NOW + 300)
        with self.assertRaises(d.Expired):
            d.take(self.keeper, t_missed, self.r_priv, now=NOW + 200)   # Expired(missed)
        t_active = d.deposit(self.keeper, b"cccc", self.r_pub, NOW + 200, "p", now=NOW,
                             hard_until=NOW + 300)
        d.take(self.keeper, t_active, self.r_priv, now=NOW + 199)   # claimed，仍活动

        rep = d.purge_report(self.keeper, now=NOW + 250)
        self.assertEqual(rep["active_slots"], 1)
        self.assertEqual(rep["reclaimable_bytes"], 6)               # 4 + 2
        self.assertEqual(rep["blob_bytes_total"], 10)
        by = {x["ticket"]: x for x in rep["terminal"]}
        self.assertEqual(by[t_taken]["state"], "taken")
        self.assertEqual(by[t_missed]["state"], "expired")
        self.assertEqual(by[t_missed]["expired_reason"], "missed")
        self.assertNotIn(t_active, by)
        # 只读清点：BLOB 一个没少——taken 仍 already、活动票仍能取
        self.assertEqual(d.confirm(self.keeper, t_taken, now=NOW + 251), "already")
        self.assertEqual(d.take(self.keeper, t_active, self.r_priv, now=NOW + 251), b"cccc")


class V2Compat(Base):
    """旧 v2 库：原约定不变（claimed 可一直重取、无 H）；v1 仍拒。"""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.keeper = Path(self.tmp.name) / "oldv2"
        self.keeper.mkdir()
        db = sqlite3.connect(self.keeper / "state.sqlite")
        db.executescript(OLD_V2_DDL)
        db.close()
        self.r_priv, self.r_pub = d.new_keypair()

    def test_v2_keeper_keeps_old_rules(self):
        t = d.deposit(self.keeper, b"old", self.r_pub, NOW + 100, "p", now=NOW)  # v2 签名
        self.assertEqual(d.take(self.keeper, t, self.r_priv, now=NOW + 1), b"old")
        # 旧规则：claimed 时过期（expires_at）也不受限、可重取
        self.assertEqual(d.take(self.keeper, t, self.r_priv, now=NOW + 999), b"old")
        self.assertEqual(d.confirm(self.keeper, t, now=NOW + 1000), "confirmed")
        with self.assertRaises(ValueError):
            d.deposit(self.keeper, b"x", self.r_pub, NOW + 100, "p", now=NOW, hard_until=NOW + 200)


if __name__ == "__main__":
    unittest.main(verbosity=2)
