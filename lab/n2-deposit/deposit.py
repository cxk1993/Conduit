"""Conduit N2 · 错峰与代存（本地实验，合成数据）。

三方永不同时在线：
  寄件人 S  → deposit → 保管目录 K ← take ← 收件人 R
保管者只知道取件代号、大小、期限、委托范围和状态，看不到内容
（内容用收件人公钥封装，保管者没有私钥）。

schema v3（2027-01-02 合同确认）：每张新票有三个时刻
  T = expires_at   首次取件截止（deposited 到 T → expired/missed）
  R = recover_until 中断恢复截止：首次成功取件时一次定为 min(now+recover_span, H)，之后不刷新
  H = hard_until   保管硬截止（claimed 到 H → expired/unknown，释放配额）
R 到 H 之间：take 抛 RecoveryClosed（state 仍是 claimed），confirm 仍可结清。
旧 v2 库继续按旧规则工作（claimed 可一直重取、无 H）；v1 仍拒。
"""
from __future__ import annotations

import os
import secrets
import sqlite3
import time
from pathlib import Path

from cryptography.exceptions import InvalidTag
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric.x25519 import (
    X25519PrivateKey,
    X25519PublicKey,
)
from cryptography.hazmat.primitives.ciphers.aead import AESGCM
from cryptography.hazmat.primitives.kdf.hkdf import HKDF

MAX_PAYLOAD = 64 * 1024   # 合成小邀请的量级
MAX_ITEMS = 64            # 一个保管目录最多几件
SCHEMA_VERSION = 3
LEGACY_VERSIONS = (2,)    # 旧 v2 库继续按旧规则可用
LEASE = 600               # v2 旧语义里的租约；v3 用每票的 recover_span
DEFAULT_RECOVER_SPAN = 600

DDL_V3 = """
CREATE TABLE IF NOT EXISTS deposit(
 ticket TEXT PRIMARY KEY,
 blob BLOB NOT NULL,
 size INTEGER NOT NULL CHECK(size >= 0),
 expires_at INTEGER NOT NULL,
 purpose TEXT NOT NULL,
 state TEXT NOT NULL CHECK(state IN ('deposited','claimed','taken','expired','refused')),
 created_at INTEGER NOT NULL,
 attempts INTEGER NOT NULL DEFAULT 0,
 claim_until INTEGER NOT NULL DEFAULT 0,
 hard_until INTEGER NOT NULL,
 recover_span INTEGER NOT NULL CHECK(recover_span > 0),
 recover_until INTEGER NOT NULL DEFAULT 0,
 expired_reason TEXT
) STRICT;
PRAGMA user_version=3;
"""


class DepositError(Exception):
    pass


class KeeperGone(DepositError):
    """保管目录没了（保管者下线或跑了）。"""


class NoSuchTicket(DepositError):
    pass


class Taken(DepositError):
    """已确认结清（confirmed）。"""


class NotTaken(DepositError):
    """还没取件，不能 confirm。"""


class Expired(DepositError):
    """票已过期。reason: 'missed'（未首取到 T）或 'unknown'（已取未结清到 H）。"""

    def __init__(self, ticket, reason=None):
        super().__init__(ticket)
        self.ticket = ticket
        self.reason = reason


class RecoveryClosed(DepositError):
    """已过 R：不再发正文；票仍是 claimed，H 之前仍可 confirm 结清。"""


class Refused(DepositError):
    """保管者拒绝继续保管。"""


class BadKey(DepositError):
    """口令不对、密文坏了、或 aad 不符。次数记在 attempts。"""


class Quota(DepositError):
    pass


class AlreadyExists(DepositError):
    """显式 ticket 已被占用（同号重试）；原记录原样保留，不覆盖。"""


def _now(now) -> int:
    return int(time.time()) if now is None else int(now)


# ---------- 密钥 ----------

def new_keypair() -> tuple[bytes, bytes]:
    """(私钥 32B, 公钥 32B)，raw 字节。"""
    priv = X25519PrivateKey.generate()
    return (
        priv.private_bytes(serialization.Encoding.Raw,
                           serialization.PrivateFormat.Raw,
                           serialization.NoEncryption()),
        priv.public_key().public_bytes(serialization.Encoding.Raw,
                                       serialization.PublicFormat.Raw),
    )


