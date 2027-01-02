# impl2 · 一次会话（本步只做「文字」这一条路：message → receipt → 双向 end）
#
# 依据 SPEC §三：TCP + TLS1.3 双向核验 + WebSocket，子协议 conduit-inbox-lab3；
# 单轮总时限 25 秒、握手 5 秒、关闭 2 秒；每端每轮最多 8 条应用消息；
# 每端最多主动发起一件；没新件的一方先发 end；两端 end 都到齐才正常收尾。
#
# 注意：这里不用系统信任链。SPEC 要的是「已登记指纹」，所以我做的是**证书指纹 pinning**：
# 握手后取对端 DER，摘要必须等于绑定时核对过的 pin，且证书未过期。这条选择记进 OPEN_QUESTIONS。

from __future__ import annotations

import asyncio
import datetime
import hashlib
import ssl
from pathlib import Path

from websockets.asyncio.client import connect
from websockets.asyncio.server import serve

import frames

PROTOCOL = "conduit-inbox-lab3"
TOTAL_TIMEOUT, HANDSHAKE_TIMEOUT, CLOSE_TIMEOUT = 25, 5, 2
MAX_PER_ROUND = 8


class SessionError(ValueError):
    """会话不合规格（指纹不符 / 超限 / 顺序错 / 未知操作）。"""


def digest(b: bytes) -> str:
    return hashlib.sha256(b).hexdigest()


def _ctx(node, own: str, rel: str, *, listen: bool) -> ssl.SSLContext:
    """TLS 上下文：本端证书自己发，对端证书当信任锚；真正的绑定靠握手后的指纹核对。

    如果 verify_mode 留 CERT_NONE，服务端就不会向客户端索要证书，
    「双向核验」会变成一句空话——所以必须把对端公开证书装进信任库，
    再在握手后用 pin 卡死（链验证通过 ≠ 是我认识的那张证）。
    """
    folder = Path(node.path).parent / own
    peer = Path(node.path).parent / rel / "peer.pem"
    if not peer.is_file():
        raise SessionError("peer certificate not stored at bind time")
    ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER if listen else ssl.PROTOCOL_TLS_CLIENT)
    ctx.minimum_version = ssl.TLSVersion.TLSv1_3
    ctx.maximum_version = ssl.TLSVersion.TLSv1_3
    ctx.check_hostname = False                     # 卡上只有 inbox.invalid，地址由入口清单另行约束
    ctx.load_cert_chain(folder / "public.pem", folder / "key.pem")
    ctx.load_verify_locations(cafile=str(peer))
    ctx.verify_mode = ssl.CERT_REQUIRED            # listen 时这才真的索要客户端证书
    if hasattr(ssl, "VERIFY_X509_PARTIAL_CHAIN"):
        ctx.verify_flags |= ssl.VERIFY_X509_PARTIAL_CHAIN
    if listen:
        ctx.num_tickets = 0                        # 不允许会话票据复用
    return ctx


def _check_peer(node, rel: str, ws) -> None:
    tls = ws.transport.get_extra_info("ssl_object")
    if tls is None or ws.subprotocol != PROTOCOL:
        raise SessionError("protocol mismatch")
    der = tls.getpeercert(True)
    row = node.db.execute("SELECT pin, phase FROM relationship WHERE rel=?", (rel,)).fetchone()
    if row is None:
        raise SessionError("unknown relation")
    if row["phase"] != "active":
        raise SessionError("relation not active")
    if digest(der) != row["pin"]:
        raise SessionError("pin mismatch")
    from cryptography import x509

    cert = x509.load_der_x509_certificate(der)
    if cert.not_valid_after_utc <= datetime.datetime.now(datetime.timezone.utc):
        raise SessionError("peer certificate expired")


