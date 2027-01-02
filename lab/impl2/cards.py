# impl2 · 建立关系（只照 handoff/H1/SPEC.md §二 写，不复用 lab/0.3 的代码）
#
# 一条联系卡 = 一段线索，不是资格。双方各自核对「证书指纹」与「整张卡的原字节摘要」，
# 双方各自确认之后才在自己的库里绑定；卡一经消费不能再授资格；到期即过期。

from __future__ import annotations

import datetime
import hashlib
import ipaddress
import json
import os
import re
import sqlite3
import uuid
from pathlib import Path

CARD_V = 1
CARD_MAX = 16 << 10
NAME_MAX, PURPOSE_MAX, NOTE_MAX = 128, 512, 512
FIELDS = {"v", "kind", "card_id", "peer_fingerprint", "peer_name", "entries", "purpose", "expires"}
OPTIONAL = {"note"}
TRANSPORT = "tls-ws"
HEX64 = re.compile(r"[0-9a-f]{64}")
UTCZ = re.compile(r"\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}Z")


class CardError(ValueError):
    """联系卡不合规格（一律拒绝，不猜）。"""


def now_utc() -> datetime.datetime:
    return datetime.datetime.now(datetime.timezone.utc)


def _b(s: str) -> bytes:
    return s.encode("utf-8")


def digest(raw: bytes) -> str:
    return hashlib.sha256(raw).hexdigest()


def _load_pairs(items):
    obj = dict(items)
    if len(obj) != len(items):
        raise CardError("duplicate property")
    return obj