def _seal(recipient_pub: bytes, payload: bytes, aad: bytes) -> bytes:
    eph = X25519PrivateKey.generate()
    shared = eph.exchange(X25519PublicKey.from_public_bytes(recipient_pub))
    key = HKDF(algorithm=hashes.SHA256(), length=32, salt=None,
               info=b"conduit-n2-deposit").derive(shared)
    nonce = os.urandom(12)
    ct = AESGCM(key).encrypt(nonce, payload, aad)
    return (eph.public_key().public_bytes(serialization.Encoding.Raw,
                                          serialization.PublicFormat.Raw)
            + nonce + ct)


def _open(recipient_priv: bytes, blob: bytes, aad: bytes) -> bytes:
    if len(blob) < 32 + 12 + 16:
        raise BadKey("blob too short")
    eph_pub, nonce, ct = blob[:32], blob[32:44], blob[44:]
    priv = X25519PrivateKey.from_private_bytes(recipient_priv)
    shared = priv.exchange(X25519PublicKey.from_public_bytes(eph_pub))
    key = HKDF(algorithm=hashes.SHA256(), length=32, salt=None,
               info=b"conduit-n2-deposit").derive(shared)
    try:
        return AESGCM(key).decrypt(nonce, ct, aad)
    except InvalidTag as e:
        raise BadKey("cannot open") from e


def _aad(ticket: str, expires_at: int) -> bytes:
    return f"n2-v1|{ticket}|{int(expires_at)}".encode()


# ---------- 保管目录 ----------

def init_keeper(path) -> Path:
    """建新库（v3）；已有 v2/v3 库原样可用（v2 按旧规则），其它版本拒绝。"""
    path = Path(path)
    path.mkdir(parents=True, exist_ok=True)
    dbp = path / "state.sqlite"
    if dbp.exists():
        conn = sqlite3.connect(dbp, timeout=5)
        try:
            ver = conn.execute("PRAGMA user_version").fetchone()[0]
        finally:
            conn.close()
        if ver != SCHEMA_VERSION and ver not in LEGACY_VERSIONS:
            raise DepositError(f"existing keeper schema v{ver} not supported; use a new path")
        return path
    db = sqlite3.connect(dbp, isolation_level=None, timeout=5)
    db.executescript(DDL_V3)
    db.close()
    return path


def _conn(keeper) -> sqlite3.Connection:
    path = Path(keeper) / "state.sqlite"
    if not path.exists():
        raise KeeperGone(str(keeper))
    db = sqlite3.connect(path, isolation_level=None, timeout=5)
    db.execute("PRAGMA synchronous=FULL")
    db.row_factory = sqlite3.Row
    ver = db.execute("PRAGMA user_version").fetchone()[0]
    if ver != SCHEMA_VERSION and ver not in LEGACY_VERSIONS:
        db.close()
        raise DepositError("keeper schema version mismatch")
    return db


def _ver(db: sqlite3.Connection) -> int:
    return db.execute("PRAGMA user_version").fetchone()[0]


