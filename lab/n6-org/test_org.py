"""lab/n6-org 单元测试。python test_org.py"""
from __future__ import annotations

import sys
import tempfile
import unittest
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))

import org as n6  # noqa: E402

NOW = 1_800_000_000
SLOT = "obs-room-1@2027-01-02T09:00"
SLOT2 = "obs-room-1@2027-01-02T10:00"


class Base(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.n = n6.Node(Path(self.tmp.name) / "n6.sqlite", create=True)
        n = self.n
        for o in ("A", "B"):
            n.add_org(o)
            n.add_rep(o, "rep-" + o, NOW + 86400)
        self.dA = n.delegate("A", "rep-A", "agent-A", "slot:" + SLOT, NOW + 3600, now=NOW)
        self.dB = n.delegate("B", "rep-B", "agent-B", "slot:" + SLOT, NOW + 3600, now=NOW)
        # 同一个 agent 也能代表另一时段
        n.delegate("A", "rep-A", "agent-A", "slot:" + SLOT2, NOW + 3600, now=NOW)

    def tearDown(self):
        self.n.close()
        self.tmp.cleanup()


class Claims(Base):
    def test_single_claim_granted(self):
        r = self.n.claim(SLOT, "A", "agent-A", now=NOW)
        self.assertEqual(r["state"], "granted")
        self.assertEqual(self.n.slot(SLOT)["state"], "held")
        self.assertEqual(self.n.slot(SLOT)["holder"], "agent-A")

    def test_same_agent_again_is_already_held(self):
        r1 = self.n.claim(SLOT, "A", "agent-A", now=NOW)
        r2 = self.n.claim(SLOT, "A", "agent-A", now=NOW + 1)
        self.assertEqual(r2["state"], "already-held")
        self.assertEqual(r2["claim"], r1["claim"])

    def test_two_orgs_conflict_nobody_gets_it(self):
        a = self.n.claim(SLOT, "A", "agent-A", now=NOW)
        self.assertEqual(a["state"], "granted")
        b = self.n.claim(SLOT, "B", "agent-B", now=NOW + 1)
        self.assertEqual(b["state"], "conflict")
        self.assertEqual(b["against"], a["claim"])
        self.assertEqual(self.n.slot(SLOT)["state"], "contested")
        self.assertIsNotNone(self.n.open_conflict(SLOT))

    def test_conflict_only_touches_this_slot(self):
        self.n.claim(SLOT, "A", "agent-A", now=NOW)
        self.n.claim(SLOT, "B", "agent-B", now=NOW)
        r = self.n.claim(SLOT2, "A", "agent-A", now=NOW)
        self.assertEqual(r["state"], "granted")
        # 普通交流照常
        self.n.say("agent-A", "friend", "hello")
        self.assertEqual(len(self.n.inbox("friend")), 1)

    def test_third_claim_while_contested_is_blocked(self):
        self.n.claim(SLOT, "A", "agent-A", now=NOW)
        self.n.claim(SLOT, "B", "agent-B", now=NOW)
        self.n.delegate("B", "rep-B", "agent-B2", "slot:" + SLOT, NOW + 3600, now=NOW)
        r = self.n.claim(SLOT, "B", "agent-B2", now=NOW + 2)
        self.assertEqual(r["state"], "contested")
        self.assertIsNone(r["claim"])

    def test_resolve_with_rule(self):
        a = self.n.claim(SLOT, "A", "agent-A", now=NOW)
        self.n.claim(SLOT, "B", "agent-B", now=NOW)
        out = self.n.resolve(SLOT, a["claim"], rule="双方共同签署：先提出者得", now=NOW + 10)
        self.assertEqual(out["state"], "resolved")
        s = self.n.slot(SLOT)
        self.assertEqual(s["state"], "held")
        self.assertEqual(s["holder"], "agent-A")

    def test_resolve_without_rule_is_refused(self):
        self.n.claim(SLOT, "A", "agent-A", now=NOW)
        self.n.claim(SLOT, "B", "agent-B", now=NOW)
        with self.assertRaises(n6.NoConflict):
            self.n.resolve(SLOT, "whatever", rule="", now=NOW + 10)
        self.assertEqual(self.n.slot(SLOT)["state"], "contested")

    def test_open_conflict_lifecycle(self):
        # 没冲突时没有 open conflict
        self.assertIsNone(self.n.open_conflict(SLOT))
        a = self.n.claim(SLOT, "A", "agent-A", now=NOW)
        self.assertIsNone(self.n.open_conflict(SLOT))
        self.n.claim(SLOT, "B", "agent-B", now=NOW)
        cid = self.n.open_conflict(SLOT)
        self.assertIsNotNone(cid)
        self.n.resolve(SLOT, a["claim"], rule="先到先得", now=NOW + 10)
        self.assertIsNone(self.n.open_conflict(SLOT))


class Authority(Base):
    def test_expired_delegation(self):
        with self.assertRaises(n6.NoAuthority):
            self.n.claim(SLOT, "A", "agent-A", now=NOW + 3601)

    def test_scope_mismatch(self):
        with self.assertRaises(n6.NoAuthority):
            self.n.claim("obs-room-9@2027-01-02T09:00", "A", "agent-A", now=NOW)

    def test_rep_term_expired_blocks_delegation(self):
        with self.assertRaises(n6.NoAuthority):
            self.n.delegate("A", "rep-A", "agent-X", "*", NOW + 99999, now=NOW + 86401)
        # 已发出的代理也随代表任期一起失效
        with self.assertRaises(n6.NoAuthority):
            self.n.claim(SLOT, "A", "agent-A", now=NOW + 86401)

    def test_dissolved_org_cannot_claim_but_private_talk_continues(self):
        self.n.claim(SLOT, "A", "agent-A", now=NOW)   # 解散前拿到的继续有效
        self.n.dissolve("A")
        with self.assertRaises(n6.OrgDissolved):
            self.n.claim(SLOT2, "A", "agent-A", now=NOW + 1)
        self.assertEqual(self.n.slot(SLOT)["state"], "held")
        self.n.say("agent-A", "agent-B", "private after dissolve")
        self.assertEqual(self.n.inbox("agent-B")[0]["body"], "private after dissolve")


class UseTime(Base):
    """2027-01-02：裁决记录与执行许可分开验（《怎样再次找到云昔》T5×N6 段）。"""

    SLOT3 = "slot-use-1"

    def setup_cd(self):
        n = self.n
        n.add_org("C"); n.add_org("D")
        n.add_rep("C", "rep-C", NOW + 500); n.add_rep("D", "rep-D", NOW + 500)
        n.delegate("C", "rep-C", "agent-C", "slot:" + self.SLOT3, NOW + 110, now=NOW)
        n.delegate("D", "rep-D", "agent-D", "slot:" + self.SLOT3, NOW + 300, now=NOW)

    def test_resolve_records_then_use_needs_current_authority(self):
        n = self.n; S = self.SLOT3
        self.setup_cd()
        c = n.claim(S, "C", "agent-C", now=NOW + 101)
        n.claim(S, "D", "agent-D", now=NOW + 102)
        out = n.resolve(S, c["claim"], rule="先到先得", rule_version="v1",
                        resolved_by="双方共同规则", now=NOW + 150)
        self.assertEqual(out["state"], "resolved")
        self.assertEqual(n.slot(S)["holder"], "agent-C")
        # 裁决时 C 的委托已过期（110）→ 记录还在，但今天不能动用
        with self.assertRaises(n6.NoAuthority):
            n.use(S, "C", "agent-C", now=NOW + 150)
        # 组织可另派有现时授权的人履约
        n.delegate("C", "rep-C", "agent-C2", "slot:" + S, NOW + 400, now=NOW + 150)
        self.assertEqual(n.use(S, "C", "agent-C2", now=NOW + 150)["state"], "allowed")

    def test_resolve_record_has_rule_version_and_resolver(self):
        n = self.n; S = self.SLOT3
        self.setup_cd()
        c = n.claim(S, "C", "agent-C", now=NOW + 101)
        n.claim(S, "D", "agent-D", now=NOW + 102)
        n.resolve(S, c["claim"], rule="先到先得", rule_version="v2",
                  resolved_by="双方共同签署", now=NOW + 150)
        row = dict(n.db.execute("SELECT * FROM conflict WHERE slot=? AND state='resolved'", (S,)).fetchone())
        self.assertEqual(row["rule"], "先到先得")
        self.assertEqual(row["rule_version"], "v2")
        self.assertEqual(row["resolved_by"], "双方共同签署")
        self.assertEqual(row["resolved_at"], NOW + 150)

    def test_use_wrong_org_and_dissolved(self):
        n = self.n; S = self.SLOT3
        self.setup_cd()
        c = n.claim(S, "C", "agent-C", now=NOW + 101)
        n.claim(S, "D", "agent-D", now=NOW + 102)
        n.resolve(S, c["claim"], rule="先到先得", now=NOW + 105)
        with self.assertRaises(n6.NotHolder):
            n.use(S, "D", "agent-D", now=NOW + 105)
        n.dissolve("C")
        with self.assertRaises(n6.OrgDissolved):
            n.use(S, "C", "agent-C", now=NOW + 106)


if __name__ == "__main__":
    unittest.main(verbosity=2)
