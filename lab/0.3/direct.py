"""Explicit loopback transport for local tests. No discovery, proxy or fallback."""

import asyncio
import os
import ssl
from contextlib import ExitStack, contextmanager

from websockets.asyncio.client import connect
from websockets.asyncio.server import serve

import contact
from session import exchange
from wire import MAX, PROTO, decode, digest, identifier, require


@contextmanager
def lock(path):
    with path.open("a+b") as f:
        if os.name == "nt":
            import msvcrt

            f.seek(0)
            msvcrt.locking(f.fileno(), msvcrt.LK_NBLCK, 1)
        else:
            import fcntl

            fcntl.flock(f, fcntl.LOCK_EX | fcntl.LOCK_NB)
        yield


@contextmanager
def slot(root):
    # Hold one cross-process slot until the session driver exits.
    with ExitStack() as stack:
        for i in range(4):
            try:
                stack.enter_context(lock(root / f"session-{i}.lock"))
            except (PermissionError, BlockingIOError):
                continue
            yield
            return
        raise ValueError("node session budget exhausted")


async def run(store, rel, listen, host, port, key=None, retry=False, ready=None, hook=None):
    require(host == "127.0.0.1" and contact.address(host, port) == "loopback", "loopback demo only")
    require(not retry or key)
    root = store.path.parent
    with lock(root / identifier(rel) / "session.lock"), slot(root):
        own, peer = contact.credentials(store, rel)
        p = store.relationship(rel)
        # This lock is held by the sole network driver for this relation.
        store.db.execute("DELETE FROM reserved WHERE rel=?", (rel,))

        def guard():
            now = store.relationship(rel)
            require(
                now["phase"] == "active" and p["epoch"] == now["epoch"] and now["pin"] == p["pin"],
                "inactive relationship",
            )
            if not listen:
                require(
                    store.db.execute(
                        "SELECT 1 FROM endpoint WHERE rel=? AND addr=? "
                        "AND port=? AND enabled=1 AND local_scope='loopback'",
                        (rel, host, port),
                    ).fetchone(),
                    "endpoint disabled",
                )

        guard()
        if listen:
            local = decode(contact.read_public(own / "card.json"))
            require(
                any(e["host"] == host and e["port"] == port for e in local["entries"]),
                "not a declared listening endpoint",
            )
        ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER if listen else ssl.PROTOCOL_TLS_CLIENT)
        ctx.minimum_version = ssl.TLSVersion.TLSv1_3
        ctx.verify_mode = ssl.CERT_REQUIRED
        ctx.verify_flags |= ssl.VERIFY_X509_PARTIAL_CHAIN
        ctx.load_cert_chain(own / "public.pem", own / "key.pem")
        ctx.load_verify_locations(cafile=str(peer))
        opts = dict(
            ssl=ctx,
            subprotocols=[PROTO],
            compression=None,
            max_size=MAX,
            max_queue=4,
            open_timeout=5,
            close_timeout=2,
        )

        async def talk(ws):
            tls = ws.transport.get_extra_info("ssl_object")
            require(
                tls and ws.subprotocol == PROTO and digest(tls.getpeercert(True)) == p["pin"],
                "session mismatch",
            )
            return await exchange(ws, store, rel, key, retry, guard, hook)

        async with asyncio.timeout(25):
            if not listen:
                async with connect(
                    f"wss://{host}:{port}", server_hostname="inbox.invalid", proxy=None, **opts
                ) as ws:
                    return await talk(ws)
            ctx.num_tickets = 0
            done = asyncio.get_running_loop().create_future()
            busy = False

            async def handler(ws):
                nonlocal busy
                if busy:
                    await ws.close(1013)
                    return
                busy = True
                try:
                    result = await talk(ws)
                    if not done.done():
                        done.set_result(result)
                except Exception as e:
                    if not done.done():
                        done.set_exception(e)

            async with serve(handler, host, port, origins=[None], **opts):
                if ready:
                    ready()
                return await done
