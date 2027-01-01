"""N2 独立双库顺序模型。票据代表同一份已核实的邀请，不涉及网络或密钥。"""
from contextlib import closing
import os
from pathlib import Path
import sqlite3
import subprocess
import sys
from tempfile import TemporaryDirectory

STAGES = ("get", "write", "queue", "commit", "ack_ingress", "ack_lost", "ack_logged", "done")
EVENT = "relation/in/original-1/v1"


def connect(root, name):
    db = sqlite3.connect(Path(root) / name, timeout=5)
    db.execute("PRAGMA synchronous=FULL")
    return db


def setup(root, n):
    with closing(connect(root, "keeper")) as k, closing(connect(root, "inbox")) as r:
        with k:
            k.execute("""CREATE TABLE hold(
                ticket TEXT PRIMARY KEY, body TEXT, expires INTEGER, state TEXT)""")
            k.executemany("INSERT INTO hold VALUES(?, 'letter', 200, 'open')",
                          [(str(i),) for i in range(n)])
        r.executescript("""
            CREATE TABLE message(id TEXT PRIMARY KEY, body TEXT);
            CREATE TABLE queue(ticket TEXT PRIMARY KEY, event TEXT, status TEXT);
        """)


def stop(phase, stage):
    if phase == stage:
        os._exit(77)


def save(r, ticket, body, phase=None, event=EVENT):
    """同件可有不同票。冲突必须回滚，不能顺便确认一份不同的内容。"""
    with r:
        r.execute("INSERT INTO message VALUES(?,?) ON CONFLICT(id) DO NOTHING",
                  (event, body))
        if r.execute("SELECT body FROM message WHERE id=?", (event,)).fetchone() != (body,):
            raise ValueError("event conflict")
        stop(phase, "write")
        r.execute("INSERT INTO queue VALUES(?,?,'pending') ON CONFLICT(ticket) DO NOTHING",
                  (ticket, event))
        if r.execute("SELECT event FROM queue WHERE ticket=?", (ticket,)).fetchone() != (event,):
            raise ValueError("ticket conflict")
        stop(phase, "queue")
    stop(phase, "commit")


def fetch_one(k, r, phase=None, now=100):
    row = k.execute("""SELECT ticket,body FROM hold WHERE state='open'
                       AND expires>? ORDER BY ticket LIMIT 1""", (now,)).fetchone()
    if row:
        stop(phase, "get")
        save(r, *row, phase=phase)


def settle(k, ticket, now, phase=None):
    """单一保管库，票号永不复用。显式区分已经结清、过期、拒绝、未知。"""
    with k:
        k.execute("""UPDATE hold SET state=CASE WHEN expires<=? THEN 'expired'
                     ELSE 'closed' END, body=NULL WHERE ticket=? AND state='open'""",
                  (now, ticket))
        row = k.execute("SELECT state FROM hold WHERE ticket=?", (ticket,)).fetchone()
        stop(phase, "ack_ingress")
    stop(phase, "ack_lost")
    return row[0] if row else "unknown"


def flush(k, r, phase=None, now=101):
    rows = r.execute("SELECT ticket FROM queue WHERE status='pending'").fetchall()
    for (ticket,) in rows:
        outcome = settle(k, ticket, now, phase)
        with r:
            r.execute("UPDATE queue SET status=? WHERE ticket=? AND status='pending'",
                      (outcome, ticket))
            stop(phase, "ack_logged")
        stop(phase, "done")


def worker(root, phase):
    with closing(connect(root, "keeper")) as k, closing(connect(root, "inbox")) as r:
        fetch_one(k, r, phase)
        flush(k, r, phase)


def crash_case(n, phase):
    with TemporaryDirectory() as root:
        setup(root, n)
        child = subprocess.run(
            [sys.executable, "-B", str(Path(__file__).resolve()), root, phase], timeout=30
        )
        assert child.returncode == 77, (phase, child.returncode)
        with closing(connect(root, "keeper")) as k, closing(connect(root, "inbox")) as r:
            messages = r.execute("SELECT * FROM message").fetchall()
            pending = r.execute("SELECT ticket,status FROM queue").fetchall()
            before = phase in ("get", "write", "queue")
            assert messages == ([] if before else [(EVENT, "letter")])
            expected = "closed" if phase == "done" else "pending"
            assert pending == ([] if before else [("0", expected)])
            closed = phase in ("ack_lost", "ack_logged", "done")
            assert k.execute("SELECT count(*) FROM hold WHERE state='closed'").fetchone()[0] == int(closed)
            # 重启先排空待确认队列。若已保存，不准重读第一张票的正文。
            if before:
                fetch_one(k, r)
            flush(k, r)
            assert k.execute("SELECT state FROM hold WHERE ticket='0'").fetchone() == ("closed",)
            if n == 2:
                assert k.execute("SELECT state FROM hold WHERE ticket='1'").fetchone() == ("open",)
                fetch_one(k, r)
                flush(k, r)
            assert r.execute("SELECT * FROM message").fetchall() == [(EVENT, "letter")]
            assert k.execute("SELECT count(*) FROM hold WHERE state='closed'").fetchone() == (n,)
            assert r.execute("SELECT count(*) FROM queue WHERE status='closed'").fetchone() == (n,)


def crash_tests():
    if not __debug__:
        raise RuntimeError("Run without -O")
    for n in (1, 2):
        for phase in STAGES:
            crash_case(n, phase)
    print("MODEL N2: 16/16 crash cases passed (post-commit recovery uses ACK only)")


if __name__ == "__main__":
    _, root, stage = sys.argv
    if stage not in STAGES:
        raise ValueError(stage)
    worker(root, stage)