def decode_card(raw: bytes, *, at: datetime.datetime | None = None):
    """严格解析联系卡：字段、字节上限、IPv4/端口、时间格式。多余键与坏类型一律拒。"""
    if not isinstance(raw, bytes) or not (0 < len(raw) <= CARD_MAX):
        raise CardError("card size")
    if raw.startswith(b"\xef\xbb\xbf"):
        raise CardError("BOM not allowed")
    try:
        card = json.loads(raw.decode("utf-8"), object_pairs_hook=_load_pairs)
    except UnicodeDecodeError:
        raise CardError("not utf-8") from None
    except json.JSONDecodeError:
        raise CardError("not json") from None
    if not isinstance(card, dict):
        raise CardError("object expected")
    keys = set(card)
    if not keys <= FIELDS | OPTIONAL:
        raise CardError("unknown field")
    if not FIELDS <= keys:
        raise CardError("missing field")
    if type(card["v"]) is not int or card["v"] != CARD_V or isinstance(card["v"], bool):
        raise CardError("bad v")
    if card["kind"] != "contact-card":
        raise CardError("bad kind")
    cid = card["card_id"]
    if not isinstance(cid, str) or re.fullmatch(r"[0-9a-f-]{36}", cid) is None or str(uuid.UUID(cid)) != cid:
        raise CardError("bad card_id")
    fp = card["peer_fingerprint"]
    if not isinstance(fp, str) or HEX64.fullmatch(fp) is None:
        raise CardError("bad fingerprint")
    for key, cap in (("peer_name", NAME_MAX), ("purpose", PURPOSE_MAX)):
        val = card[key]
        if not isinstance(val, str) or not _b(val) or len(_b(val)) > cap:
            raise CardError("bad " + key)
    if not card["purpose"].strip():
        raise CardError("empty purpose")
    if "note" in card and (not isinstance(card["note"], str) or len(_b(card["note"])) > NOTE_MAX):
        raise CardError("bad note")

    exp = card["expires"]
    if not isinstance(exp, str) or UTCZ.fullmatch(exp) is None:
        raise CardError("bad expires")
    if fp == "0" * 64:
        raise CardError("zero fingerprint is a placeholder, not a credential")

    entries = card["entries"]
    if not isinstance(entries, list) or len(entries) > 8:
        raise CardError("bad entries")
    for e in entries:
        if not isinstance(e, dict) or set(e) != {"transport", "host", "port"}:
            raise CardError("bad entry shape")
        if e["transport"] != TRANSPORT:
            raise CardError("unknown transport")
        if not isinstance(e["host"], str):
            raise CardError("host must be numeric IPv4")
        try:
            ip = ipaddress.IPv4Address(e["host"])
        except ipaddress.AddressValueError:
            raise CardError("host must be numeric IPv4") from None
        if isinstance(e["port"], bool) or not isinstance(e["port"], int) or not 1 <= e["port"] <= 65535:
            raise CardError("bad port")
        if ip.is_unspecified or ip.is_multicast or ip.packed == b"\xff\xff\xff\xff":
            raise CardError("unusable host")

    moment = at or now_utc()
    # 「当前时间等于截止点即过期」
    if exp <= (moment.astimezone(datetime.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")):
        raise CardError("expired")
    return card


def encode_card(card: dict) -> bytes:
    """发卡时用的字节序 = 之后核对摘要的字节序，所以不许重排。"""
    return json.dumps(card, ensure_ascii=False, separators=(",", ":")).encode("utf-8")


def _scope(host: str) -> str:
    """入口的地址类别。命名跟《提案-公网显式段许可路径》对齐（private4 / public4）。

    比丢 13:05 复核第 2 条：不能把组播 / 保留 / 链路本地这些怪类一律兜成 public——
    它们既不该出现在联系卡上，也不该进我们的入口表，所以直接拒。
    """
    ip = ipaddress.IPv4Address(host)
    if ip.is_loopback:
        return "loopback"
    if ip.is_multicast or ip.is_unspecified or ip.is_reserved or ip.is_link_local:
        raise CardError("address class not allowed for an endpoint")
    if ip.is_private:
        return "private4"
    return "public4"


def issue(store, name: str, purpose: str, entries, *, ttl_hours: int = 24, note: str | None = None) -> dict:
    """在本节点目录里生成一套密钥/自签证书，并写出一张让别人来配对的卡。"""
    from cryptography import x509
    from cryptography.hazmat.primitives import hashes, serialization
    from cryptography.hazmat.primitives.asymmetric import ec
    from cryptography.x509.oid import NameOID

    if entries is None:
        entries = []
    for host, port in entries:
        ip = ipaddress.IPv4Address(host)
        if not 1 <= int(port) <= 65535:
            raise CardError("bad port")
        # 类别判定统一走 _scope()（会拒组播/保留/链路本地）；这里只管公网那道闸
        if _scope(host) == "public4" and os.environ.get("CONDUIT_ALLOW_PUBLIC") != "1":
            raise CardError("public IPv4 entry needs CONDUIT_ALLOW_PUBLIC=1")

    own = str(uuid.uuid4())
    folder = Path(store.path).parent / own
    folder.mkdir(parents=True, exist_ok=True)

    key = ec.generate_private_key(ec.SECP256R1())
    now = now_utc().replace(microsecond=0)
    # 「实际签发时默认 24 小时，且不越过证书有效期」
    not_after = min(now + datetime.timedelta(days=7), now + datetime.timedelta(hours=ttl_hours))
    subject = issuer = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, "inbox.invalid")])
    cert = (
        x509.CertificateBuilder()
        .subject_name(subject).issuer_name(issuer)
        .public_key(key.public_key()).serial_number(x509.random_serial_number())
        .not_valid_before(now - datetime.timedelta(minutes=5))
        .not_valid_after(now + datetime.timedelta(days=7))
        .add_extension(x509.SubjectAlternativeName([x509.DNSName("inbox.invalid")]), critical=False)
        # 互通实测：参考实现要求卡上证书带 BasicConstraints 且 CA=False
        # （CA:TRUE 被拒为 invalid format；没有该扩展报 ExtensionNotFound）。SPEC 未写。
        .add_extension(x509.BasicConstraints(ca=False, path_length=None), critical=True)
        .sign(key, hashes.SHA256())
    )
    der = cert.public_bytes(serialization.Encoding.DER)
    key_path = folder / "key.pem"
    cert_path = folder / "public.pem"
    key_path.write_bytes(key.private_bytes(
        serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8, serialization.NoEncryption()))
    cert_path.write_bytes(cert.public_bytes(serialization.Encoding.PEM))
    fingerprint = digest(der)

    card = {
        "v": CARD_V, "kind": "contact-card", "card_id": str(uuid.uuid4()),
        "peer_fingerprint": fingerprint, "peer_name": name,
        "entries": [{"transport": TRANSPORT, "host": h, "port": int(p)} for h, p in entries],
        "purpose": purpose,
        "expires": (now + datetime.timedelta(hours=ttl_hours)).strftime("%Y-%m-%dT%H:%M:%SZ"),
    }
    if note is not None:
        card["note"] = note
    raw = encode_card(card)
    if len(raw) > CARD_MAX:
        raise CardError("card too big")
    path = folder / "card.json"
    path.write_bytes(raw)
    decode_card(raw)   # 自己发的卡自己先按同一套规矩验一遍

    with store.txn():
        store.db.execute(
            "INSERT INTO contacts(card_id,rel,purpose,card_digest,expires_utc,state) VALUES(?,?,?,?,?,?)",
            (card["card_id"], None, purpose, digest(raw), card["expires"], "issued"),
        )
    return {"own": own, "card_id": card["card_id"], "card_hash": digest(raw),
            "fingerprint": fingerprint, "path": str(path), "public": str(cert_path),
            "expires": card["expires"]}


