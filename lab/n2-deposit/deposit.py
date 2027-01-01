"""Conduit N2 · 错峰与代存（本地实验，合成数据）。

三方永不同时在线：
  寄件人 S  → deposit → 保管目录 K ← take ← 收件人 R
保管者只知道取件代号、大小、期限、委托范围和状态，看不到内容
（内容用收件人公钥封装，保管者没有私钥）。

状态：deposited → taken | expired | refused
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
SCHEMA_VERSION = 2
LEASE = 600   # 取件租约（秒）：take 后未 confirm 的租期内可重取；confirm 才终局

DDL = """
CREATE TABLE IF NOT EXISTS deposit(
 ticket TEXT PRIMARY KEY,
 blob BLOB NOT NULL,
 size INTEGER NOT NULL CHECK(size >= 0),
 expires_at INTEGER NOT NULL,
 purpose TEXT NOT NULL,
 state TEXT NOT NULL CHECK(state IN ('deposited','claimed','taken','expired','refused')),
 created_at INTEGER NOT NULL,
 attempts INTEGER NOT NULL DEFAULT 0,
 claim_until INTEGER NOT NULL DEFAULT 0
) STRICT;
PRAGMA user_version=2;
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
    pass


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
    """只建新库；既有库版本不符（比如 v1）就拒绝，不擅自改 version 也不迁移。v2 已存在则幂等返回。"""
    path = Path(path)
    path.mkdir(parents=True, exist_ok=True)
    dbp = path / "state.sqlite"
    if dbp.exists():
        conn = sqlite3.connect(dbp, timeout=5)
        try:
            ver = conn.execute("PRAGMA user_version").fetchone()[0]
        finally:
            conn.close()
        if ver != SCHEMA_VERSION:
            raise DepositError(f"existing keeper schema v{ver} != v{SCHEMA_VERSION}; use a new path")
        return path
    db = sqlite3.connect(dbp, isolation_level=None, timeout=5)
    db.executescript(DDL)
    db.close()
    return path


def _conn(keeper) -> sqlite3.Connection:
    path = Path(keeper) / "state.sqlite"
    if not path.exists():
        raise KeeperGone(str(keeper))
    db = sqlite3.connect(path, isolation_level=None, timeout=5)
    db.execute("PRAGMA synchronous=FULL")
    db.row_factory = sqlite3.Row
    if db.execute("PRAGMA user_version").fetchone()[0] != SCHEMA_VERSION:
        db.close()
        raise DepositError("keeper schema version mismatch")
    return db


def deposit(keeper, payload: bytes, recipient_pub: bytes, expires_at: int,
            purpose: str, *, now=None, ticket: str | None = None) -> str:
    """寄件人放入一份密封件。返回取件代号（就是保管者能看到的那个号）。"""
    if len(payload) > MAX_PAYLOAD:
        raise Quota("payload too large")
    now_i = _now(now)
    expires_at = int(expires_at)
    if expires_at <= now_i:
        raise Expired("already expired")
    ticket = ticket or secrets.token_hex(16)
    blob = _seal(recipient_pub, payload, _aad(ticket, expires_at))
    db = _conn(keeper)
    try:
        db.execute("BEGIN IMMEDIATE")
        _sweep(db, now_i)  # 先回收已过期槽位，再数 active quota
        n = db.execute("SELECT COUNT(*) FROM deposit WHERE state IN ('deposited','claimed')").fetchone()[0]
        if n >= MAX_ITEMS:
            raise Quota("keeper full")
        try:
            db.execute(
                "INSERT INTO deposit(ticket,blob,size,expires_at,purpose,state,created_at) "
                "VALUES(?,?,?,?,?,'deposited',?)",
                (ticket, blob, len(payload), expires_at, purpose, now_i),
            )
        except sqlite3.IntegrityError as e:
            raise AlreadyExists(ticket) from e
        db.execute("COMMIT")
    except BaseException:
        db.execute("ROLLBACK")
        db.close()
        raise
    db.close()
    return ticket


