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


if __name__ == "__main__":
    unittest.main(verbosity=2)
