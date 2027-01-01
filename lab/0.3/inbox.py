"""Local lab3 driver. New node directories, synthetic data, loopback only."""

import argparse
import asyncio
import json
import os
import sqlite3
import sys
from pathlib import Path

import contact
import direct
import session
from policy import Receiver, utc_plus
from store import Store
from wire import MAX, control, digest, identifier, mark, require


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--root", type=Path, required=True)
    subs = p.add_subparsers(dest="action", required=True)
    subs.add_parser("init")
    card = subs.add_parser("card")
    card.add_argument("name")
    card.add_argument("purpose")
    card.add_argument("--port", action="append", type=int, default=[])
    pair = subs.add_parser("pair")
    for key in ("own", "card", "cert", "card_hash", "fingerprint"):
        pair.add_argument(key)
    for name in (
        "enable",
        "disable",
        "freeze",
        "list",
        "gaps",
        "inspect",
        "text",
        "file",
        "approve",
        "deny",
        "revoke",
        "stop",
        "export",
        "listen",
        "connect",
    ):
        c = subs.add_parser(name)
        c.add_argument("rel", type=identifier)
        if name in ("enable", "disable", "listen", "connect"):
            c.add_argument("port", type=int)
        if name in ("listen", "connect"):
            c.add_argument("--send", type=identifier)
            c.add_argument("--retry", action="store_true")
        if name in ("text", "file"):
            c.add_argument("value")
            c.add_argument("--reply-to", type=identifier)
        if name in ("approve", "deny", "revoke", "stop", "export", "inspect"):
            c.add_argument("id", type=identifier)
        if name == "approve":
            c.add_argument("purpose")
        if name == "export":
            c.add_argument("dest", type=Path)
    for name in ("handoff-export", "handoff-inspect", "handoff-import"):
        h = subs.add_parser(name)
        if name == "handoff-export":
            h.add_argument("dest", type=Path)
        else:
            h.add_argument("bundle", type=Path)
        if name == "handoff-import":
            h.add_argument("dest", type=Path)
    a = p.parse_args()
    root, op = a.root, a.action
    if op == "handoff-inspect":
        import handoff

        info = handoff.inspect_bundle(a.bundle)
        return {"version": info["manifest"]["version"], "counts": info["manifest"]["counts"]}
    if op == "handoff-import":
        import handoff

        return handoff.import_bundle(a.bundle, a.dest)
    if op == "init":
        root.mkdir(mode=0o700)
    with Store(root / "state.sqlite", create=op == "init") as st:
        if op == "handoff-export":
            import handoff

            return handoff.export_bundle(st, a.dest)
        if op == "init":
            return {"state": "initialized"}
        if op == "card":
            return contact.issue(st, a.name, a.purpose, [("127.0.0.1", q) for q in a.port])
        if op == "pair":
            return {"rel": contact.pair(st, a.own, a.card, a.cert, a.card_hash, a.fingerprint)}
        rel = a.rel
        require(st.relationship(rel), "unknown relation")
        if op == "gaps":
            try:
                rows = st.db.execute(
                    "SELECT side,id,kind,state,reply_ref,why,rev,stopped "
                    "FROM handoff_gap WHERE rel=? ORDER BY rowid", (rel,)
                ).fetchall()
            except sqlite3.OperationalError:
                rows = []
            return {"gaps": [dict(r) for r in rows]}
        if op == "list":
            rows = st.db.execute(
                "SELECT side,raw,state,stopped FROM item WHERE rel=? ORDER BY rowid", (rel,)
            )
            return {
                "items": [
                    dict(
                        control(r["raw"]),
                        side=r["side"],
                        state=r["state"],
                        stopped=bool(r["stopped"]),
                    )
                    for r in rows
                ]
            }
        if op == "inspect":
            return {"events": st.events(rel, a.id), "attempts": st.attempts(rel, a.id)}
        if op == "freeze":
            st.freeze(rel)
            return {"state": st.relationship(rel)["phase"]}
        if op in ("listen", "connect"):
            outcome = asyncio.run(
                direct.run(
                    st,
                    rel,
                    op == "listen",
                    "127.0.0.1",
                    a.port,
                    a.send,
                    a.retry,
                    ready=lambda: print("listening", a.port, file=sys.stderr, flush=True),
                )
            )
            return {"state": outcome, "item_id": a.send}
        if op in ("stop", "revoke", "deny"):
            if op == "stop":
                require(st.item(rel, "out", a.id), "missing item")
                st.set_stopped(rel, "out", a.id)
            else:
                require(st.item(rel, "in", a.id), "missing item")
                getattr(Receiver(st, rel, a.id), op)()
            return {"action": op, "item_id": a.id}
        contact.credentials(st, rel)
        if op in ("enable", "disable"):
            contact.endpoint(st, rel, "127.0.0.1", a.port, op == "enable")
            return {"action": op, "port": a.port}
        if op in ("text", "file"):
            value = a.value
            if op == "file":
                with Path(value).open("rb") as f:
                    value = f.read(MAX + 1)
            k = session.stage(st, rel, "message" if op == "text" else "offer", value, a.reply_to)
            return {"state": "ready", "item_id": k}
        if op == "approve":
            r = Receiver(st, rel, a.id)
            require(r.approve(a.purpose, utc_plus(24)) == "local", "not pending")
            return {"state": r.state, "item_id": a.id}
        if op == "export":
            row = st.item(rel, "in", a.id)
            require(row and row["state"] == "stored" and row["kind"] == "offer")
            require(digest(row["bytes"]) == control(row["raw"])["sha256"])
            require(a.dest.suffix == ".bin" and not a.dest.is_symlink())
            with a.dest.open("xb") as f:
                f.write(row["bytes"])
            return {"sha256": digest(row["bytes"])}


if __name__ == "__main__":
    os.umask(0o077)
    from websockets.exceptions import WebSocketException

    try:
        print(json.dumps(main(), ensure_ascii=True))
        mark("process.exit")
    except Exception as e:
        code = (
            5
            if isinstance(e, (sqlite3.Error, FileNotFoundError, FileExistsError))
            else (4 if isinstance(e, (OSError, TimeoutError, WebSocketException)) else 3)
        )
        print(json.dumps({"error": type(e).__name__, "detail": str(e)}), file=sys.stderr)
        raise SystemExit(code)
