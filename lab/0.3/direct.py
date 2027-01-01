"""Explicit loopback transport for local tests. No discovery, proxy or fallback."""

import asyncio
import os
import ssl
import weakref
from contextlib import ExitStack, contextmanager

from websockets.asyncio.client import connect
from websockets.asyncio.server import ServerConnection, serve

import contact
from session import exchange
from wire import MAX, PROTO, decode, digest, identifier, mark, require

OPEN_TIMEOUT, CLOSE_TIMEOUT = 5, 2
HANDSHAKES = 4  # 未认证连接并发上限（节点级，同一进程共用）

class _Poisoned:
    """超过上限时交给 asyncio 的假 SSL 对象：do_handshake 立即失败。"""

    def __init__(self, real):
        self._real = real

    def do_handshake(self):
        raise ssl.SSLError("handshake limit")

    def __getattr__(self, name):
        return getattr(self._real, name)


class BoundedSSLContext(ssl.SSLContext):
    """TLS 层的未认证并发门：wrap_bio 时计数——TLS 握手还没开始就已生效。

    asyncio 在握手之前就调用 wrap_bio。超过上限的连接拿到一个只会在
    do_handshake 抛 SSLError 的代理对象 → 握手失败、连接关掉；不去
    protocol_factory 抛异常（Windows Proactor 会因此把监听 socket 关掉）。
    计数用 weakref.finalize 归还：握手失败的对象被回收时也归还。
    """

    limit = HANDSHAKES
    live = 0
    _cells = {}

    def wrap_bio(self, *args, **kwargs):
        obj = super().wrap_bio(*args, **kwargs)
        cls = type(self)
        if cls.live >= cls.limit:
            return _Poisoned(obj)
        cls.live += 1
        entry = {"done": False, "cls": cls}   # 记下是哪个子类在计数
        cls._cells[id(obj)] = entry

        def _finalizer(key=id(obj), entry=entry):
            if not entry["done"]:
                entry["done"] = True
                entry["cls"]._cells.pop(key, None)
                entry["cls"]._release()

        weakref.finalize(obj, _finalizer)
        return obj

    @classmethod
    def release_obj(cls, obj):
        """已认证连接关闭时显式归还这一格（不依赖 GC）。

        成功握手的 SSLObject 会落进 SSLProtocol 的引用环，weakref.finalize
        要等循环 GC 才跑；所以 connection_lost 里主动还。
        """
        if obj is None:
            return
        entry = cls._cells.pop(id(obj), None)
        if entry and not entry["done"]:
            entry["done"] = True
            entry["cls"]._release()

    @classmethod
    def _release(cls):
        if cls.live > 0:
            cls.live -= 1


class SlotConnection(ServerConnection):
    """成功握手的连接关闭时，把 wrap_bio 记下的槽位还回去（不靠 GC）。"""

    def connection_made(self, transport):
        super().connection_made(transport)
        try:
            self._tls_obj = transport.get_extra_info("ssl_object")
        except Exception:
            self._tls_obj = None

    def connection_lost(self, exc):
        try:
            BoundedSSLContext.release_obj(getattr(self, "_tls_obj", None))
        finally:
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
        if listen:
            ctx = BoundedSSLContext(ssl.PROTOCOL_TLS_SERVER)   # TLS 前并发门只装在服务端
        else:
            ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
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
                    handler, host, port, origins=[None], create_connection=SlotConnection, **opts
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
