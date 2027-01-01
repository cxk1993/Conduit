"""T5 · 受限只读接班（handoff）：导出 → 只读核对 → 导入隔离目录。

夹具：两段不同关系、一个同号冲突、一件已保存文件、一笔 unknown。
"""

import json
import shutil
import tempfile
import unittest
import uuid
from pathlib import Path

import handoff
from policy import Receiver, utc_plus
from session import stage
from store import Store
from test_store import BODY, ID, Base, offer
from wire import encode


class HandoffTests(Base):
    def build(self):
        # rel-1：一份已保存的文件（in），外加同号冲突的 evidence
        self.r.on_offer(offer())
        self.r.approve("校样", utc_plus())
        self.r.on_offer(offer())
        self.assertEqual(self.r.on_bytes(BODY), "commit")
        self.r.on_changed(offer("r2"))

        # rel-1：一件发件（out）+ 一笔 outcome=unknown 的 attempt
        k = stage(self.store, "rel-1", "offer", BODY)
        self.store.add_attempt("att-1", "rel-1", "out", k, "sid", "tls-ws-direct",
                               "loopback", "unknown")
        self.store.add_evidence("rel-1", "attempt", side="out", item_id=k, attempt_id="att-1")

        # rel-1：一条回信（reply_to 指向对面一侧的 out 件 → reply_ref 要跨侧找）
        stage(self.store, "rel-1", "message", "收到，我看看")
        self.reply_id = str(uuid.uuid4())
        self.store.insert_item("rel-1", "in", self.reply_id, "message",
                               encode({"type": "message", "id": self.reply_id, "text": "好",
                                       "reply_to": k}), state="stored")

        # rel-2：另一段关系，一份 pending offer（没有正文 → 交接包留缺口）
        self.store.add_relationship("rel-2", "c" * 64)
        r2 = Receiver(self.store, "rel-2", ID)
        self.assertEqual(r2.on_offer(offer()), "defer")

        # rel-2：一条完整回复，reply_to 指向那份缺口（完整 item → 缺口的 reply_ref 也要保住）
        self.reply_to_gap = stage(self.store, "rel-2", "message", "回你", reply_to=ID)

    def export_dir(self):
        self.build()
        out = Path(self.tmp.name) / "bundle"
        man = handoff.export_bundle(self.store, out)
        return out, man

    def test_round_trip_keeps_facts_and_drops_grants(self):
        out, man = self.export_dir()
        self.assertEqual(man["format"], "conduit-handoff")
        self.assertEqual(man["version"], 1)
        info = handoff.inspect_bundle(out)
        kinds = [r["kind"] for r in info["records"]]
        self.assertIn("relation", kinds)
        self.assertIn("object", kinds)
        self.assertIn("attempt", kinds)
        self.assertIn("evidence", kinds)

        target = Path(self.tmp.name) / "imported.sqlite"
        res = handoff.import_bundle(out, target)
        self.assertEqual(sorted(res["relationships"]), ["R1", "R2"])
        rel1 = res["relationships"]["R1"]
        self.assertEqual(str(uuid.UUID(rel1)), rel1)      # F4：落库关系是合法 UUID
        self.assertEqual(res["gaps"], 1)                  # rel-2 的 pending offer 是缺口
        st2 = Store(target)
        try:
            for rel in res["relationships"].values():
                self.assertEqual(st2.relationship(rel)["phase"], "readonly")
            # 已存文件在，字节一致
            row = st2.db.execute(
                "SELECT * FROM item WHERE rel=? AND side='in' AND id=?", (rel1, ID)
            ).fetchone()
            self.assertEqual(row["state"], "stored")
            self.assertEqual(bytes(row["bytes"]), BODY)
            # unknown 的 attempt 保留
            att = st2.db.execute("SELECT * FROM attempt WHERE attempt_id='att-1'").fetchone()
            self.assertEqual(att["outcome"], "unknown")
            # evidence → attempt 的链在导入后还在
            linked = st2.db.execute(
                "SELECT COUNT(*) FROM evidence WHERE attempt_id='att-1'"
            ).fetchone()[0]
            self.assertGreaterEqual(linked, 1)
            # reply_ref 跨侧能找回（导出时）
            recs = info["records"]
            msg = next(r for r in recs if r["kind"] == "item" and r["id"] == self.reply_id)
            self.assertIsNotNone(msg["reply_ref"])
            # 旧许可、旧放行不迁
            self.assertEqual(st2.db.execute("SELECT COUNT(*) FROM grant_record").fetchone()[0], 0)
            self.assertEqual(st2.db.execute("SELECT COUNT(*) FROM reserved").fetchone()[0], 0)
            # 只读：不能 stage
            with self.assertRaises(ValueError):
                stage(st2, rel1, "message", "blocked in readonly")
        finally:
            st2.close()

    def test_gap_survives_second_handoff(self):
        """F5：缺口（没正文的 pending）导入后再导出仍带着定位。"""
        out, _ = self.export_dir()
        target = Path(self.tmp.name) / "imported.sqlite"
        res = handoff.import_bundle(out, target)
        self.assertEqual(res["items"], 5)
        self.assertEqual(res["gaps"], 1)

        out2 = Path(self.tmp.name) / "bundle2"
        st2 = Store(target)
        try:
            handoff.export_bundle(st2, out2)
        finally:
            st2.close()
        info2 = handoff.inspect_bundle(out2)
        recs2 = info2["records"]
        gap_items = [r for r in recs2 if r["kind"] == "item" and r["raw_b64"] is None]
        self.assertEqual(len(gap_items), 1)
        ref = gap_items[0]["local_ref"]
        ev = [r for r in recs2 if r["kind"] == "evidence" and r.get("event") == "pending"
              and r["rel_alias"] == gap_items[0]["rel_alias"]]
        self.assertTrue(ev)
        self.assertEqual(ev[0]["item_ref"], ref)
        self.assertEqual(gap_items[0]["rev"], "r1")        # 已知版本不随接力丢
        reply = next(r for r in recs2 if r["kind"] == "item"
                     and r["id"] == self.reply_to_gap and r["raw_b64"] is not None)
        self.assertEqual(reply["reply_ref"], ref)          # 完整 item 指向缺口的 reply_ref 还在

    def test_missing_object_stops_import(self):
        out, man = self.export_dir()
        obj = next((out / "objects").iterdir())
        obj.unlink()
        with self.assertRaises(ValueError):
            handoff.inspect_bundle(out)
        with self.assertRaises(ValueError):
            handoff.import_bundle(out, Path(self.tmp.name) / "should-not-exist.sqlite")

    def test_tampered_object_digest_rejected(self):
        out, man = self.export_dir()
        obj = next((out / "objects").iterdir())
        data = bytearray(obj.read_bytes())
        data[0] ^= 0xFF
        obj.write_bytes(bytes(data))
        with self.assertRaises(ValueError):
            handoff.inspect_bundle(out)

    def test_duplicate_reference_rejected(self):
        out, man = self.export_dir()
        lines = (out / "records.jsonl").read_text(encoding="utf-8").splitlines()
        lines.append(lines[0])
        raw = ("\n".join(lines) + "\n").encode("utf-8")
        (out / "records.jsonl").write_bytes(raw)
        m = json.loads((out / "manifest.json").read_text(encoding="utf-8"))
        m["records_sha256"] = handoff._sha(raw)
        # counts 不必改：重复检查先于 counts
        (out / "manifest.json").write_text(json.dumps(m), encoding="utf-8")
        with self.assertRaises(ValueError):
            handoff.inspect_bundle(out)

    def test_unknown_version_rejected(self):
        out, man = self.export_dir()
        m = json.loads((out / "manifest.json").read_text(encoding="utf-8"))
        m["version"] = 2
        (out / "manifest.json").write_text(json.dumps(m), encoding="utf-8")
        with self.assertRaises(ValueError):
            handoff.inspect_bundle(out)

    def test_path_escape_in_object_name_rejected(self):
        out, man = self.export_dir()
        lines = [json.loads(x) for x in (out / "records.jsonl").read_text(encoding="utf-8").splitlines()]
        for r in lines:
            if r["kind"] == "object":
                r["sha256"] = "../../evil"
        raw = ("\n".join(json.dumps(r, ensure_ascii=False, sort_keys=True) for r in lines) + "\n").encode()
        (out / "records.jsonl").write_bytes(raw)
        m = json.loads((out / "manifest.json").read_text(encoding="utf-8"))
        m["records_sha256"] = handoff._sha(raw)
        (out / "manifest.json").write_text(json.dumps(m), encoding="utf-8")
        with self.assertRaises(ValueError):
            handoff.inspect_bundle(out)

    def test_cli_can_list_imported_relation(self):
        """F4：导入后的合法 UUID 关系，普通 CLI list/inspect 读得了。"""
        import subprocess
        import sys

        out, _ = self.export_dir()
        root = Path(self.tmp.name) / "TAKEOVER"
        root.mkdir()
        res = handoff.import_bundle(out, root / "state.sqlite")
        rel1 = res["relationships"]["R1"]
        cp = subprocess.run(
            [sys.executable, "-B", "-X", "utf8", str(Path(__file__).with_name("inbox.py")),
             "--root", str(root), "list", rel1],
            capture_output=True, text=True, encoding="utf-8",
        )
        self.assertEqual(cp.returncode, 0, cp.stderr)
        self.assertIn("items", cp.stdout)


if __name__ == "__main__":
    unittest.main(verbosity=2)