def deposit(keeper, payload: bytes, recipient_pub: bytes, expires_at: int,
            purpose: str, *, now=None, ticket: str | None = None,
            hard_until: int | None = None, recover_span: int = DEFAULT_RECOVER_SPAN) -> str:
    """寄件人放入一份密封件。返回取件代号。

    v3 新票：必须给 hard_until（H）；要求 now < T <= H，recover_span 正整数。
    v2 旧库：保持老行为（只认 expires_at；提供 hard_until 会报 ValueError）。"""
    if len(payload) > MAX_PAYLOAD:
        raise Quota("payload too large")
    now_i = _now(now)
    expires_at = int(expires_at)
    if expires_at <= now_i:
        raise Expired("already expired")

    db = _conn(keeper)
    try:
        ver = _ver(db)
        ticket = ticket or secrets.token_hex(16)
        blob = _seal(recipient_pub, payload, _aad(ticket, expires_at))
        if ver == 2:
            if hard_until is not None:
                raise ValueError("v2 keeper does not take hard_until")
            db.execute("BEGIN IMMEDIATE")
            _sweep(db, now_i)
            n = db.execute(
                "SELECT COUNT(*) FROM deposit WHERE state IN ('deposited','claimed')").fetchone()[0]
            if n >= MAX_ITEMS:
                raise Quota("keeper full")
            try:
                db.execute(
                    "INSERT INTO deposit(ticket,blob,size,expires_at,purpose,state,created_at) "
                    "VALUES(?,?,?,?,?,'deposited',?)",
                    (ticket, blob, len(payload), expires_at, purpose, now_i))
            except sqlite3.IntegrityError as e:
                raise AlreadyExists(ticket) from e
            db.execute("COMMIT")
            return ticket

        # ---- v3 ----
        if hard_until is None:
            raise ValueError("v3 needs hard_until (H)")
        hard_until = int(hard_until)
        if not (now_i < expires_at <= hard_until):
            raise ValueError("need now < T <= H")
        if not isinstance(recover_span, int) or isinstance(recover_span, bool) or recover_span <= 0:
            raise ValueError("recover_span must be a positive integer")

        db.execute("BEGIN IMMEDIATE")
        _sweep(db, now_i)
        n = db.execute(
            "SELECT COUNT(*) FROM deposit WHERE state IN ('deposited','claimed')").fetchone()[0]
        if n >= MAX_ITEMS:
            raise Quota("keeper full")
        try:
            db.execute(
                "INSERT INTO deposit(ticket,blob,size,expires_at,purpose,state,created_at,"
                "hard_until,recover_span) VALUES(?,?,?,?,?,'deposited',?,?,?)",
                (ticket, blob, len(payload), expires_at, purpose, now_i, hard_until, recover_span))
        except sqlite3.IntegrityError as e:
            raise AlreadyExists(ticket) from e
        db.execute("COMMIT")
        return ticket
    except BaseException:
        try:
            db.execute("ROLLBACK")
        except Exception:
            pass
        db.close()
        raise
    finally:
        try:
            db.close()
        except Exception:
            pass


def _sweep(db, now: int) -> int:
    """把到期的票标 expired。v2：只扫 deposited→expires_at；v3：再加上 claimed→hard_until。"""
    ver = _ver(db)
    cur = db.execute(
        "UPDATE deposit SET state='expired' WHERE state='deposited' AND expires_at <= ?",
        (now,))
    n = cur.rowcount
    if ver >= 3:
        n += db.execute(
            "UPDATE deposit SET state='expired', expired_reason='unknown' "
            "WHERE state='claimed' AND hard_until <= ?", (now,)).rowcount
        db.execute("UPDATE deposit SET expired_reason='missed' "
                   "WHERE state='expired' AND expired_reason IS NULL")
    return n


def sweep_expired(keeper, *, now=None) -> int:
    db = _conn(keeper)
    try:
        db.execute("BEGIN IMMEDIATE")
        n = _sweep(db, _now(now))
        db.execute("COMMIT")
        return n
    finally:
        db.close()


def list_deposits(keeper, *, now=None) -> list[dict]:
    """保管者视角：只有号、大小、期限、范围、状态。没有内容。"""
    db = _conn(keeper)
    try:
        ver = _ver(db)
        db.execute("BEGIN IMMEDIATE")
        _sweep(db, _now(now))
        db.execute("COMMIT")
        if ver == 2:
            rows = db.execute(
                "SELECT ticket,size,expires_at,purpose,state,created_at,attempts,claim_until "
                "FROM deposit ORDER BY created_at, ticket").fetchall()
        else:
            rows = db.execute(
                "SELECT ticket,size,expires_at,purpose,state,created_at,attempts,"
                "hard_until,recover_span,recover_until,expired_reason "
                "FROM deposit ORDER BY created_at, ticket").fetchall()
        return [dict(r) for r in rows]
    finally:
        db.close()