def _record(node, rel, side, mid, raw, state):
    with node.txn():
        old = node.db.execute(
            "SELECT raw, state FROM item WHERE rel=? AND side=? AND id=?", (rel, side, mid)
        ).fetchone()
        if old is not None:
            if bytes(old["raw"]) != raw:
                node.db.execute(
                    "INSERT INTO evidence(at_utc,rel,side,id,attempt_id,event,detail_digest) "
                    "VALUES(?,?,?,?,?,?,?)",
                    (_z(), rel, side, mid, None, "conflict", digest(raw)),
                )
                raise SessionError("same id, different bytes")
            return old["state"]
        node.db.execute(
            "INSERT INTO item(rel,side,id,kind,raw,bytes,state,stopped) VALUES(?,?,?,?,?,?,?,0)",
            (rel, side, mid, "message", raw, None, state),
        )
        node.db.execute(
            "INSERT INTO evidence(at_utc,rel,side,id,attempt_id,event,detail_digest) VALUES(?,?,?,?,?,?,NULL)",
            (_z(), rel, side, mid, None, "stored" if state == "stored" else "sent"),
        )
        return state


async def _read_until_end(ws, seen: int, limit: int = MAX_PER_ROUND) -> None:
    """收掉对向的 end；对端直接关掉也算收尾完成（不把它当 decline）。"""
    from websockets.exceptions import ConnectionClosed

    try:
        while True:
            msg = await ws.recv()
            seen += 1
            if seen > limit:
                raise SessionError("application message limit")
            if isinstance(msg, bytes):
                raise SessionError("unexpected body")
            if frames.decode(msg.encode())["type"] == "end":
                return
    except ConnectionClosed:
        return


