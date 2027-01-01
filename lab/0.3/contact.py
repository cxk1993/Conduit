"""A node keeps one private key per invitation. Exchange only card.json and public.pem."""

import datetime as dt
import ipaddress
import re
from pathlib import Path

from cryptography import x509
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import ec
from cryptography.x509.oid import NameOID

from store import future, tx, utc
from wire import decode, digest, encode, identifier, new_id, require

UTC = dt.timezone.utc


def address(host, port):
    require(type(host) is str and type(port) is int and 1 <= port <= 65535)
    ip = ipaddress.IPv4Address(host)
    require(
        any(
            ip in ipaddress.ip_network(n)
            for n in ("10.0.0.0/8", "172.16.0.0/12", "192.168.0.0/16", "127.0.0.0/8")
        ),
        "scope",
    )
    return "loopback" if ip.is_loopback else "private4"


def parse(raw):
    card = decode(raw)
    required = {
        "v",
        "kind",
        "card_id",
        "peer_fingerprint",
        "peer_name",
        "entries",
        "purpose",
        "expires",
    }
    require(required <= set(card) <= required | {"note"})
    require(card["kind"] == "contact-card" and type(card["v"]) is int and card["v"] == 1)
    identifier(card["card_id"])
    require(re.fullmatch("[0-9a-f]{64}", card["peer_fingerprint"]))
    for name, limit in [("peer_name", 128), ("purpose", 512), ("note", 512)]:
        val = card.get(name, "")
        require(type(val) is str and len(val.encode()) <= limit)
    require(card["purpose"].strip() and future(card["expires"]), "expired or empty purpose")
    require(type(card["entries"]) is list and len(card["entries"]) <= 8)
    seen = set()
    for e in card["entries"]:
        require(set(e) == {"transport", "host", "port"} and e["transport"] == "tls-ws")
        address(e["host"], e["port"])
        seen.add((e["host"], e["port"]))
    require(len(seen) == len(card["entries"]))
    return card


def issue(store, label, purpose, entries):
    now = dt.datetime.now(UTC)
    ident = new_id()
    key = ec.generate_private_key(ec.SECP256R1())
    subject = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, "inbox.invalid")])
    cert = (
        x509.CertificateBuilder()
        .subject_name(subject)
        .issuer_name(subject)
        .public_key(key.public_key())
        .serial_number(x509.random_serial_number())
        .not_valid_before(now)
        .not_valid_after(now + dt.timedelta(days=7))
        .add_extension(x509.SubjectAlternativeName([x509.DNSName("inbox.invalid")]), False)
        .add_extension(x509.BasicConstraints(ca=False, path_length=None), True)
        .sign(key, hashes.SHA256())
    )
    fp = cert.fingerprint(hashes.SHA256()).hex()
    raw = encode(
        dict(
            v=1,
            kind="contact-card",
            card_id=ident,
            peer_fingerprint=fp,
            peer_name=label,
            entries=[dict(transport="tls-ws", host=h, port=p) for h, p in entries],
            purpose=purpose,
            expires=utc(now + dt.timedelta(days=1)),
        )
    )
    card = parse(raw)
    directory = store.path.parent / ident
    directory.mkdir(mode=0o700)
    (directory / "key.pem").write_bytes(
        key.private_bytes(
            serialization.Encoding.PEM,
            serialization.PrivateFormat.PKCS8,
            serialization.NoEncryption(),
        )
    )
    (directory / "public.pem").write_bytes(cert.public_bytes(serialization.Encoding.PEM))
    (directory / "card.json").write_bytes(raw)
    with tx(store.db):
        store.db.execute(
            "INSERT INTO contacts VALUES(?,NULL,?,?,?,'issued')",
            (ident, purpose, digest(raw), card["expires"]),
        )
    return {"own": ident, "card_hash": digest(raw), "fingerprint": fp}


def read_public(path):
    with Path(path).open("rb") as f:
        data = f.read(16385)
    require(0 < len(data) <= 16384)
    return data