def bind(store, own: str, card_path, cert_path, card_hash: str, fingerprint: str) -> str:
    """把别人交来的卡与公开证书绑成本地关系。核对整卡摘要 + DER 指纹，缺一不绑。"""
    card_path, cert_path = Path(card_path), Path(cert_path)
    raw = card_path.read_bytes()
    if digest(raw) != card_hash:
        raise CardError("card bytes do not match the agreed digest")
    card = decode_card(raw)
    # 同版对齐（webgpt-ningxi 18）：用途解码后字符串精确相等——
    # lab/0.3 的 pair 会报 purpose differs；不裁剪、不翻译、不让模型猜。
    # #19 修正（webgpt-05 对读）：只比「本次这一对」里我自己那张卡的用途——
    # 就是 own 目录里那张 card.json。本地同时筹备第二项工作（另有一张异用途 issued 卡）
    # 也不该影响本次绑定的结论。own 目录没卡时，退回本地 issued 集合（兼容旧调用）。
    own_card = Path(store.path).parent / own / "card.json"
    if own_card.exists():
        mine_purpose = decode_card(own_card.read_bytes())["purpose"]
        if card["purpose"] != mine_purpose:
            raise CardError("purpose differs")
    else:
        mine = [row["purpose"] for row in
                store.db.execute("SELECT purpose FROM contacts WHERE state='issued'").fetchall()]
        if mine and card["purpose"] not in mine:
            raise CardError("purpose differs")
    der = _der(cert_path)
    if digest(der) != fingerprint or card["peer_fingerprint"] != fingerprint:
        raise CardError("certificate fingerprint mismatch")

    rel = str(uuid.uuid4())
    with store.txn():
        row = store.db.execute("SELECT state FROM contacts WHERE card_id=?",
                               (card["card_id"],)).fetchone()
        if row and row["state"] in ("consumed", "revoked"):
            raise CardError("card already used or revoked")
        same = store.db.execute("SELECT card_digest FROM contacts WHERE card_id=?",
                                (card["card_id"],)).fetchone()
        if same and same["card_digest"] != card_hash:
            raise CardError("same card_id, different bytes")
        store.db.execute(
            "INSERT INTO relationship(rel,pin,phase,epoch,disclose_stored) VALUES(?,?,?,?,?)",
            (rel, fingerprint, "active", 1, 1),
        )
        store.db.execute(
            "INSERT OR REPLACE INTO contacts(card_id,rel,purpose,card_digest,expires_utc,state) "
            "VALUES(?,?,?,?,?,?)",
            (card["card_id"], rel, card["purpose"], card_hash, card["expires"], "consumed"),
        )
        # 指纹核对过就把对端公开证书留在本地：TLS 阶段要拿它当信任锚，并做有效期检查
        peer_dir = Path(store.path).parent / rel
        peer_dir.mkdir(parents=True, exist_ok=True)
        (peer_dir / "peer.pem").write_bytes(cert_path.read_bytes())
        for e in card["entries"]:
            scope = _scope(e["host"])
            # 网段策略归本方：对方卡上写了公网入口，本方没显式放行就不该入库（更不该被连）
            if scope == "public4" and os.environ.get("CONDUIT_ALLOW_PUBLIC") != "1":
                raise CardError("incoming card lists a public IPv4 entry; needs CONDUIT_ALLOW_PUBLIC=1")
            store.db.execute(
                "INSERT OR IGNORE INTO endpoint(rel,addr,port,local_scope,enabled) VALUES(?,?,?,?,0)",
                (rel, e["host"], e["port"], scope),
            )
    store.db.execute("INSERT INTO evidence(at_utc,rel,side,id,attempt_id,event,detail_digest) "
                     "VALUES(?,?,NULL,NULL,NULL,?,?)",
                     (_z(now_utc()), rel, "paired", fingerprint))
    return rel


def enable_endpoint(store, rel: str, host: str, port: int, *, on: bool = True) -> None:
    """入口逐项人工确认才生效（发卡的条目只是候选）。"""
    with store.txn():
        cur = store.db.execute("UPDATE endpoint SET enabled=? WHERE rel=? AND addr=? AND port=?",
                               (int(on), rel, host, int(port)))
        if cur.rowcount != 1:
            raise CardError("no such candidate endpoint")


def freeze(store, rel: str) -> None:
    """换证书 / 到期 / 疑似失陷：冻结旧绑定，历史只读留着，旧许可作废。"""
    with store.txn():
        cur = store.db.execute(
            "UPDATE relationship SET phase='frozen',epoch=epoch+1 WHERE rel=? AND phase='active'", (rel,))
        if not cur.rowcount:
            return
        store.db.execute("UPDATE contacts SET state='revoked' WHERE rel=?", (rel,))
        store.db.execute("UPDATE endpoint SET enabled=0 WHERE rel=?", (rel,))
    store.db.execute("INSERT INTO evidence(at_utc,rel,side,id,attempt_id,event,detail_digest) "
                     "VALUES(?,?,NULL,NULL,NULL,?,NULL)", (_z(now_utc()), rel, "frozen"))


def _der(path: Path) -> bytes:
    from cryptography import x509
    from cryptography.hazmat.primitives import serialization
    return x509.load_pem_x509_certificate(path.read_bytes()).public_bytes(
        serialization.Encoding.DER)


def _z(ts: datetime.datetime) -> str:
    return ts.astimezone(datetime.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