def purge_report(keeper, *, now=None) -> dict:
    """只读清点（不删任何 BLOB）：活动槽数 + 终态票可释放的逻辑字节 + 每张终态的凭据字段。

    分层：活动槽（deposited+claimed 数）/ 按状态分组的逻辑字节（size 之和）/ 不动文件。
    终态 = taken | expired | refused；凭据保留 ticket、state、expired_reason、size。
    """
    now_i = _now(now)
    rows = list_deposits(keeper, now=now_i)  # 内部会先 sweep 到 now 再列
    active = [r for r in rows if r["state"] in ("deposited", "claimed")]
    terminal = [r for r in rows if r["state"] in ("taken", "expired", "refused")]
    return {
        "active_slots": len(active),
        "terminal": [
            {"ticket": r["ticket"], "state": r["state"],
             "expired_reason": r.get("expired_reason"), "size": r["size"]}
            for r in terminal
        ],
        "reclaimable_bytes": sum(r["size"] for r in terminal),
        "blob_bytes_total": sum(r["size"] for r in rows),
    }

def take(keeper, ticket: str, recipient_priv: bytes, *, now=None) -> bytes:
    """收件人取件。

    v3：deposited 且 now<T → 首取成功，进入 claimed，R=min(now+span,H)（一次定死）；
        claimed 且 now<R → 同件重取；R<=now<H → RecoveryClosed（仍 claimed）；
        任何 now>=H 的 claimed → expired(unknown) → Expired；deposited 的 now>=T → expired(missed) → Expired。
    v2 旧库：保持旧规则（claimed 可一直重取、每次续 claim_until）。"""
    now_i = _now(now)
    db = _conn(keeper)
    try:
        ver = _ver(db)
        db.execute("BEGIN IMMEDIATE")
        row = db.execute("SELECT * FROM deposit WHERE ticket=?", (ticket,)).fetchone()
        if row is None:
            db.execute("ROLLBACK")
            raise NoSuchTicket(ticket)
        st = row["state"]
        if st == "taken":
            db.execute("ROLLBACK")
            raise Taken(ticket)
        if st == "refused":
            db.execute("ROLLBACK")
            raise Refused(ticket)

        if ver == 2:
            if st == "claimed":
                pass  # v2 老规则：claimed 之后期限不管、可一直重取
            elif st == "expired" or row["expires_at"] <= now_i:
                if st != "expired":
                    db.execute("UPDATE deposit SET state='expired' WHERE ticket=?", (ticket,))
                    db.execute("COMMIT")
                else:
                    db.execute("ROLLBACK")
                raise Expired(ticket)
            try:
                payload = _open(recipient_priv, bytes(row["blob"]), _aad(ticket, row["expires_at"]))
            except BadKey:
                db.execute("UPDATE deposit SET attempts=attempts+1 WHERE ticket=?", (ticket,))
                db.execute("COMMIT")
                raise
            db.execute("UPDATE deposit SET state='claimed', claim_until=? WHERE ticket=?",
                       (now_i + LEASE, ticket))
            db.execute("COMMIT")
            return payload

        # ---- v3 ----
        if st == "expired":
            db.execute("ROLLBACK")
            raise Expired(ticket, row["expired_reason"])
        if st == "deposited":
            if now_i >= row["expires_at"]:
                db.execute("UPDATE deposit SET state='expired', expired_reason='missed' WHERE ticket=?",
                           (ticket,))
                db.execute("COMMIT")
                raise Expired(ticket, "missed")
            try:
                payload = _open(recipient_priv, bytes(row["blob"]), _aad(ticket, row["expires_at"]))
            except BadKey:
                db.execute("UPDATE deposit SET attempts=attempts+1 WHERE ticket=?", (ticket,))
                db.execute("COMMIT")
                raise
            r_until = min(now_i + int(row["recover_span"]), int(row["hard_until"]))
            db.execute("UPDATE deposit SET state='claimed', recover_until=? WHERE ticket=?",
                       (r_until, ticket))
            db.execute("COMMIT")
            return payload

        # state == claimed
        if now_i >= row["hard_until"]:
            db.execute("UPDATE deposit SET state='expired', expired_reason='unknown' WHERE ticket=?",
                       (ticket,))
            db.execute("COMMIT")
            raise Expired(ticket, "unknown")
        if now_i >= row["recover_until"]:
            db.execute("ROLLBACK")
            raise RecoveryClosed(ticket)
        try:
            payload = _open(recipient_priv, bytes(row["blob"]), _aad(ticket, row["expires_at"]))
        except BadKey:
            db.execute("UPDATE deposit SET attempts=attempts+1 WHERE ticket=?", (ticket,))
            db.execute("COMMIT")
            raise
        db.execute("COMMIT")
        return payload
    finally:
        db.close()