def check_cert(pem):
    cert = x509.load_pem_x509_certificate(pem)
    require(cert.public_bytes(serialization.Encoding.PEM) == pem.replace(b"\r\n", b"\n"))
    require(
        cert.not_valid_before_utc <= dt.datetime.now(UTC) < cert.not_valid_after_utc, "expired cert"
    )
    require(
        isinstance(cert.public_key(), ec.EllipticCurvePublicKey)
        and isinstance(cert.public_key().curve, ec.SECP256R1)
    )
    require(not cert.extensions.get_extension_for_class(x509.BasicConstraints).value.ca)
    san = cert.extensions.get_extension_for_class(x509.SubjectAlternativeName).value
    require(san.get_values_for_type(x509.DNSName) == ["inbox.invalid"])
    cert.verify_directly_issued_by(cert)
    return cert.fingerprint(hashes.SHA256()).hex()


def pair(store, own, card_path, cert_path, card_hash, fingerprint):
    directory = store.path.parent / identifier(own)
    raw = read_public(card_path)
    pem = read_public(cert_path)
    require(digest(raw) == card_hash, "card mismatch")
    card = parse(raw)
    require(card["peer_fingerprint"] == fingerprint == check_cert(pem), "pin mismatch")
    ours = read_public(directory / "card.json")
    mine = parse(ours)
    require(
        mine["peer_fingerprint"] == check_cert(read_public(directory / "public.pem")) != fingerprint
    )
    require(mine["purpose"] == card["purpose"], "purpose differs")
    require(
        card["expires"] <= utc(x509.load_pem_x509_certificate(pem).not_valid_after_utc),
        "card exceeds certificate validity",
    )
    rel = new_id()
    with tx(store.db):
        c = store.db.execute("SELECT * FROM contacts WHERE card_id=?", (own,)).fetchone()
        require(
            c
            and c["state"] == "issued"
            and c["card_digest"] == digest(ours)
            and future(c["expires_utc"])
            and future(card["expires"]),
            "old or consumed card",
        )
        require(
            not store.db.execute(
                "SELECT 1 FROM contacts WHERE card_id=?", (card["card_id"],)
            ).fetchone(),
            "peer card reused or changed",
        )
        store.add_relationship(rel, fingerprint)
        store.db.execute("UPDATE contacts SET state='consumed',rel=? WHERE card_id=?", (rel, own))
        store.db.execute(
            "INSERT INTO contacts VALUES(?,?,?,?,?,'consumed')",
            (card["card_id"], rel, card["purpose"], card_hash, card["expires"]),
        )
        for e in card["entries"]:
            h, p = e["host"], e["port"]
            store.db.execute("INSERT INTO endpoint VALUES(?,?,?,?,0)", (rel, h, p, address(h, p)))
        store.add_evidence(rel, "paired", detail_digest=card_hash)
        # Use a fresh directory name. A failed transaction can leave inert public material only.
        folder = store.path.parent / rel
        folder.mkdir(mode=0o700)
        (folder / "peer.pem").write_bytes(pem)
        (folder / "own").write_text(own, encoding="ascii")
    return rel


def endpoint(store, rel, host, port, enabled):
    address(host, port)
    with tx(store.db):
        require(store.relationship(rel)["phase"] == "active")
        cur = store.db.execute(
            "UPDATE endpoint SET enabled=? WHERE rel=? AND addr=? AND port=?",
            (int(enabled), rel, host, port),
        )
        require(cur.rowcount == 1, "not on confirmed card")
        store.add_evidence(
            rel, "enable" if enabled else "disable", detail_digest=digest(encode([host, port]))
        )


def credentials(store, rel):
    folder = store.path.parent / identifier(rel)
    binding = store.relationship(rel)
    require(binding and binding["phase"] == "active", "inactive")
    try:
        own = identifier((folder / "own").read_text(encoding="ascii"))
        ours = store.path.parent / own
        saved = store.db.execute(
            "SELECT * FROM contacts WHERE card_id=? AND rel=? AND state='consumed'", (own, rel)
        ).fetchone()
        raw = read_public(ours / "card.json")
        require(saved and saved["card_digest"] == digest(raw))
        # Card expiry governs initial pairing; later sessions check certificates.
        require(decode(raw)["peer_fingerprint"] == check_cert(read_public(ours / "public.pem")))
        require(binding["pin"] == check_cert(read_public(folder / "peer.pem")))
    except Exception:
        store.freeze(rel)
        raise
    return ours, folder / "peer.pem"