def _z() -> str:
    return datetime.datetime.now(datetime.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")




# #23：拨号侧也 fail-closed——库里的 local_scope 只认三个值，未知一律不拨。
# （写入侧 `a10e01f` 已拒怪类；这里防的是历史行 / 接班导入带来的未知写法。）
KNOWN_SCOPES = ("loopback", "private4", "public4")


def assert_dialable(node, rel: str, host: str, port: int) -> str:
    row = node.db.execute("SELECT local_scope FROM endpoint WHERE rel=? AND addr=? AND port=?",
                          (rel, host, int(port))).fetchone()
    if row is None:
        raise SessionError("no endpoint on record for this relation")
    if row["local_scope"] not in KNOWN_SCOPES:
        raise SessionError("unknown local_scope; refuse to dial")
    return row["local_scope"]

async def send_text(node, own: str, rel: str, host: str, port: int, text: str,
                    *, reply_to: str | None = None):
    """主动发一件文字，等对方的 receipt / decline，然后双向 end 收尾。"""
    assert_dialable(node, rel, host, port)          # #23
    obj = {"type": "message", "id": frames.new_id(), "text": text}
    if reply_to is not None:
        obj["reply_to"] = reply_to
    raw = frames.encode(obj)
    frames.decode(raw)
    _record(node, rel, "out", obj["id"], raw, "unknown")     # 先落 unknown 再发（SPEC §四）

    opts = dict(ssl=_ctx(node, own, rel, listen=False), subprotocols=[PROTOCOL], compression=None,
                max_size=frames.MAX_CONTROL, max_queue=4, open_timeout=HANDSHAKE_TIMEOUT,
                close_timeout=CLOSE_TIMEOUT)
    async with asyncio.timeout(TOTAL_TIMEOUT):
        async with connect(f"wss://{host}:{port}", **opts) as ws:
            _check_peer(node, rel, ws)
            await ws.send(raw.decode())
            result = None
            seen = 0
            while result is None:
                msg = await ws.recv()
                seen += 1
                if seen > MAX_PER_ROUND:
                    raise SessionError("application message limit")
                if isinstance(msg, bytes):
                    raise SessionError("unexpected body")
                ctrl = frames.decode(msg.encode())
                kind = ctrl["type"]
                if kind == "end":
                    continue                       # 对方先收尾，继续等我的结果
                if kind not in ("receipt", "decline"):
                    raise SessionError("unexpected response")
                if ctrl.get("reply_to") != obj["id"]:
                    raise SessionError("reply_to mismatch")
                result = "peer-stored" if kind == "receipt" else "declined"
                with node.txn():
                    node.db.execute(
                        "UPDATE item SET state=? WHERE rel=? AND side='out' AND id=?",
                        (result, rel, obj["id"]))
            # 我这轮没有新件了：按 SPEC「发起方收到 receipt/decline 后发 end」
            await ws.send(frames.encode({"type": "end", "id": frames.new_id()}).decode())
            await _read_until_end(ws, seen)
            return {"state": result, "id": obj["id"]}


async def receive_once(node, own: str, rel: str, host: str, port: int, *, allow=True, ready=None):
    """监听一轮：收一件文字，回 receipt / decline，等对方 end，再回自己的 end。"""
    done = asyncio.get_running_loop().create_future()
    busy = False

    async def handler(ws):
        nonlocal busy
        if busy:
            await ws.close(1013)
            return
        busy = True
        try:
            _check_peer(node, rel, ws)
            got = None
            seen = 0
            ended = False
            async with asyncio.timeout(TOTAL_TIMEOUT):
                while True:
                    msg = await ws.recv()
                    seen += 1
                    if seen > MAX_PER_ROUND:
                        raise SessionError("application message limit")
                    if isinstance(msg, bytes):
                        raise SessionError("unexpected body")
                    ctrl = frames.decode(msg.encode())
                    if ctrl["type"] == "end":
                        break
                    if ctrl["type"] != "message":
                        raise SessionError("this step only accepts message")
                    mid = ctrl["id"]
                    raw = frames.encode(ctrl)
                    if got is not None and got != mid:
                        raise SessionError("second proposal in one round")
                    got = mid
                    if allow:
                        _record(node, rel, "in", mid, raw, "stored")
                        await ws.send(frames.encode({"type": "receipt", "id": frames.new_id(),
                                                    "reply_to": mid, "stage": "stored"}).decode())
                    else:
                        await ws.send(frames.encode({"type": "decline", "id": frames.new_id(),
                                                     "reply_to": mid}).decode())
                    if not ended:
                        # 本端不再发起新件 → 先收尾（SPEC：没新件的一方先发 end），继续读对向
                        await ws.send(frames.encode({"type": "end", "id": frames.new_id()}).decode())
                        ended = True
            if not done.done():
                done.set_result(got)
        except Exception as exc:                      # 把失败传给调用方，不吞
            if not done.done():
                done.set_exception(exc)

    opts = dict(ssl=_ctx(node, own, rel, listen=True), subprotocols=[PROTOCOL], compression=None,
                max_size=frames.MAX_CONTROL, max_queue=4, open_timeout=HANDSHAKE_TIMEOUT,
                close_timeout=CLOSE_TIMEOUT)
    async with serve(handler, host, port, origins=[None], **opts):
        if ready:
            ready()
        return await done


# ---------------------------------------------------------------------------
# 文件那一半：offer → defer → 离线 approve → 重提 → accept → 正文 → receipt
# ---------------------------------------------------------------------------


def _item(node, rel, side, mid):
    return node.db.execute("SELECT * FROM item WHERE rel=? AND side=? AND id=?",
                           (rel, side, mid)).fetchone()


def approve_offer(node, rel: str, mid: str) -> None:
    with node.txn():
        cur = node.db.execute(
            "UPDATE item SET state='approved' WHERE rel=? AND side='in' AND id=? AND state='pending'",
            (rel, mid))
        if cur.rowcount != 1:
            raise SessionError("not pending")


def revoke_offer(node, rel: str, mid: str) -> None:
    with node.txn():
        cur = node.db.execute(
            "UPDATE item SET state='revoked' WHERE rel=? AND side='in' AND id=? "
            "AND state IN ('pending','approved')", (rel, mid))
        if cur.rowcount != 1:
            raise SessionError("not pending or approved")


def _set_state(node, rel, side, mid, state):
    with node.txn():
        node.db.execute("UPDATE item SET state=? WHERE rel=? AND side=? AND id=?",
                        (state, rel, side, mid))


async def _open(node, own, rel, host, port, *, listen=False):
    """建好（客户端连接 / 服务端监听）的公共部分由两个函数各自写；这里只放 opts。"""
    raise NotImplementedError


async def send_offer(node, own: str, rel: str, host: str, port: int, data: bytes = b"",
                     *, rev: str = "r1", mid: str | None = None):
    """发一份文件提议；重提时传 mid（同一编号、同一原字节）。"""
    import json

    assert_dialable(node, rel, host, port)          # #23
    if mid is None:
        mid = frames.new_id()
        obj = {"type": "offer", "id": mid, "rev": rev, "size": len(data), "sha256": digest(data)}
        raw = frames.encode(obj)
        frames.decode(raw)
        with node.txn():
            node.db.execute(
                "INSERT INTO item(rel,side,id,kind,raw,bytes,state,stopped) VALUES(?,?,?,?,?,?,?,0)",
                (rel, "out", mid, "offer", raw, data, "ready"))
        first = True
    else:
        row = _item(node, rel, "out", mid)
        if row is None or row["kind"] != "offer":
            raise SessionError("unknown offer")
        raw, data = bytes(row["raw"]), bytes(row["bytes"])
        first = False

    opts = dict(ssl=_ctx(node, own, rel, listen=False), subprotocols=[PROTOCOL], compression=None,
                max_size=frames.MAX_CONTROL, max_queue=4, open_timeout=HANDSHAKE_TIMEOUT,
                close_timeout=CLOSE_TIMEOUT)
    async with asyncio.timeout(TOTAL_TIMEOUT):
        async with connect(f"wss://{host}:{port}", **opts) as ws:
            _check_peer(node, rel, ws)
            await ws.send(raw.decode())
            got = None
            while got is None:
                msg = await ws.recv()
                if isinstance(msg, bytes):
                    raise SessionError("unexpected body")
                ctrl = frames.decode(msg.encode())
                kind = ctrl["type"]
                if kind == "end":
                    continue
                if ctrl.get("reply_to") != mid:
                    raise SessionError("reply_to mismatch")
                if kind == "defer":
                    _set_state(node, rel, "out", mid, "deferred")
                    got = "deferred"
                elif kind == "decline":
                    _set_state(node, rel, "out", mid, "declined")
                    got = "declined"
                elif kind == "accept":
                    if first:
                        raise SessionError("accepted on first offer without defer")
                    await ws.send(data)
                    # 等 receipt / decline
                    while got is None:
                        msg = await ws.recv()
                        if isinstance(msg, bytes):
                            raise SessionError("unexpected body")
                        c2 = frames.decode(msg.encode())
                        if c2["type"] == "end":
                            continue
                        if c2.get("reply_to") != mid:
                            raise SessionError("reply_to mismatch")
                        if c2["type"] == "receipt" and c2.get("stage") == "stored":
                            _set_state(node, rel, "out", mid, "peer-stored")
                            got = "peer-stored"
                        elif c2["type"] == "decline":
                            _set_state(node, rel, "out", mid, "declined")
                            got = "declined"
                        else:
                            raise SessionError("unexpected response")
            await ws.send(frames.encode({"type": "end", "id": frames.new_id()}).decode())
            await _read_until_end(ws, 0)
            return {"state": got, "id": mid}


async def receive_offer_once(node, own: str, rel: str, host: str, port: int, *, ready=None):
    """监听一轮：收 offer → 记录 pending 回 defer；若已 approve → accept → 收正文 → stored → receipt。"""
    done = asyncio.get_running_loop().create_future()
    busy = False

    async def handler(ws):
        nonlocal busy
        if busy:
            await ws.close(1013)
            return
        busy = True
        try:
            _check_peer(node, rel, ws)
            seen = 0
            mid = None
            accepting = None
            ended = False
            while True:
                msg = await ws.recv()
                seen += 1
                if seen > MAX_PER_ROUND:
                    raise SessionError("application message limit")
                if isinstance(msg, bytes):
                    if accepting is None:
                        raise SessionError("unexpected body")
                    row = _item(node, rel, "in", accepting)
                    want = frames.decode(bytes(row["raw"]))
                    if len(msg) != want["size"] or digest(msg) != want["sha256"]:
                        raise SessionError("body mismatch")
                    with node.txn():
                        node.db.execute(
                            "UPDATE item SET bytes=?, state='stored' WHERE rel=? AND side='in' AND id=?",
                            (msg, rel, accepting))
                    await ws.send(frames.encode({"type": "receipt", "id": frames.new_id(),
                                                "reply_to": accepting, "stage": "stored"}).decode())
                    accepting = None
                    continue
                ctrl = frames.decode(msg.encode())
                if ctrl["type"] == "end":
                    if not ended:
                        await ws.send(frames.encode({"type": "end", "id": frames.new_id()}).decode())
                        ended = True
                    break
                if ctrl["type"] != "offer":
                    raise SessionError("only offer in this step")
                mid = ctrl["id"]
                raw = frames.encode(ctrl)
                row = _item(node, rel, "in", mid)
                if row is None:
                    with node.txn():
                        node.db.execute(
                            "INSERT INTO item(rel,side,id,kind,raw,bytes,state,stopped) "
                            "VALUES(?,?,?,?,?,NULL,'pending',0)",
                            (rel, "in", mid, "offer", raw))
                    await ws.send(frames.encode({"type": "defer", "id": frames.new_id(),
                                                "reply_to": mid}).decode())
                elif bytes(row["raw"]) != raw:
                    with node.txn():
                        node.db.execute(
                            "INSERT INTO evidence(at_utc,rel,side,id,attempt_id,event,detail_digest) "
                            "VALUES(?,?,?,?,NULL,'conflict',?)", (_z(), rel, "in", mid, digest(raw)))
                    await ws.send(frames.encode({"type": "decline", "id": frames.new_id(),
                                                "reply_to": mid}).decode())
                elif row["state"] == "approved":
                    accepting = mid
                    await ws.send(frames.encode({"type": "accept", "id": frames.new_id(),
                                                "reply_to": mid}).decode())
                elif row["state"] == "pending":
                    # 还没决定：同号同字节重提，仍然是 defer（不能当 decline）
                    await ws.send(frames.encode({"type": "defer", "id": frames.new_id(),
                                                "reply_to": mid}).decode())
                elif row["state"] == "stored":
                    await ws.send(frames.encode({"type": "receipt", "id": frames.new_id(),
                                                "reply_to": mid, "stage": "stored"}).decode())
                else:
                    await ws.send(frames.encode({"type": "decline", "id": frames.new_id(),
                                                "reply_to": mid}).decode())
            if not done.done():
                done.set_result(mid)
        except Exception as exc:
            if not done.done():
                done.set_exception(exc)

    opts = dict(ssl=_ctx(node, own, rel, listen=True), subprotocols=[PROTOCOL], compression=None,
                max_size=frames.MAX_CONTROL, max_queue=4, open_timeout=HANDSHAKE_TIMEOUT,
                close_timeout=CLOSE_TIMEOUT)
    async with serve(handler, host, port, origins=[None], **opts):
        if ready:
            ready()
        return await done

# ---------------------------------------------------------------------------
# #20 · 真交错：同一条连接里两边各自发起一件 offer（SPEC §三「独立结束本方向」）
# ---------------------------------------------------------------------------

async def offer_interleave(node, own: str, rel: str, host: str, port: int, *,
                           listen: bool = False, data: bytes = b"") -> dict:
    """两端在同一条连接上各发一件 offer：各自记 pending 回 defer，收到自己的 defer 就发 end。

    验的是：end **只结清本方向的新发起**——我发了 end，不代表对方那件已被我答完。
    """
    mid = frames.new_id()
    obj = {"type": "offer", "id": mid, "rev": "r1", "size": len(data), "sha256": digest(data)}
    raw = frames.encode(obj)
    frames.decode(raw)
    with node.txn():
        node.db.execute(
            "INSERT INTO item(rel,side,id,kind,raw,bytes,state,stopped) VALUES(?,?,?,?,?,?,?,0)",
            (rel, "out", mid, "offer", raw, data, "ready"))

    peer_id = None
    done = asyncio.get_running_loop().create_future()

    async def flow(ws):
        nonlocal peer_id
        _check_peer(node, rel, ws)
        await ws.send(raw.decode())                       # 本方向：先发自己那件
        my_end = False
        while True:
            msg = await ws.recv()
            if isinstance(msg, bytes):
                raise SessionError("unexpected body")
            ctrl = frames.decode(msg.encode())
            kind = ctrl["type"]
            if kind == "offer":
                peer_id = ctrl["id"]
                if _item(node, rel, "in", peer_id) is None:
                    with node.txn():
                        node.db.execute(
                            "INSERT INTO item(rel,side,id,kind,raw,bytes,state,stopped) "
                            "VALUES(?,?,?,?,?,NULL,'pending',0)",
                            (rel, "in", peer_id, "offer", frames.encode(ctrl)))
                await ws.send(frames.encode({"type": "defer", "id": frames.new_id(),
                                             "reply_to": peer_id}).decode())
            elif kind in ("defer", "decline") and ctrl.get("reply_to") == mid:
                _set_state(node, rel, "out", mid, "deferred" if kind == "defer" else "declined")
                if not my_end:
                    await ws.send(frames.encode({"type": "end", "id": frames.new_id()}).decode())
                    my_end = True
            elif kind == "end":
                if not done.done():
                    done.set_result({"id": mid, "peer_id": peer_id,
                                     "state": "deferred"})
                return
            else:
                raise SessionError("unexpected frame in interleave")

    opts = dict(ssl=_ctx(node, own, rel, listen=listen), subprotocols=[PROTOCOL], compression=None,
                max_size=frames.MAX_CONTROL, max_queue=4, open_timeout=HANDSHAKE_TIMEOUT,
                close_timeout=CLOSE_TIMEOUT)
    async with asyncio.timeout(TOTAL_TIMEOUT):
        if listen:
            async def one(ws):
                await flow(ws)
            async with serve(one, host, port, origins=[None], **opts):
                return await done
        async with connect(f"wss://{host}:{port}", **opts) as ws:
            await flow(ws)
            return await done

# ---------------------------------------------------------------------------
# #20 补：同一条连接里双向都走到 stored（重提 / accept / 正文 / 回执 / 结束）
# ---------------------------------------------------------------------------

async def offer_interleave_full(node, own: str, rel: str, host: str, port: int, *,
                                listen: bool = False, data: bytes = b"",
                                mid: str | None = None) -> dict:
    """同连接双向各推一件：支持首提（defer）与重提（accept→正文→stored→receipt）。

    结束条件：本方向有结果（deferred/declined/peer-stored）且对方那件也有结果
    （deferred/stored/declined）才发 end —— 即 end 不越过在途事项。
    """
    if mid is None:
        mid = frames.new_id()
        obj = {"type": "offer", "id": mid, "rev": "r1", "size": len(data), "sha256": digest(data)}
        raw = frames.encode(obj)
        frames.decode(raw)
        with node.txn():
            node.db.execute(
                "INSERT INTO item(rel,side,id,kind,raw,bytes,state,stopped) VALUES(?,?,?,?,?,?,?,0)",
                (rel, "out", mid, "offer", raw, data, "ready"))
    else:
        row = _item(node, rel, "out", mid)
        if row is None or row["kind"] != "offer":
            raise SessionError("unknown offer")
        raw, data = bytes(row["raw"]), bytes(row["bytes"])

    st = {"mine": None, "peer_id": None, "peer_done": None, "accepting": None, "end_sent": False}
    done = asyncio.get_running_loop().create_future()

    async def step(ws):
        _check_peer(node, rel, ws)
        await ws.send(raw.decode())
        while True:
            msg = await ws.recv()
            if isinstance(msg, bytes):
                pid = st["accepting"]
                if pid is None:
                    raise SessionError("unexpected body")
                want = frames.decode(bytes(_item(node, rel, "in", pid)["raw"]))
                if len(msg) != want["size"] or digest(msg) != want["sha256"]:
                    raise SessionError("body mismatch")
                with node.txn():
                    node.db.execute("UPDATE item SET bytes=?, state='stored' WHERE rel=? AND side='in' AND id=?",
                                    (msg, rel, pid))
                await ws.send(frames.encode({"type": "receipt", "id": frames.new_id(),
                                             "reply_to": pid, "stage": "stored"}).decode())
                st["accepting"] = None
                st["peer_done"] = "stored"
            else:
                ctrl = frames.decode(msg.encode())
                kind = ctrl["type"]
                if kind == "offer":
                    pid = ctrl["id"]
                    st["peer_id"] = pid
                    raw_in = frames.encode(ctrl)
                    prow = _item(node, rel, "in", pid)
                    if prow is None:
                        with node.txn():
                            node.db.execute(
                                "INSERT INTO item(rel,side,id,kind,raw,bytes,state,stopped) "
                                "VALUES(?,?,?,?,?,NULL,'pending',0)", (rel, "in", pid, "offer", raw_in))
                        await ws.send(frames.encode({"type": "defer", "id": frames.new_id(),
                                                     "reply_to": pid}).decode())
                        st["peer_done"] = "deferred"
                    elif prow["state"] == "pending":
                        await ws.send(frames.encode({"type": "defer", "id": frames.new_id(),
                                                     "reply_to": pid}).decode())
                        st["peer_done"] = "deferred"
                    elif prow["state"] == "approved":
                        st["accepting"] = pid
                        await ws.send(frames.encode({"type": "accept", "id": frames.new_id(),
                                                     "reply_to": pid}).decode())
                    elif prow["state"] == "stored":
                        await ws.send(frames.encode({"type": "receipt", "id": frames.new_id(),
                                                     "reply_to": pid, "stage": "stored"}).decode())
                        st["peer_done"] = "stored"
                    else:
                        await ws.send(frames.encode({"type": "decline", "id": frames.new_id(),
                                                     "reply_to": pid}).decode())
                        st["peer_done"] = "declined"
                elif kind in ("defer", "decline") and ctrl.get("reply_to") == mid:
                    st["mine"] = "deferred" if kind == "defer" else "declined"
                    _set_state(node, rel, "out", mid, st["mine"])
                elif kind == "accept" and ctrl.get("reply_to") == mid:
                    await ws.send(data)
                elif kind == "receipt" and ctrl.get("reply_to") == mid:
                    st["mine"] = "peer-stored"
                    _set_state(node, rel, "out", mid, "peer-stored")
                elif kind == "end":
                    if not done.done():
                        done.set_result({"id": mid, "peer_id": st["peer_id"],
                                         "mine": st["mine"], "peer_done": st["peer_done"]})
                    return
                else:
                    raise SessionError("unexpected frame")
            if st["mine"] and st["peer_done"] and not st["end_sent"]:
                await ws.send(frames.encode({"type": "end", "id": frames.new_id()}).decode())
                st["end_sent"] = True

    opts = dict(ssl=_ctx(node, own, rel, listen=listen), subprotocols=[PROTOCOL], compression=None,
                max_size=frames.MAX_CONTROL, max_queue=4, open_timeout=HANDSHAKE_TIMEOUT,
                close_timeout=CLOSE_TIMEOUT)
    async with asyncio.timeout(TOTAL_TIMEOUT):
        if listen:
            async def one(ws):
                await step(ws)
            async with serve(one, host, port, origins=[None], **opts):
                return await done
        async with connect(f"wss://{host}:{port}", **opts) as ws:
            await step(ws)
            return await done
