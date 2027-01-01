"""One offer or message per direction. Use only with an authenticated lab3 stream."""

from policy import Receiver
from store import tx
from wire import control, digest, encode, mark, new_id, require


def receive_message(store, rel, m, raw):
    key = m["id"]
    with tx(store.db):
        p = store.relationship(rel)
        require(p["phase"] == "active")
        old = store.item(rel, "in", key)
        if old:
            if old["raw"] != raw:
                store.add_evidence(
                    rel, "conflict", side="in", item_id=key, detail_digest=digest(raw)
                )
                return "decline"
            return "receipt" if p["disclose_stored"] else "decline"
        if not store.admits(rel):
            return "decline"
        store.insert_item(rel, "in", key, "message", raw, state="stored")
        store.add_evidence(rel, "stored", side="in", item_id=key)
        return "receipt"


def stage(store, rel, kind, value, reply_to=None, rev="r1"):
    k = new_id()
    m = {"type": kind, "id": k}
    if reply_to:
        m["reply_to"] = reply_to
    if kind == "message":
        body = None
        m["text"] = value
    else:
        require(kind == "offer" and type(value) is bytes)
        body = value
        m.update(size=len(value), sha256=digest(value), rev=rev)
    raw = encode(m)
    control(raw)
    with tx(store.db):
        require(store.relationship(rel)["phase"] == "active")
        require(store.admits(rel), "control budget")
        require(store.capacity(rel, len(body) if body is not None else 0), "no room")
        store.insert_item(rel, "out", k, kind, raw, state="ready", bytes_=body)
    return k


async def exchange(ws, store, rel, key, retry, guard, hook=None):
    sid = new_id()
    attempt = new_id()
    rx = None
    tx_phase = "idle"
    seen = peer_end = local_end = False
    count = 0
    outcome = "receive-only"

    def permitted():
        guard()
        row = store.item(rel, "out", key)
        require(row and not row["stopped"], "send stopped")
        return row

    async def emit(kind, ref=None):
        guard()
        m = {"type": kind, "id": new_id()}
        if ref:
            m["reply_to"] = ref
        if kind == "receipt":
            m["stage"] = "stored"
        await ws.send(encode(m).decode())

    try:
        mark("exchange.begin", has_key=bool(key), retry=retry)
        if key:
            with tx(store.db):
                item = permitted()
                allowed = ("unknown", "deferred") if retry else ("ready",)
                require(item["state"] in allowed, "not ready or missing explicit retry")
                parsed = control(item["raw"])
                require(parsed["id"] == key and parsed["type"] == item["kind"])
                store.add_attempt(
                    attempt, rel, "out", key, sid, "tls-ws-direct", "loopback", "unknown"
                )
                store.set_state(rel, "out", key, "unknown")
                store.add_evidence(rel, "attempt", side="out", item_id=key, attempt_id=attempt)
            tx_phase = "offered" if item["kind"] == "offer" else "sent"
            permitted()
            await ws.send(item["raw"].decode())
            mark("exchange.sent", kind=item["kind"])
        else:
            await emit("end")
            local_end = True
        while not (local_end and peer_end):
            raw = await ws.recv()
            mark("exchange.recv", n=count + 1)
            guard()
            count += 1
            require(count <= 8, "application message limit")
            if isinstance(raw, bytes):
                require(rx is not None and not peer_end, "unexpected body")
                ref = rx.item_id
                decision = rx.on_bytes(raw)
                if decision == "commit":
                    if hook:
                        hook("committed")
                    decision = rx.ack()
                rx = None
            else:
                buf = raw.encode()
                m = control(buf)
                kind, ref = m["type"], m["id"]
                if kind == "end":
                    require(not peer_end and rx is None, "early or repeated end")
                    peer_end = True
                    continue
                if kind in ("accept", "receipt", "decline", "defer"):
                    require(not local_end and m["reply_to"] == key)
                    require(tx_phase == "offered" or kind in ("receipt", "decline"))
                    if kind == "accept":
                        with tx(store.db):
                            current = permitted()
                            body = current["bytes"]
                            require(current["raw"] == item["raw"] and current["state"] == "unknown")
                            require(
                                len(body) == parsed["size"] and digest(body) == parsed["sha256"]
                            )
                            store.db.execute(
                                "UPDATE attempt SET body_attempts=1 WHERE attempt_id=?", (attempt,)
                            )
                            store.add_evidence(
                                rel, "attempt-body", side="out", item_id=key, attempt_id=attempt
                            )
                        tx_phase = "sent"
                        permitted()
                        await ws.send(body)
                        mark("exchange.body.sent")
                        continue
                    outcome = {
                        "receipt": "peer-stored",
                        "decline": "declined",
                        "defer": "deferred",
                    }[kind]
                    with tx(store.db):
                        guard()
                        store.set_state(rel, "out", key, outcome)
                        store.db.execute(
                            "UPDATE attempt SET outcome=? WHERE attempt_id=?", (outcome, attempt)
                        )
                        store.add_evidence(
                            rel, outcome, side="out", item_id=key, attempt_id=attempt
                        )
                    await emit("end")
                    local_end = True
                    continue
                require(not seen and not peer_end, "extra proposal")
                seen = True
                if kind == "message":
                    decision = receive_message(store, rel, m, buf)
                else:
                    candidate = Receiver(store, rel, ref, session_id=sid)
                    decision = candidate.on_offer(buf)
                    if decision == "accept":
                        rx = candidate
            if decision == "conflict":
                decision = "decline"
            require(decision in ("receipt", "accept", "decline", "defer"), "stopped or malformed")
            await emit(decision, ref)
        mark("exchange.done", outcome=outcome)
        return outcome
    finally:
        if rx:
            rx.drop()
        mark("exchange.finally")
