"""Run two independent loopback processes. Temporary local credentials only."""

import asyncio
import json
import os
import socket
import sqlite3
import subprocess
import sys
import tempfile
from pathlib import Path

HERE = Path(__file__).resolve().parent
PY = [sys.executable, "-X", "utf8", "-B"]
TRACE_FILE = os.environ.get("CONDUIT_TRACE_FILE")


def _trace(text):
    """把一次会合的两端日志追加到 CONDUIT_TRACE_FILE（设了才写）。"""
    if not TRACE_FILE:
        return
    try:
        with open(TRACE_FILE, "a", encoding="utf-8") as f:
            f.write(text)
            if not text.endswith("\n"):
                f.write("\n")
    except OSError as e:
        print("TRACE_FILE not writable: %s" % e, file=sys.stderr)   # 诊断失败要出声，但不改通信结果


def run(*args):
    return json.loads(
        subprocess.check_output(
            [*PY, str(HERE / "inbox.py"), "--root", *map(str, args)], timeout=35, encoding="utf-8"
        )
    )


def port():
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


def pair(a, b, pa, pb):
    for root in (a, b):
        run(root, "init")
    ca = run(a, "card", "甲", "校样", "--port", pa)
    cb = run(b, "card", "乙", "校样", "--port", pb)

    def bind(root, theirs, mine, peer, p):
        path = theirs / peer["own"]
        rel = run(
            root,
            "pair",
            mine["own"],
            path / "card.json",
            path / "public.pem",
            peer["card_hash"],
            peer["fingerprint"],
        )["rel"]
        run(root, "enable", rel, p)
        return rel

    return bind(a, b, ca, cb, pb), bind(b, a, cb, ca, pa)


def send(key, retry):
    return (["--send", key] + (["--retry"] if retry else [])) if key else []


def meet(server, srel, p, client, crel, left=None, right=None, retry=False, crash=False):
    args = (
        [*PY, str(HERE / "demo.py"), str(crash), str(server), srel, str(p)]
        if crash
        else [
            *PY,
            str(HERE / "inbox.py"),
            "--root",
            str(server),
            "listen",
            srel,
            str(p),
            *send(left, retry),
        ]
    )
    with subprocess.Popen(
        args, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True, encoding="utf-8"
    ) as srv:
        prefix = []
        try:
            line = srv.stderr.readline()
            while line and line.startswith("TRACE "):
                prefix.append(line)
                line = srv.stderr.readline()
            if not line.startswith("listening "):
                _trace("== meet %s port=%s NOT-READY ==\n%s%s" % (
                    server.name, p, "".join(prefix), srv.stderr.read()))
                raise RuntimeError((line, srv.stderr.read()))
            try:
                cli = subprocess.run(
                    [
                        *PY,
                        str(HERE / "inbox.py"),
                        "--root",
                        str(client),
                        "connect",
                        crel,
                        str(p),
                        *send(right, retry),
                    ],
                    encoding="utf-8",
                    capture_output=True,
                    timeout=35,
                )
            except subprocess.TimeoutExpired as exc:
                if srv.poll() is None:
                    srv.kill()
                rest = ""
                try:
                    _, rest = srv.communicate(timeout=5)
                except Exception:
                    pass
                _trace(
                    "== meet %s port=%s TIMEOUT ==\n[server prefix]\n%s\n[server rest]\n%s\n"
                    "[client stdout]\n%s\n[client stderr]\n%s\n"
                    % (server.name, p, "".join(prefix), rest,
                       exc.stdout or "", exc.stderr or ""))
                raise
            try:
                out, err = srv.communicate(timeout=8)
            except subprocess.TimeoutExpired:
                if srv.poll() is None:
                    srv.kill()
                rest = ""
                try:
                    rest = srv.communicate(timeout=5)[1]
                except Exception:
                    pass
                _trace("== meet %s port=%s SERVER-TIMEOUT ==\n[server prefix]\n%s\n"
                       "[server rest]\n%s\n[client stderr]\n%s\n"
                       % (server.name, p, "".join(prefix), rest, cli.stderr or ""))
                raise
            _trace("== meet %s port=%s rc=%s,%s ==\n[server prefix]\n%s\n[server stderr]\n%s\n"
                   "[client stderr]\n%s\n"
                   % (server.name, p, srv.returncode, cli.returncode,
                      "".join(prefix), err or "", cli.stderr or ""))
            if (srv.returncode, cli.returncode) != ((72, 4) if crash else (0, 0)):
                raise RuntimeError((srv.returncode, cli.returncode, err, cli.stderr))
        finally:
            if srv.poll() is None:
                srv.kill()


def state(root, rel, side, k):
    return next(
        i["state"] for i in run(root, "list", rel)["items"] if i["side"] == side and i["id"] == k
    )


