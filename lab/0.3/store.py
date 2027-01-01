"""Conduit Inbox lab 0.3 — local facts on SQLite (H1 T1).

一个节点一个库；多段关系按 rel 隔开。表结构来自 H1 schema.sql（user_version=3）。
这里只做持久化，不做网络。所有写操作都在显式短事务里完成。
"""
from __future__ import annotations

import datetime
import sqlite3
from contextlib import contextmanager
from pathlib import Path

SCHEMA_VERSION = 3
SCHEMA_PATH = Path(__file__).with_name("schema.sql")


def utc(ts: datetime.datetime | None = None) -> str:
    if ts is None:
        ts = datetime.datetime.now(datetime.timezone.utc)
    return ts.astimezone(datetime.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def connect(path, *, create: bool = False) -> sqlite3.Connection:
    """打开一个新库（create=True）或已有库；版本不对就拒绝。"""
    p = Path(path)
    if create:
        if p.exists():
            raise FileExistsError(f"{p} 已存在；新库请用新路径")
        p.parent.mkdir(parents=True, exist_ok=True)
        db = sqlite3.connect(p, isolation_level=None, timeout=5)
        db.executescript(SCHEMA_PATH.read_text(encoding="utf-8"))
    else:
        if not p.exists():
            raise FileNotFoundError(p)
        db = sqlite3.connect(p, isolation_level=None, timeout=5)
    db.execute("PRAGMA foreign_keys=ON")
    db.execute("PRAGMA synchronous=FULL")
    db.execute("PRAGMA busy_timeout=5000")
    db.row_factory = sqlite3.Row
    ver = db.execute("PRAGMA user_version").fetchone()[0]
    if ver != SCHEMA_VERSION:
        db.close()
        raise RuntimeError(f"schema version {ver} != {SCHEMA_VERSION}; refusing to use {p}")
    return db


@contextmanager
def tx(db: sqlite3.Connection):
    """短事务：BEGIN IMMEDIATE … COMMIT，出错回滚。"""
    db.execute("BEGIN IMMEDIATE")
    try:
        yield db
    except BaseException:
        db.execute("ROLLBACK")
        raise
    else:
        db.execute("COMMIT")


class Store:
    """一个节点的本地库。所有方法都不开网络、不调用模型。"""

    def __init__(self, path, *, create: bool = False):
        self.path = Path(path)
        self.db = connect(self.path, create=create)

    def close(self):
        self.db.close()

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        self.close()

    # ---------- relationship ----------

    def add_relationship(self, rel, pin, *, phase="active", epoch=1, disclose_stored=1):
        with tx(self.db):
            self.db.execute(
                "INSERT INTO relationship(rel,pin,phase,epoch,disclose_stored) VALUES(?,?,?,?,?)",
                (rel, pin, phase, epoch, disclose_stored),
            )
        return rel

    def relationship(self, rel):
        return self.db.execute("SELECT * FROM relationship WHERE rel=?", (rel,)).fetchone()

    def set_phase(self, rel, phase):
        with tx(self.db):
            self.db.execute("UPDATE relationship SET phase=? WHERE rel=?", (phase, rel))

    def set_disclose(self, rel, disclose_stored):
        with tx(self.db):
            self.db.execute("UPDATE relationship SET disclose_stored=? WHERE rel=?",
                            (disclose_stored, rel))

    def bump_epoch(self, rel):
        with tx(self.db):
            self.db.execute("UPDATE relationship SET epoch=epoch+1 WHERE rel=?", (rel,))

    # ---------- item ----------

    def item(self, rel, side, item_id):
        return self.db.execute(
            "SELECT * FROM item WHERE rel=? AND side=? AND id=?", (rel, side, item_id)
        ).fetchone()

    def insert_item(self, rel, side, item_id, kind, raw: bytes, *, state, bytes_=None, stopped=0):
        with tx(self.db):
            self.db.execute(
                "INSERT INTO item(rel,side,id,kind,raw,bytes,state,stopped) VALUES(?,?,?,?,?,?,?,?)",
                (rel, side, item_id, kind, raw, bytes_, state, stopped),
            )

    def set_state(self, rel, side, item_id, state):
        with tx(self.db):
            cur = self.db.execute(
                "UPDATE item SET state=? WHERE rel=? AND side=? AND id=?",
                (state, rel, side, item_id),
            )
            if cur.rowcount != 1:
                raise KeyError((rel, side, item_id))

    def set_stopped(self, rel, side, item_id, stopped=1):
        with tx(self.db):
            self.db.execute(
                "UPDATE item SET stopped=? WHERE rel=? AND side=? AND id=?",
                (stopped, rel, side, item_id),
            )

    def store_bytes(self, rel, item_id, data: bytes, *, epoch: int):
        """提交：写 bytes、state=stored、花掉许可、释放预留、记证据，同一事务。"""
        with tx(self.db):
            cur = self.db.execute(
                "UPDATE item SET bytes=?, state='stored' WHERE rel=? AND side='in' AND id=? "
                "AND kind='offer' AND state='approved'",
                (data, rel, item_id),
            )
            if cur.rowcount != 1:
                raise ValueError("item not in approved state")
            self.db.execute(
                "UPDATE grant_record SET state='spent' WHERE rel=? AND side='in' AND id=? AND epoch=?",
                (rel, item_id, epoch),
            )
            self.db.execute("DELETE FROM reserved WHERE rel=? AND id=?", (rel, item_id))
            self.db.execute(
                "INSERT INTO evidence(at_utc,rel,side,id,event) VALUES(?,?,'in',?,'stored')",
                (utc(), rel, item_id),
            )

    # ---------- evidence / attempts ----------

    def add_evidence(self, rel, event, *, side=None, item_id=None, attempt_id=None, detail_digest=None):
        with tx(self.db):
            cur = self.db.execute(
                "INSERT INTO evidence(at_utc,rel,side,id,attempt_id,event,detail_digest) "
                "VALUES(?,?,?,?,?,?,?)",
                (utc(), rel, side, item_id, attempt_id, event, detail_digest),
            )
            return cur.lastrowid

    def events(self, rel, item_id=None):
        if item_id is None:
            rows = self.db.execute(
                "SELECT * FROM evidence WHERE rel=? ORDER BY seq", (rel,)
            )
        else:
            rows = self.db.execute(
                "SELECT * FROM evidence WHERE rel=? AND id=? ORDER BY seq", (rel, item_id)
            )
        return [dict(r) for r in rows]

    def count_commits(self, rel, item_id):
        return self.db.execute(
            "SELECT COUNT(*) FROM evidence WHERE rel=? AND id=? AND event='stored'",
            (rel, item_id),
        ).fetchone()[0]

    def add_attempt(self, attempt_id, rel, side, item_id, session_id, adapter, endpoint_ref, outcome):
        with tx(self.db):
            self.db.execute(
                "INSERT INTO attempt(attempt_id,rel,side,id,session_id,adapter,endpoint_ref,outcome) "
                "VALUES(?,?,?,?,?,?,?,?)",
                (attempt_id, rel, side, item_id, session_id, adapter, endpoint_ref, outcome),
            )

    def attempts(self, rel, item_id):
        return [dict(r) for r in self.db.execute(
            "SELECT * FROM attempt WHERE rel=? AND id=?", (rel, item_id))]

    # ---------- grants ----------

    def grant(self, rel, item_id):
        return self.db.execute(
            "SELECT * FROM grant_record WHERE rel=? AND side='in' AND id=?", (rel, item_id)
        ).fetchone()

    def put_grant(self, rel, item_id, *, epoch, raw_digest, until_utc, purpose, state="live"):
        with tx(self.db):
            self.db.execute(
                "INSERT INTO grant_record(rel,side,id,epoch,raw_digest,until_utc,purpose,state) "
                "VALUES(?,'in',?,?,?,?,?,?)",
                (rel, item_id, epoch, raw_digest, until_utc, purpose, state),
            )

    def set_grant_state(self, rel, item_id, state):
        with tx(self.db):
            self.db.execute(
                "UPDATE grant_record SET state=? WHERE rel=? AND side='in' AND id=?",
                (state, rel, item_id),
            )

    # ---------- budget ----------

    def reserve(self, session_id, rel, item_id, n, until_utc):
        """占位：同一写事务里检查后插入；(rel,id) 唯一，抢最后一份时至多一方成功。"""
        with tx(self.db):
            self.db.execute(
                "INSERT INTO reserved(session_id,rel,id,n,until_utc) VALUES(?,?,?,?,?)",
                (session_id, rel, item_id, n, until_utc),
            )

    def release(self, session_id):
        with tx(self.db):
            self.db.execute("DELETE FROM reserved WHERE session_id=?", (session_id,))

    def reserved(self, rel, item_id=None):
        if item_id is None:
            return [dict(r) for r in self.db.execute("SELECT * FROM reserved WHERE rel=?", (rel,))]
        return self.db.execute(
            "SELECT * FROM reserved WHERE rel=? AND id=?", (rel, item_id)).fetchone()