def _sweep(db, now: int) -> int:
    cur = db.execute(
        "UPDATE deposit SET state='expired' WHERE state='deposited' AND expires_at <= ?",
        (now,),
    )
    return cur.rowcount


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
        db.execute("BEGIN IMMEDIATE")
        _sweep(db, _now(now))
        db.execute("COMMIT")
        rows = db.execute(
            "SELECT ticket,size,expires_at,purpose,state,created_at,attempts,claim_until "
            "FROM deposit ORDER BY created_at, ticket"
        ).fetchall()
        return [dict(r) for r in rows]
    finally:
        db.close()


def take(keeper, ticket: str, recipient_priv: bytes, *, now=None) -> bytes:
    """收件人取件。取到即进入 claimed（租约 LEASE 秒）：租期内可重取（崩溃恢复），
    租约过了也可重领；confirm 之后才终局 taken。过期/被拒/已结清给不同错；口令不对记一次尝试。"""
    now_i = _now(now)
    db = _conn(keeper)
    try:
        db.execute("BEGIN IMMEDIATE")
        row = db.execute("SELECT * FROM deposit WHERE ticket=?", (ticket,)).fetchone()
        if row is None:
            db.execute("ROLLBACK")
            raise NoSuchTicket(ticket)
        if row["state"] == "taken":
            db.execute("ROLLBACK")
            raise Taken(ticket)
        if row["state"] == "refused":
            db.execute("ROLLBACK")
            raise Refused(ticket)
        if row["state"] == "claimed":
            pass  # 已取到过：期限只管首次取件；租约与结清不受 expires_at 限制
        elif row["expires_at"] <= now_i:
            db.execute("UPDATE deposit SET state='expired' WHERE ticket=?", (ticket,))
            db.execute("COMMIT")
            raise Expired(ticket)
        try:
            payload = _open(recipient_priv, bytes(row["blob"]), _aad(ticket, row["expires_at"]))
        except BadKey:
            db.execute("UPDATE deposit SET attempts=attempts+1 WHERE ticket=?", (ticket,))
            db.execute("COMMIT")
            raise
        # deposited 或 claimed（租约内重取 / 租约过期重领）都放进 claimed 并续租
        db.execute("UPDATE deposit SET state='claimed', claim_until=? WHERE ticket=?",
                   (now_i + LEASE, ticket))
        db.execute("COMMIT")
        return payload
    except DepositError:
        raise
    finally:
        db.close()


def confirm(keeper, ticket: str, *, now=None) -> str:
    """收件端把正文写进自己的收件库之后结清。幂等：重复 confirm 返回 already，不产生新责任。
    还没取件不能确认（NotTaken）。"""
    db = _conn(keeper)
    try:
        db.execute("BEGIN IMMEDIATE")
        row = db.execute("SELECT state FROM deposit WHERE ticket=?", (ticket,)).fetchone()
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
        if st == "expired":
            db.execute("ROLLBACK")
            raise Expired(ticket)
        if st == "deposited":
            db.execute("ROLLBACK")
            raise NotTaken(ticket)
        db.execute("UPDATE deposit SET state='taken' WHERE ticket=?", (ticket,))
        db.execute("COMMIT")
        return "confirmed"
    finally:
        db.close()


def keeper_refuse(keeper, ticket: str) -> None:
    """保管者可以不干了：只说这一件不保管，内容原样留着等主人处理或清理。"""
    db = _conn(keeper)
    try:
        db.execute("BEGIN IMMEDIATE")
        row = db.execute("SELECT state FROM deposit WHERE ticket=?", (ticket,)).fetchone()
        if row is None:
            db.execute("ROLLBACK")
            raise NoSuchTicket(ticket)
        if row["state"] in ("deposited", "claimed"):
            db.execute("UPDATE deposit SET state='refused' WHERE ticket=?", (ticket,))
        db.execute("COMMIT")
    finally:
        db.close()