def main(t):
    a, b = t / "A", t / "B"
    pa, pb = port(), port()
    while pb == pa:
        pb = port()
    ra, rb = pair(a, b, pa, pb)
    print("1 Paired fresh nodes; enabled explicit loopback endpoints.")
    msg = run(a, "text", ra, "只复核这张合成表。")["item_id"]
    meet(b, rb, pb, a, ra, right=msg)
    assert state(a, ra, "out", msg) == "peer-stored" and state(b, rb, "in", msg) == "stored"
    print("2 Text and acknowledgement arrived.")
    sample = t / "sample.csv"
    sample.write_bytes(b"id,minute\nA,660\nB,670\n")
    x = run(a, "file", ra, sample, "--reply-to", msg)["item_id"]
    reply = t / "reply.csv"
    reply.write_bytes(b"id,verdict\nB,recheck\n")
    y = run(b, "file", rb, reply)["item_id"]
    meet(a, ra, pa, b, rb, x, y)
    assert state(a, ra, "out", x) == state(b, rb, "out", y) == "deferred"
    assert state(a, ra, "in", y) == state(b, rb, "in", x) == "pending"
    for root, rel, key in [(a, ra, y), (b, rb, x)]:
        with sqlite3.connect(root / "state.sqlite") as db:
            assert db.execute(
                "SELECT bytes IS NULL FROM item WHERE rel=? AND side='in' AND id=?", (rel, key)
            ).fetchone() == (1,)
        db.close()
    print("3 Both offers deferred; no file body stored.")
    run(b, "approve", rb, x, "校样")
    run(a, "approve", ra, y, "校样")
    meet(b, rb, pb, a, ra, y, x, True)
    assert state(a, ra, "out", x) == state(b, rb, "out", y) == "peer-stored"
    run(b, "export", rb, x, t / "received.bin")
    assert sample.read_bytes() == (t / "received.bin").read_bytes()
    run(a, "export", ra, y, t / "return.bin")
    assert reply.read_bytes() == (t / "return.bin").read_bytes()
    print(
        "4 Offline approvals; swapped listener; simultaneous transfer and byte comparison passed."
    )
    k = run(a, "file", ra, sample)["item_id"]
    meet(b, rb, pb, a, ra, right=k)
    run(b, "approve", rb, k, "校样")
    run(b, "revoke", rb, k)
    meet(a, ra, pa, b, rb, left=k, retry=True)
    assert state(a, ra, "out", k) == "declined"
    assert sum(v["body_attempts"] for v in run(a, "inspect", ra, k)["attempts"]) == 0
    print("5 Revoked before retry; zero body attempts.")
    z = run(a, "file", ra, sample)["item_id"]
    meet(b, rb, pb, a, ra, right=z)
    run(b, "approve", rb, z, "校样")
    meet(b, rb, pb, a, ra, right=z, retry=True, crash="after")
    assert state(a, ra, "out", z) == "unknown" and state(b, rb, "in", z) == "stored"
    print("6 Receiver exited after commit; sender preserved unknown.")
    meet(a, ra, pa, b, rb, left=z, retry=True)
    assert state(a, ra, "out", z) == "peer-stored"
    assert sum(v["body_attempts"] for v in run(a, "inspect", ra, z)["attempts"]) == 1
    assert sum(e["event"] == "stored" for e in run(b, "inspect", rb, z)["events"]) == 1
    print("7 Recovered receipt; one total body attempt, one commit.")
    w = run(a, "file", ra, sample)["item_id"]
    meet(b, rb, pb, a, ra, right=w)
    run(b, "approve", rb, w, "校样")
    meet(b, rb, pb, a, ra, right=w, retry=True, crash="before")
    assert state(a, ra, "out", w) == "unknown" and state(b, rb, "in", w) == "approved"
    assert not any(e["event"] == "stored" for e in run(b, "inspect", rb, w)["events"])
    meet(b, rb, pb, a, ra, right=w, retry=True)
    assert state(a, ra, "out", w) == "peer-stored"
    assert sum(v["body_attempts"] for v in run(a, "inspect", ra, w)["attempts"]) == 2
    assert sum(e["event"] == "stored" for e in run(b, "inspect", rb, w)["events"]) == 1
    print("8 Exit inside transaction rolled back; two body attempts, one commit.")


if __name__ == "__main__":
    os.umask(0o077)
    if not __debug__:
        raise RuntimeError("do not disable assertions")
    if len(sys.argv) > 1:
        import direct
        from store import Store

        _, mode, root, rel, p = sys.argv
        if mode not in ("before", "after"):
            raise ValueError("no args required")
        with Store(Path(root) / "state.sqlite") as st:
            if mode == "before":
                # End the test process inside the SQLite transaction, before commit.
                st.db.create_function("exit_for_test", 0, lambda: os._exit(72))
                st.db.execute("""CREATE TEMP TRIGGER precommit AFTER UPDATE OF bytes ON item
                    WHEN NEW.side='in' AND NEW.state='stored'
                    BEGIN SELECT exit_for_test(); END""")
            asyncio.run(
                direct.run(
                    st,
                    rel,
                    True,
                    "127.0.0.1",
                    int(p),
                    ready=lambda: print("listening " + p, file=sys.stderr, flush=True),
                    hook=lambda event: (
                        os._exit(72) if mode == "after" and event == "committed" else None
                    ),
                )
            )
    else:
        with tempfile.TemporaryDirectory() as td:
            main(Path(td))
