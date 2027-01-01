"""Conduit Inbox lab 0.3 — 收件方的本地决定（H1 T1）。

对应一张 H1 决策表：一段已核关系里，一份 offer 的 pending / approved / refused /
revoked / stored 与单轮会话内的发送放行。所有状态落在 store.py 的 SQLite 里，
进程重启后仍以库为准；不放行的东西只留证据，不写入。

返回值与 H1 对照表同一套词：defer / accept / decline / local / commit / receipt /
close / stop / conflict / offline。
"""
from __future__ import annotations

import hashlib
import json
import uuid

from store import Store, utc, atomic, future
from wire import control


def sha256_hex(b: bytes) -> str:
    return hashlib.sha256(b).hexdigest()


class Receiver:
    """一段关系、一个入站编号的接收方。会话窗口只在内存里，断了就清。"""

    def __init__(self, store: Store, rel: str, item_id: str, *, room: bool = True,
                 session_id: str | None = None):
        self.store = store
        self.rel = rel
        self.item_id = item_id
        self.room = room
        self.session_id = session_id or uuid.uuid4().hex
        self._window = False

    # ---------- 读 ----------

    @property
    def row(self):
        return self.store.item(self.rel, "in", self.item_id)

    @property
    def state(self) -> str:
        r = self.row
        return r["state"] if r else "empty"

    @property
    def relationship(self):
        return self.store.relationship(self.rel)

    def snapshot(self) -> dict:
        return {"state": self.state,
                "commits": self.store.count_commits(self.rel, self.item_id)}

    # ---------- 内部 ----------

    def _log(self, event, detail=None):
        self.store.add_evidence(self.rel, event, side="in", item_id=self.item_id,
                                detail_digest=detail)

    def _close_window(self):
        if self._window:
            self._window = False
            self.store.release(self.session_id)

    def _open_window(self, raw: bytes):
        size = json.loads(raw.decode("utf-8"))["size"]
        self.store.reserve(self.session_id, self.rel, self.item_id, size,
                           utc_plus(hours=0.01))
        self._window = True

    # ---------- 事件 ----------

    @atomic
    def on_offer(self, raw: bytes) -> str:
        """收到（或再次收到）一份 offer 的原始控制字节。"""
        m = control(raw)
        if m.get("type") != "offer" or m["id"] != self.item_id:
            raise ValueError("not an offer")

        if self._window:
            self._close_window()
            self._log("close")
            return "close"
        if self.relationship["phase"] != "active":
            self._log("stop")
            return "stop"

        r = self.row
        if r is not None and bytes(r["raw"]) != raw:
            if self.store.admits(self.rel):   # 保留下限：重复冲突不消耗保留带
                self._log("conflict", sha256_hex(raw))
            self._close_window()
            return "conflict"

        st = self.state
        if st == "stored":
            if (len(r["bytes"]) != m["size"] or sha256_hex(r["bytes"]) != m["sha256"]):
                return "conflict"
            return "receipt" if self.relationship["disclose_stored"] else "decline"
        if st in ("refused", "revoked") or not self.room:
            return "decline"
        if st == "approved":
            if (not self.store.live_grant(self.rel, self.item_id)
                    or self.store.reserved(self.rel,self.item_id)
                    or not self.store.capacity(self.rel,m["size"])):
                return "decline"
            self._open_window(raw)
            self._log("accept")
            return "accept"

        # empty 或 pending：只保存待决定的提议
        if r is None:
            counts = self.store.db.execute(
                "SELECT COUNT(*),COALESCE(SUM(rel=?),0) FROM item WHERE side='in' "
                "AND state IN ('pending','approved')",(self.rel,)).fetchone()
            if not self.store.admits(self.rel) or counts[0] >= 128 or counts[1] >= 32:
                return "decline"
            self.store.insert_item(self.rel, "in", self.item_id, "offer", raw, state="pending")
            self._log("pending")
        elif self.store.admits(self.rel):      # 保留下限：重复 pending 不消耗保留带
            self._log("pending")
        return "defer"

    @atomic
    def approve(self, purpose: str, until_utc: str) -> str:
        """本地明确同意：pending → approved，写许可。"""
        purpose_row = self.store.db.execute("SELECT purpose FROM contacts WHERE rel=? LIMIT 1",
                                            (self.rel,)).fetchone()
        if ((purpose_row and purpose_row["purpose"] != purpose) or self.state != "pending" or self.relationship["phase"] != "active"
                or not future(until_utc) or not purpose.strip()):
            self._log("stop")
            return "stop"
        r = self.row
        self.store.set_state(self.rel, "in", self.item_id, "approved")
        self.store.put_grant(self.rel, self.item_id, epoch=self.relationship["epoch"],
                             raw_digest=sha256_hex(bytes(r["raw"])), until_utc=until_utc,
                             purpose=purpose, state="live")
        self._log("approved")
        return "local"

    @atomic
    def deny(self) -> str:
        if self.state != "pending":
            raise ValueError("deny assumes pending")
        self.store.set_state(self.rel, "in", self.item_id, "refused")
        self._log("refused")
        return "local"

    @atomic
    def revoke(self) -> str:
        """撤回：还没存下的许可作废；已保存的事实不动。在途窗口留给下一帧判。"""
        st = self.state
        if st in ("pending", "approved"):
            self.store.set_state(self.rel, "in", self.item_id, "revoked")
            if self.store.grant(self.rel, self.item_id) is not None:
                self.store.set_grant_state(self.rel, self.item_id, "revoked")
            self.store.db.execute("DELETE FROM reserved WHERE rel=? AND id=?",(self.rel,self.item_id))
            self._log("revoked")
        else:
            self._log("revoke-local")
        return "local"

    def drop(self) -> str:
        """连接断了：单轮放行失效，持久许可本身不变。"""
        self._close_window()
        self._log("offline")
        return "offline"

    @atomic
    def on_bytes(self, data: bytes) -> str:
        """收到紧随许可的正文。长度与摘要都要核对。"""
        if not self._window:
            self._log("close")
            return "close"
        if self.relationship["phase"] != "active":
            self._close_window()
            self._log("stop")
            return "stop"
        if self.state != "approved" or not self.room:
            self._close_window()
            self._log("decline")
            return "decline"

        offer = json.loads(bytes(self.row["raw"]).decode("utf-8"))
        if len(data) != offer["size"] or sha256_hex(data) != offer["sha256"]:
            self._close_window()
            self._log("close")
            return "close"

        if not self.store.store_bytes(self.rel, self.item_id, data,
                                      epoch=self.relationship["epoch"], session_id=self.session_id):
            self._close_window()
            self._log("decline")
            return "decline"
        self._window = False
        return "commit"

    def on_corrupt(self) -> str:
        """摘要或长度不符：关掉本轮，不写。"""
        self._close_window()
        self._log("close")
        return "close"

    @atomic
    def on_changed(self, raw: bytes) -> str:
        """同号异文：原件不动，只记分歧。"""
        if self.state == "empty":
            raise ValueError("changed assumes an existing original")
        self._log("conflict", sha256_hex(raw))
        self._close_window()
        return "conflict"

    @atomic
    def ack(self) -> str:
        if self.state != "stored":
            raise ValueError("ack assumes committed")
        if self.relationship["phase"] == "active" and self.relationship["disclose_stored"]:
            return "receipt"
        return "stop"

    def hide(self) -> str:
        """禁止向对端披露保存历史。"""
        self.store.set_disclose(self.rel, 0)
        self._log("hidden")
        return "local"

    @atomic
    def pin_changed(self) -> str:
        """旧绑定冻结：保留已发生的事实，停止继续使用旧放行。"""
        self._close_window()
        self.store.freeze(self.rel)
        self._log("stop")
        return "stop"

    def set_full(self) -> str:
        self.room = False
        self._log("full")
        return "local"


def utc_plus(hours: int = 24) -> str:
    import datetime
    return utc(datetime.datetime.now(datetime.timezone.utc) + datetime.timedelta(hours=hours))
