"""Explicit loopback transport for local tests. No discovery, proxy or fallback."""

import asyncio
import os
import ssl
from contextlib import ExitStack, contextmanager

from websockets.asyncio.client import connect
from websockets.asyncio.server import ServerConnection, serve

import contact
from session import exchange
from wire import MAX, PROTO, decode, digest, identifier, mark, require

OPEN_TIMEOUT, CLOSE_TIMEOUT = 5, 2
HANDSHAKES = 4  # 未认证连接并发上限（节点级，同一进程共用）

class BoundedConnection(ServerConnection):
    """握手阶段的并发上限：超出的连接在进入握手前就关掉。

    live 在 connection_made / connection_lost 里增减；未计数的连接直接丢，
    不调用父类的 connection_lost（那时 attributes 还没建好）。
    """

    limit = HANDSHAKES
    live = 0

    def connection_made(self, transport):
        cls = type(self)
        if cls.live >= cls.limit:
            transport.close()
            return
        cls.live += 1
        self._counted = True
        super().connection_made(transport)

    def connection_lost(self, exc):
        if not getattr(self, "_counted", False):
            return
        self._counted = False
        type(self).live -= 1
        super().connection_lost(exc)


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
    mark("run.start", listen=listen)
    require(host == "127.0.0.1" and contact.address(host, port) == "loopback", "loopback demo only")
    require(not retry or key)
    root = store.path.parent
    with lock(root / identifier(rel) / "session.lock"), slot(root):
        mark("run.locked")
        own, peer = contact.credentials(store, rel)
        mark("run.creds")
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
            open_timeout=OPEN_TIMEOUT,
            close_timeout=CLOSE_TIMEOUT,
        )

        async def talk(ws):
            tls = ws.transport.get_extra_info("ssl_object")
            require(
                tls and ws.subprotocol == PROTO and digest(tls.getpeercert(True)) == p["pin"],
                "session mismatch",
            )
            mark("run.pin.ok")
            result = await exchange(ws, store, rel, key, retry, guard, hook)
            mark("run.talk.done")
            return result

        try:
            async with asyncio.timeout(25):
                mark("run.timeout.enter")
                if not listen:
                    async with connect(
                        f"wss://{host}:{port}", server_hostname="inbox.invalid", proxy=None, **opts
                    ) as ws:
                        mark("run.connected")
                        return await talk(ws)
                ctx.num_tickets = 0
                done = asyncio.get_running_loop().create_future()
                busy = False

                async def handler(ws):
                    nonlocal busy
                    mark("run.handler.enter", busy=busy)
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

                async with serve(
                    handler, host, port, origins=[None], create_connection=BoundedConnection, **opts
                ):
                    mark("run.serve.ready")
                    if ready:
                        ready()
                    try:
                        return await done
                    finally:
                        mark("run.serve.closing")
        finally:
            mark("run.exit")
