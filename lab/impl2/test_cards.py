# impl2 · 联系卡与绑定的测试（合成数据，无网络）

import datetime
import json
import tempfile
import unittest
import uuid
from pathlib import Path

import cards
from cards import CardError, decode_card, encode_card
from node import Node


class CardTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        root = Path(self.tmp.name)
        self.a = Node(root / "A" / "state.sqlite", create=True)
        self.addCleanup(self.a.close)
        self.b = Node(root / "B" / "state.sqlite", create=True)
        self.addCleanup(self.b.close)
        self.issued = cards.issue(self.a, "甲", "一次校样复核", [("127.0.0.1", 18443)])
        self.card_path = Path(self.issued["path"])
        self.cert_path = Path(self.issued["public"])

    def card(self):
        return json.loads(self.card_path.read_text(encoding="utf-8"))

    def bind(self, node):
        return cards.bind(node, str(uuid.uuid4()), self.card_path, self.cert_path,
                          self.issued["card_hash"], self.issued["fingerprint"])

    def test_issue_is_self_valid_and_candidates_disabled(self):
        card = decode_card(self.card_path.read_bytes())
        self.assertEqual(card["kind"], "contact-card")
        self.assertEqual(card["purpose"], "一次校样复核")
        self.assertEqual(len(card["entries"]), 1)
        rel = self.bind(self.b)
        row = self.b.db.execute("SELECT * FROM relationship WHERE rel=?", (rel,)).fetchone()
        self.assertEqual(row["phase"], "active")
        ep = self.b.db.execute("SELECT * FROM endpoint WHERE rel=?", (rel,)).fetchone()
        self.assertEqual(ep["enabled"], 0)          # 候选入口，未逐项确认
        self.assertEqual(ep["local_scope"], "loopback")
        cards.enable_endpoint(self.b, rel, "127.0.0.1", 18443)
        self.assertEqual(self.b.db.execute(
            "SELECT enabled FROM endpoint WHERE rel=?", (rel,)).fetchone()[0], 1)

    def test_wrong_digest_or_fingerprint_refused(self):
        with self.assertRaises(CardError):
            cards.bind(self.b, str(uuid.uuid4()), self.card_path, self.cert_path,
                       "f" * 64, self.issued["fingerprint"])
        other = cards.issue(self.a, "甲", "另一次工作", [])
        with self.assertRaises(CardError):
            cards.bind(self.b, str(uuid.uuid4()), self.card_path, Path(other["public"]),
                       self.issued["card_hash"], other["fingerprint"])

    def test_card_consumed_once(self):
        self.bind(self.b)
        with self.assertRaises(CardError):
            self.bind(self.b)

    def test_same_id_different_bytes_stops(self):
        self.bind(self.b)
        forged = dict(self.card())
        forged["purpose"] = "被改过的用途"
        self.card_path.write_bytes(encode_card(forged))
        with self.assertRaises(CardError):          # 摘要先挡住；即使补摘要也会撞同号异文
            cards.bind(self.b, str(uuid.uuid4()), self.card_path, self.cert_path,
                       cards.digest(self.card_path.read_bytes()), self.issued["fingerprint"])

    def test_expired_card_rejected_equal_is_expired(self):
        late = datetime.datetime.now(datetime.timezone.utc) + datetime.timedelta(hours=1)
        c = self.card()
        c["expires"] = late.strftime("%Y-%m-%dT%H:%M:%SZ")
        raw = encode_card(c)
        with self.assertRaises(CardError):
            decode_card(raw, at=late)              # 等于截止点即过期

    def test_shape_rules(self):
        base = self.card()
        bad_cases = {
            "extra field": dict(base, colour="red"),
            "bad v": dict(base, v="1"),
            "zero fingerprint": dict(base, peer_fingerprint="0" * 64),
            "host not IPv4": dict(base, entries=[{"transport": "tls-ws", "host": "localhost", "port": 1}] ),
            "port bool": dict(base, entries=[{"transport": "tls-ws", "host": "127.0.0.1", "port": True}]),
            "transport": dict(base, entries=[{"transport": "carrier-pigeon", "host": "127.0.0.1", "port": 1}]),
            "name too long": dict(base, peer_name="很" * 300),
            "empty purpose": dict(base, purpose="   "),
        }
        for label, card in bad_cases.items():
            with self.subTest(label=label):
                with self.assertRaises(CardError):
                    decode_card(encode_card(card))
        dup = ('{"v":1,"v":1,"kind":"contact-card","card_id":"%s","peer_fingerprint":"%s",'
               '"peer_name":"甲","entries":[],"purpose":"x","expires":"2099-01-01T00:00:00Z"}'
               % (base["card_id"], base["peer_fingerprint"]))
        with self.assertRaises(CardError):         # 重复键
            decode_card(dup.encode("utf-8"))

    def test_freeze_revokes_and_disables(self):
        rel = self.bind(self.b)
        cards.enable_endpoint(self.b, rel, "127.0.0.1", 18443)
        cards.freeze(self.b, rel)
        self.assertEqual(self.b.db.execute(
            "SELECT phase,epoch FROM relationship WHERE rel=?", (rel,)).fetchone()[0], "frozen")
        self.assertEqual(self.b.db.execute(
            "SELECT COUNT(*) FROM endpoint WHERE rel=? AND enabled=1", (rel,)).fetchone()[0], 0)
        self.assertEqual(self.b.db.execute(
            "SELECT state FROM contacts WHERE rel=?", (rel,)).fetchone()[0], "revoked")

    def test_purpose_must_match_our_issued_card(self):
        """对齐 webgpt-ningxi 18：我方发过卡（用途「另一次复核」），收对方「一次校样复核」卡 → 拒。"""
        cards.issue(self.b, "乙", "另一次复核", [])
        with self.assertRaises(CardError):
            self.bind(self.b)

    def test_multi_card_binds_only_against_this_pair(self):
        """#19：本端同时在筹备第二项工作时，purpose 只比「本次那一张」自己的卡。"""
        mine = cards.issue(self.b, "乙", "一次校样复核", [])        # 本次这一对我用的卡
        cards.issue(self.b, "乙", "另一件无关的事", [])             # 同时在筹备的第二项
        a2 = cards.issue(self.a, "甲", "另一件无关的事", [])
        with self.assertRaises(CardError):                          # 拿第二项的卡来绑本次 → 拒
            cards.bind(self.b, mine["own"], Path(a2["path"]), Path(a2["public"]),
                       a2["card_hash"], a2["fingerprint"])
        rel = cards.bind(self.b, mine["own"], self.card_path, self.cert_path,
                         self.issued["card_hash"], self.issued["fingerprint"])
        self.assertTrue(rel)                                        # 本次这对（同用途）照旧成功

    def test_public_entry_needs_explicit_gate_and_is_recorded_as_public(self):
        """汐瑶 T6 发现 #1/#2 的 A2 版：公网段默认拒，显式放行时 local_scope 要记成 public。"""
        import os as _os
        pub = "8.8.8.8"
        with self.assertRaises(CardError):                      # 没开闸 → 一律拒
            cards.issue(self.a, "甲", "公网入口", [(pub, 3443)])
        _os.environ["CONDUIT_ALLOW_PUBLIC"] = "1"
        try:
            got = cards.issue(self.a, "甲", "公网入口", [(pub, 3443)])
            rel = cards.bind(self.b, got["own"], Path(got["path"]), Path(got["public"]),
                             got["card_hash"], got["fingerprint"])
            ep = self.b.db.execute("SELECT local_scope FROM endpoint WHERE rel=? AND port=?",
                                   (rel, 3443)).fetchone()
            self.assertEqual(ep["local_scope"], "public4")      # 命名随提案：private4 / public4
            cards.enable_endpoint(self.b, rel, pub, 3443)
            self.assertEqual(self.b.db.execute(
                "SELECT enabled FROM endpoint WHERE rel=? AND port=?", (rel, 3443)).fetchone()["enabled"], 1)
        finally:
            _os.environ.pop("CONDUIT_ALLOW_PUBLIC", None)

    def test_bind_refuses_public_entry_without_local_gate(self):
        """比丢 13:05 第 3 条：发卡方开了闸，**收方没开闸就不该把公网入口收进表**。"""
        import os as _os
        _os.environ["CONDUIT_ALLOW_PUBLIC"] = "1"
        try:
            got = cards.issue(self.a, "甲", "公网入口", [("8.8.8.8", 3443)])
        finally:
            _os.environ.pop("CONDUIT_ALLOW_PUBLIC", None)
        with self.assertRaises(CardError):        # 我这侧没放行 → 拒绑
            cards.bind(self.b, str(uuid.uuid4()), Path(got["path"]), Path(got["public"]),
                       got["card_hash"], got["fingerprint"])

    def test_odd_address_classes_are_refused(self):
        """比丢第 2 条：组播 / 保留 / 链路本地不能兜成 public 收进来。"""
        for host in ("224.0.0.1", "240.0.0.1", "169.254.1.1"):
            with self.assertRaises(CardError):
                cards.issue(self.a, "甲", "怪地址", [(host, 3443)])


if __name__ == "__main__":
    unittest.main(verbosity=2)
