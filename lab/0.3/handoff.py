"""Conduit Inbox lab 0.3 — 受限只读接班（H1 T5）。

导出：manifest.json + records.jsonl + objects/<sha256>
导入：只读隔离库（新目录），保留原件、缺口与未完事项；
      不带私钥、旧许可（grant_record）、旧放行、活跃会话与旧发送资格。
"""
from __future__ import annotations

import base64
import hashlib
import json
import re
import sqlite3
import uuid
from pathlib import Path

from wire import control, digest

FORMAT = "conduit-handoff"
VERSION = 1
HEX64 = re.compile(r"^[0-9a-f]{64}$")
KINDS = ("relation", "item", "object", "attempt", "evidence", "work")

OMISSIONS = [
    {"category": "credentials", "reason": "私钥、证书与联系图不随交接包"},
    {"category": "grants", "reason": "旧许可与旧放行不迁，需接手者重新获得授权"},
    {"category": "endpoints", "reason": "地址与入口不迁"},
    {"category": "contacts", "reason": "联系卡不迁"},
    {"category": "reserved", "reason": "旧会话预留与活跃会话不迁"},
]


def _now() -> str:
    import datetime
    return datetime.datetime.now(datetime.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def _sha(b: bytes) -> str:
    return hashlib.sha256(b).hexdigest()


def export_bundle(store, out, *, source_profile: str = "lab-0.3") -> dict:
    """把一段库里的「获准交接的事实」写进一个空目录。不动原库。"""
    out = Path(out)
    if out.exists():
        raise FileExistsError(f"{out} 已存在；交接包请用空目录")
    out.mkdir(parents=True)
    (out / "objects").mkdir()

    records = []
    alias = {}
    for i, r in enumerate(store.db.execute("SELECT * FROM relationship ORDER BY rel").fetchall(), 1):
        alias[r["rel"]] = f"R{i}"
        records.append({
            "kind": "relation", "local_ref": f"rel:{i}", "rel_alias": alias[r["rel"]],
            "role": "self", "epoch": r["epoch"], "status": r["phase"],
            "verification_note": None,
        })

    items = store.db.execute("SELECT * FROM item ORDER BY rel, side, id").fetchall()
    try:
        gaps = store.db.execute(
            "SELECT rel,side,id,kind,state,reply_ref,why,rev,stopped "
            "FROM handoff_gap ORDER BY rel, side, id"
        ).fetchall()
    except sqlite3.OperationalError:
        gaps = []

    item_ref = {}
    for i, it in enumerate(items, 1):          # 完整 item 与缺口一起先建引用表
        item_ref[(it["rel"], it["side"], it["id"])] = f"item:{i}"
    for k, g in enumerate(gaps, len(items) + 1):
        item_ref[(g["rel"], g["side"], g["id"])] = f"item:{k}"

    for i, it in enumerate(items, 1):
        ref = f"item:{i}"
        m = control(it["raw"])
        object_ref, raw_b64 = None, None
        if it["kind"] == "offer":
            if it["bytes"] is not None:
                object_ref = digest(it["bytes"])
                raw_b64 = base64.b64encode(bytes(it["raw"])).decode("ascii")
        else:
            raw_b64 = base64.b64encode(bytes(it["raw"])).decode("ascii")
        reply_ref = None
        if m.get("reply_to"):
            other = item_ref.get((it["rel"], it["side"], m["reply_to"]))
            if other is None:   # 回信指向对面那一侧：同侧查不到再跨侧找
                other_side = "out" if it["side"] == "in" else "in"
                other = item_ref.get((it["rel"], other_side, m["reply_to"]))
            reply_ref = other
        records.append({
            "kind": "item", "local_ref": ref, "rel_alias": alias[it["rel"]],
            "side": it["side"], "id": it["id"], "type": it["kind"], "rev": m.get("rev"),
            "state": it["state"], "stopped": bool(it["stopped"]),
            "reply_ref": reply_ref, "raw_b64": raw_b64, "object_ref": object_ref,
        })

    # 导入库里可能还留着「缺口」（没正文的 item，见 handoff_gap 表）：再次导出时带上定位
    for k, g in enumerate(gaps, len(items) + 1):
        ref = f"item:{k}"
        gd = dict(g)
        reply_ref = None
        if gd.get("reply_ref"):
            reply_ref = (item_ref.get((gd["rel"], "out", gd["reply_ref"]))
                         or item_ref.get((gd["rel"], "in", gd["reply_ref"])))
        records.append({
            "kind": "item", "local_ref": ref, "rel_alias": alias.get(gd["rel"]),
            "side": gd["side"], "id": gd["id"], "type": gd["kind"], "rev": gd.get("rev"),
            "state": gd["state"], "stopped": bool(gd.get("stopped") or 0),
            "reply_ref": reply_ref, "raw_b64": None, "object_ref": None,
        })

    seen_obj = set()
    for it in items:
        if it["bytes"] is None:
            continue
        sha = digest(it["bytes"])
        if sha in seen_obj:
            continue
        seen_obj.add(sha)
        (out / "objects" / sha).write_bytes(bytes(it["bytes"]))
        purpose = None
        g = store.db.execute(
            "SELECT purpose FROM grant_record WHERE rel=? AND id=?", (it["rel"], it["id"])
        ).fetchone()
        if g:
            purpose = g["purpose"]
        records.append({
            "kind": "object", "local_ref": f"obj:{sha}", "rel_alias": alias.get(it["rel"]),
            "sha256": sha, "size": len(it["bytes"]), "available": True,
            "purpose": purpose, "retention_until": None,
        })

    attempt_ref = {}
    for i, a in enumerate(store.db.execute("SELECT * FROM attempt ORDER BY rowid").fetchall(), 1):
        ref = f"attempt:{i}"
        attempt_ref[a["attempt_id"]] = ref
        records.append({
            "kind": "attempt", "local_ref": ref, "rel_alias": alias.get(a["rel"]),
            "item_ref": item_ref.get((a["rel"], a["side"], a["id"])),
            "attempt_id": a["attempt_id"], "route_class": a["adapter"],
            "outcome": a["outcome"], "body_attempts": a["body_attempts"],
            "last_checked_utc": None,
        })

    for i, e in enumerate(store.db.execute("SELECT * FROM evidence ORDER BY seq").fetchall(), 1):
        records.append({
            "kind": "evidence", "local_ref": f"evidence:{i}", "rel_alias": alias.get(e["rel"]),
            "item_ref": item_ref.get((e["rel"], e["side"], e["id"])) if e["id"] else None,
            "attempt_ref": attempt_ref.get(e["attempt_id"]) if e["attempt_id"] else None,
            "issuer_scope": "local", "event": e["event"], "at_utc": e["at_utc"],
            "detail_digest": e["detail_digest"],
        })

    body = "\n".join(json.dumps(r, ensure_ascii=False, sort_keys=True) for r in records) + "\n"
    raw = body.encode("utf-8")
    (out / "records.jsonl").write_bytes(raw)
    counts = {}
    for r in records:
        counts[r["kind"]] = counts.get(r["kind"], 0) + 1
    manifest = {
        "format": FORMAT, "version": VERSION, "created_utc": _now(),
        "source_profile": source_profile, "counts": counts,
        "records_sha256": _sha(raw), "omissions": OMISSIONS,
    }
    (out / "manifest.json").write_text(
        json.dumps(manifest, ensure_ascii=False, indent=2) + "\n", encoding="utf-8"
    )
    return manifest


def inspect_bundle(path) -> dict:
    """只读核对：版本、数量、摘要、引用、对象完整性。不平就抛 ValueError。"""
    path = Path(path)
    mp = path / "manifest.json"
    if not mp.is_file():
        raise ValueError("manifest.json missing")
    manifest = json.loads(mp.read_text(encoding="utf-8"))
    if manifest.get("format") != FORMAT:
        raise ValueError("unknown format")
    if manifest.get("version") != VERSION:
        raise ValueError("unknown version: %r" % (manifest.get("version"),))
    for key in ("created_utc", "source_profile", "counts", "records_sha256", "omissions"):
        if key not in manifest:
            raise ValueError("manifest missing " + key)

    rp = path / "records.jsonl"
    if not rp.is_file():
        raise ValueError("records.jsonl missing")
    raw = rp.read_bytes()
    if _sha(raw) != manifest["records_sha256"]:
        raise ValueError("records digest mismatch")

    records = [json.loads(line) for line in raw.decode("utf-8").splitlines() if line.strip()]
    seen, counts = set(), {}
    for r in records:
        kind, ref = r.get("kind"), r.get("local_ref")
        if kind not in KINDS:
            raise ValueError("unknown kind %r" % (kind,))
        if not isinstance(ref, str) or not ref or ref in seen:
            raise ValueError("duplicate or bad local_ref")
        seen.add(ref)
        counts[kind] = counts.get(kind, 0) + 1
    if counts != manifest["counts"]:
        raise ValueError("counts mismatch")

    objects = {r["local_ref"]: r for r in records if r["kind"] == "object"}
    by_sha = {r.get("sha256"): r for r in objects.values()}
    for ref, o in objects.items():
        sha = o.get("sha256")
        if not isinstance(sha, str) or not HEX64.match(sha):
            raise ValueError("bad object sha256")
        if o.get("available"):
            f = path / "objects" / sha
            if not f.is_file() or f.is_symlink():
                raise ValueError("object claimed available but missing: " + sha[:12])
            data = f.read_bytes()
            if len(data) != o.get("size") or _sha(data) != sha:
                raise ValueError("object digest/size mismatch: " + sha[:12])
    for r in records:
        if r["kind"] == "item" and r.get("object_ref"):
            if r["object_ref"] not in by_sha:
                raise ValueError("item.object_ref has no object record")

    return {"manifest": manifest, "records": records}


def _rel_uuid(alias: str) -> str:
    """包内代号（R1）→ 合法 UUID（uuid5 派生，确定性）。"""
    return str(uuid.uuid5(uuid.NAMESPACE_URL, "conduit-handoff/" + alias))


def import_bundle(path, target) -> dict:
    """只读导入到新目录的新库里。不带许可、地址、预留。

    关系落库用合法 UUID（由 alias 派生），返回 alias→uuid 映射；
    这样导入之后普通 CLI（list / inspect）也用得了。
    没有 raw_b64 的 item（缺口）保留定位元数据（handoff_gap 表），再次导出仍会带上。
    """
    from store import Store

    info = inspect_bundle(path)
    records = info["records"]
    target = Path(target)
    st = Store(target, create=True)
    rel_map = {}
    attempt_id_by_ref = {r["local_ref"]: r["attempt_id"] for r in records if r["kind"] == "attempt"}
    id_of = {r["local_ref"]: r.get("id") for r in records if r["kind"] == "item"}
    for r in records:
        if r["kind"] == "relation":
            rel_map[r["rel_alias"]] = r
    rel_uuid = {a: _rel_uuid(a) for a in rel_map}
    ref_index = {}    # local_ref -> (rel_uuid, side, id)：完整 item 与缺口都算
    n_items = n_gaps = 0
    try:
        with st.db:
            for alias in rel_map:
                st.db.execute(
                    "INSERT INTO relationship(rel,pin,phase,epoch,disclose_stored) VALUES(?,?,?,?,?)",
                    (rel_uuid[alias], "0" * 64, "readonly", int(rel_map[alias].get("epoch") or 1), 0),
                )
            st.db.execute(
                "CREATE TABLE IF NOT EXISTS handoff_gap (rel TEXT NOT NULL, side TEXT, id TEXT, "
                "kind TEXT, state TEXT, reply_ref TEXT, why TEXT, rev TEXT, stopped INTEGER)"
            )
            for r in records:
                if r["kind"] != "item":
                    continue
                rel = rel_uuid[r["rel_alias"]]
                raw = base64.b64decode(r["raw_b64"]) if r.get("raw_b64") else None
                ref_index[r["local_ref"]] = (rel, r["side"], r["id"])
                if raw is None:
                    n_gaps += 1
                    reply = None
                    if r.get("reply_ref"):
                        reply = id_of.get(r["reply_ref"], r["reply_ref"])
                    st.db.execute(
                        "INSERT INTO handoff_gap(rel,side,id,kind,state,reply_ref,why,rev,stopped) "
                        "VALUES(?,?,?,?,?,?,?,?,?)",
                        (rel, r["side"], r["id"], r["type"], r["state"], reply, "no raw_b64",
                         r.get("rev"), int(bool(r.get("stopped")))),
                    )
                    continue
                obj = r.get("object_ref")
                data = (Path(path) / "objects" / obj).read_bytes() if obj else None
                st.db.execute(
                    "INSERT INTO item(rel,side,id,kind,raw,bytes,state,stopped) "
                    "VALUES(?,?,?,?,?,?,?,?)",
                    (rel, r["side"], r["id"], r["type"], raw, data,
                     r["state"], int(bool(r.get("stopped")))),
                )
                n_items += 1
            for r in records:
                if r["kind"] != "attempt":
                    continue
                idx = ref_index.get(r.get("item_ref"))
                if not idx:
                    continue
                rel, side, iid = idx
                st.db.execute(
                    "INSERT INTO attempt(attempt_id,rel,side,id,session_id,adapter,"
                    "endpoint_ref,outcome,body_attempts) VALUES(?,?,?,?,?,?,?,?,?)",
                    (r["attempt_id"], rel, side, iid, "handoff",
                     r.get("route_class") or "", "handoff", r.get("outcome") or "unknown",
                     int(r.get("body_attempts") or 0)),
                )
            for r in records:
                if r["kind"] != "evidence":
                    continue
                idx = ref_index.get(r.get("item_ref"))
                att_ref = r.get("attempt_ref")
                st.db.execute(
                    "INSERT INTO evidence(at_utc,rel,side,id,attempt_id,event,detail_digest) "
                    "VALUES(?,?,?,?,?,?,?)",
                    (r.get("at_utc") or "", rel_uuid.get(r.get("rel_alias"), ""),
                     idx[1] if idx else None, idx[2] if idx else None,
                     attempt_id_by_ref.get(att_ref) if att_ref else None,
                     r.get("event") or "", r.get("detail_digest")),
                )
    except Exception:
        st.close()
        raise
    st.close()
    return {"imported": str(target), "relationships": rel_uuid,
            "items": n_items, "gaps": n_gaps}