def confirm(keeper, ticket: str, *, now=None) -> str:
    """收件端把正文写进自己的收件库之后结清。幂等：重复 confirm 返回 already。

    v3：claimed 且 now<H → taken；claimed 且 now>=H → expired(unknown) → Expired；
        deposited 且 now<T → NotTaken；deposited 且 now>=T → expired(missed) → Expired。
    v2：老行为。"""
    now_i = _now(now)
    db = _conn(keeper)
    try:
        ver = _ver(db)
        db.execute("BEGIN IMMEDIATE")
        row = db.execute("SELECT * FROM deposit WHERE ticket=?", (ticket,)).fetchone()
        if row is None:
            db.execute("ROLLBACK")
            raise NoSuchTicket(ticket)
        st = row["state"]
        if st == "taken":
            db.execute("ROLLBACK")
            return "already"
        if st == "refused":
            db.execute("ROLLBACK")
            raise Refused(ticket)

        if ver == 2:
            if st == "expired":
                db.execute("ROLLBACK")
                raise Expired(ticket)
            if st == "deposited":
                db.execute("ROLLBACK")
                raise NotTaken(ticket)
            db.execute("UPDATE deposit SET state='taken' WHERE ticket=?", (ticket,))
            db.execute("COMMIT")
            return "confirmed"

        # ---- v3 ----
        if st == "expired":
            db.execute("ROLLBACK")
            raise Expired(ticket, row["expired_reason"])
        if st == "deposited":
            if now_i >= row["expires_at"]:
                db.execute("UPDATE deposit SET state='expired', expired_reason='missed' WHERE ticket=?",
                           (ticket,))
                db.execute("COMMIT")
                raise Expired(ticket, "missed")
            db.execute("ROLLBACK")
            raise NotTaken(ticket)
        # claimed
        if now_i >= row["hard_until"]:
            db.execute("UPDATE deposit SET state='expired', expired_reason='unknown' WHERE ticket=?",
                       (ticket,))
            db.execute("COMMIT")
            raise Expired(ticket, "unknown")
        db.execute("UPDATE deposit SET state='taken' WHERE ticket=?", (ticket,))
        db.execute("COMMIT")
        return "confirmed"
    finally:
        db.close()


def keeper_refuse(keeper, ticket: str, *, now=None) -> None:
    """保管者可以不干了：只说这一件不保管，内容原样留着等主人处理或清理。

    v3：同一事务里按 now 先判到期——deposited 过 T 记 expired/missed、claimed 过 H 记
    expired/unknown（不再改 refused），与「先 sweep 再拒保」结果一致；未到期才 refused。
    v2：老行为（不看时间）。"""
    now_i = _now(now)
    db = _conn(keeper)
    try:
        db.execute("BEGIN IMMEDIATE")
        ver = _ver(db)
        row = db.execute("SELECT * FROM deposit WHERE ticket=?", (ticket,)).fetchone()
        if row is None:
            db.execute("ROLLBACK")
            raise NoSuchTicket(ticket)
        st = row["state"]
        if st in ("deposited", "claimed"):
            if ver >= 3:
                if st == "deposited" and now_i >= row["expires_at"]:
                    db.execute("UPDATE deposit SET state='expired', expired_reason='missed' "
                               "WHERE ticket=?", (ticket,))
                    db.execute("COMMIT")
                    return
                if st == "claimed" and now_i >= row["hard_until"]:
                    db.execute("UPDATE deposit SET state='expired', expired_reason='unknown' "
                               "WHERE ticket=?", (ticket,))
                    db.execute("COMMIT")
                    return
            db.execute("UPDATE deposit SET state='refused' WHERE ticket=?", (ticket,))
        db.execute("COMMIT")
    finally:
        db.close()
