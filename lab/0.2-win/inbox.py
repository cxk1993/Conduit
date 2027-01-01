"""Conduit Inbox lab 0.2 — Windows port. One private state directory per relationship."""
import argparse
import asyncio
import datetime
import hashlib
import ipaddress
import json
import os
from pathlib import Path
import re
import sqlite3
import ssl
import uuid

from websockets.asyncio.client import connect
from websockets.asyncio.server import serve

from cryptography import x509
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import ec
from cryptography.x509.oid import NameOID

if os.name == "nt":
    import msvcrt
else:
    import fcntl


def lock_exclusive(handle):
    """One active transport per relationship directory. Raises OSError if busy."""
    if os.name == "nt":
        handle.seek(0)
        msvcrt.locking(handle.fileno(), msvcrt.LK_NBLCK, 1)
    else:
        fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)

PROTO = "conduit-inbox-lab2"
MAX = 1024 * 1024



def require(ok, reason="invalid input"):
    if not ok:
        raise ValueError(reason)


def digest(b):
    return hashlib.sha256(b).hexdigest()


def encode(m):
    return json.dumps(m, ensure_ascii=False, separators=(",", ":"), allow_nan=False)


def fresh():
    return str(uuid.uuid4())


def uid(s):
    require(type(s) is str and str(uuid.UUID(s)) == s, "expected UUID")
    return s


def unique(pairs):
    require(len(dict(pairs)) == len(pairs), "duplicate field")
    return dict(pairs)


def control(raw):
    require(type(raw) is str and len(raw.encode()) <= 16384, "control size")
    m = json.loads(raw, object_pairs_hook=unique)
    require(type(m) is dict)
    fields = {"message": {"text"}, "offer": {"size","sha256","rev"},
              "accept": {"reply_to"}, "decline": {"reply_to"},
              "receipt": {"reply_to","stage"}, "end": set()}
    k = m["type"]
    keys = fields[k] | {"type","id"}
    if k in ("message","offer") and "reply_to" in m:
        keys.add("reply_to")
    require(keys == set(m))
    uid(m["id"])
    if "reply_to" in m:
        uid(m["reply_to"])
    if k == "message":
        require(type(m["text"]) is str and len(m["text"].encode()) <= 8192)
    if k == "offer":
        require(type(m["size"]) is int and 0 <= m["size"] <= MAX)
        require(re.fullmatch("[0-9a-f]{64}", m["sha256"]))
        require(re.fullmatch("[a-zA-Z0-9_.-]{1,64}", m["rev"]))
    if k == "receipt":
        require(m["stage"] == "stored")
    return m


def fingerprint(path):
    return digest(ssl.PEM_cert_to_DER_cert(Path(path).read_text(encoding="utf-8")))


def init(root, days=7):
    root.mkdir(mode=0o700, exist_ok=False)
    key = ec.generate_private_key(ec.SECP256R1())
    name = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, "inbox.invalid")])
    now = datetime.datetime.now(datetime.timezone.utc)
    cert = (x509.CertificateBuilder()
            .subject_name(name).issuer_name(name)
            .public_key(key.public_key())
            .serial_number(x509.random_serial_number())
            .not_valid_before(now)
            .not_valid_after(now + datetime.timedelta(days=days))
            .add_extension(x509.SubjectAlternativeName([x509.DNSName("inbox.invalid")]),
                           critical=False)
            .add_extension(x509.BasicConstraints(ca=False, path_length=None), critical=True)
            .sign(key, hashes.SHA256()))
    (root / "key.pem").write_bytes(key.private_bytes(
        serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8,
        serialization.NoEncryption()))
    (root / "public.pem").write_bytes(cert.public_bytes(serialization.Encoding.PEM))
    print(fingerprint(root / "public.pem"))


class Ledger:
    def __init__(self, root):
        self.root = root
        self.db = sqlite3.connect(root/"state.sqlite",timeout=2)
        self.db.executescript("""
        CREATE TABLE IF NOT EXISTS binding(peer TEXT PRIMARY KEY);
        PRAGMA synchronous=FULL;
        CREATE TABLE IF NOT EXISTS items(
          side TEXT, id TEXT, raw TEXT NOT NULL, data BLOB, status TEXT NOT NULL,
          PRIMARY KEY(side,id));
        CREATE TABLE IF NOT EXISTS allowed(id TEXT PRIMARY KEY, raw TEXT NOT NULL);
        CREATE TABLE IF NOT EXISTS log(at_time TEXT DEFAULT CURRENT_TIMESTAMP, id TEXT, event TEXT);
        """)

        try:
            with self.db:
                self.db.execute("BEGIN IMMEDIATE")
                pin=fingerprint(root/"peer.pem")
                prev=self.db.execute("SELECT peer FROM binding").fetchone()
                if prev is None:
                    self.db.execute("INSERT INTO binding VALUES(?)",(pin,))
                else:
                    require(prev[0]==pin,"peer binding changed; stop")
        except BaseException:
            self.db.close()   # Windows: a leaked handle blocks cleanup of the state dir
            raise

    def log(self, key, event):
        self.db.execute("INSERT INTO log(id,event) VALUES(?,?)",(key,event))

    def one(self, side, key):
        return self.db.execute("SELECT raw,data,status FROM items WHERE side=? AND id=?",
                               (side,uid(key))).fetchone()

    def stage(self, m, data=None):
        raw = encode(m)
        control(raw)
        with self.db:
            self.db.execute("INSERT INTO items VALUES('out',?,?,?,'ready')",(m["id"],raw,data))
        return raw

    def state(self, key, value):
        with self.db:
            cur = self.db.execute("UPDATE items SET status=? WHERE side='out' AND id=?",
                                  (value,key))
            require(cur.rowcount == 1)
            self.log(key,value)

    def allowed(self, raw):
        return self.db.execute("SELECT 1 FROM allowed WHERE raw=?",(raw,)).fetchone()

    def permit(self, raw):
        m = control(raw)
        require(m["type"] == "offer")
        with self.db:
            self.db.execute("INSERT OR REPLACE INTO allowed VALUES(?,?)",(m["id"],raw))

    def revoke(self, key):
        with self.db:
            self.db.execute("DELETE FROM allowed WHERE id=?",(uid(key),))

    def receive(self, raw, data=None):
        m = control(raw)
        key = m["id"]
        with self.db:
            self.db.execute("BEGIN IMMEDIATE")
            old = self.one("in",key)
            if old:
                event = "repeat" if old[0] == raw else "conflict"
            elif m["type"]=="offer" and not self.allowed(raw):
                event = "denied"
            elif m["type"]=="offer" and data is None:
                event = "accept"
            else:
                if m["type"]=="offer":
                    require(len(data)==m["size"] and digest(data)==m["sha256"],"object mismatch")
                else:
                    require(m["type"]=="message" and data is None)
                self.db.execute("INSERT INTO items VALUES('in',?,?,?,'stored')",(key,raw,data))
                self.db.execute("DELETE FROM allowed WHERE id=?",(key,))
                event = "stored"
            self.log(key,event)
        return event

    def show(self):
        rows = self.db.execute("SELECT side,raw,status FROM items ORDER BY rowid")
        return [{"side":s,"status":v,**control(raw)} for s,raw,v in rows]


async def exchange(ws, db, key, hook=None):
    tls = ws.transport.get_extra_info("ssl_object")
    require(tls and ws.subprotocol==PROTO and
            digest(tls.getpeercert(True))==fingerprint(db.root/"peer.pem"),"peer mismatch")
    # Each direction may start one item. Neither direction waits to begin reading.
    incoming = None
    phase = "idle"
    peer_done = local_done = seen = False
    count = 0

    async def reply(kind, ref=None):
        packet = {"type":kind,"id":fresh()}
        if ref:
            packet["reply_to"]=ref
        if kind=="receipt":
            packet["stage"]="stored"
        await ws.send(encode(packet))

    if key:
        raw, data, state = db.one("out",key)
        require(state in ("ready","unknown"),"closed item")
        phase = "offered" if control(raw)["type"]=="offer" else "sent"
        db.state(key,"unknown")
        await ws.send(raw)
    else:
        await reply("end")
        local_done = True

    while not (local_done and peer_done):
        raw_in = await ws.recv()
        count += 1
        require(count <= 8,"too many frames")
        if isinstance(raw_in, bytes):
            require(incoming is not None and not peer_done,"unsolicited data")
            ref = control(incoming)["id"]
            event = db.receive(incoming,raw_in)
            incoming = None
        else:
            m = control(raw_in)
            kind, ref = m["type"],m["id"]
            if kind=="end":
                require(not peer_done and incoming is None)
                peer_done = True
                continue
            if kind in ("accept","receipt","decline"):
                require(not local_done and m["reply_to"]==key and ref!=key)
                if kind=="accept":
                    require(phase=="offered")
                    require(db.one("out",key)[2]=="unknown","withdrawn")
                    phase = "sent"
                    with db.db:
                        db.log(key,"attempt-body")
                    await ws.send(data)
                    continue
                require(phase in ("sent","offered"))
                db.state(key,"peer-stored" if kind=="receipt" else "declined")
                local_done = True
                await reply("end")
                continue
            require(not peer_done and not seen,"unexpected item")
            seen = True
            event = db.receive(raw_in)
            if event=="accept":
                incoming = raw_in
        if hook:
            hook(event,ref)
        if event in ("stored","repeat"):
            await reply("receipt",ref)
        elif event=="accept":
            await reply("accept",ref)
        else:
            await reply("decline",ref)


async def run(db, host, port, listen, key=None, hook=None):
    addr=ipaddress.IPv4Address(host)
    allowed=["10.0.0.0/8","172.16.0.0/12","192.168.0.0/16","127.0.0.0/8"]
    require(any(addr in ipaddress.ip_network(x) for x in allowed),"lab allows loopback or private IPv4")
    ctx=ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER if listen else ssl.PROTOCOL_TLS_CLIENT)
    ctx.minimum_version=ssl.TLSVersion.TLSv1_3
    ctx.verify_mode=ssl.CERT_REQUIRED
    ctx.verify_flags |= ssl.VERIFY_X509_PARTIAL_CHAIN
    ctx.load_cert_chain(db.root/"public.pem",db.root/"key.pem")
    ctx.load_verify_locations(db.root/"peer.pem")
    opts=dict(ssl=ctx,subprotocols=[PROTO],compression=None,max_size=MAX,max_queue=4,
              open_timeout=5,close_timeout=2)
    async with asyncio.timeout(25):
        if not listen:
            async with connect(f"wss://{host}:{port}",server_hostname="inbox.invalid",
                               proxy=None,**opts) as ws:
                await exchange(ws,db,key,hook)
            return
        ctx.num_tickets=0
        busy=False
        done=asyncio.get_running_loop().create_future()
        async def handler(ws):
            nonlocal busy
            if busy:
                await ws.close(1013)
                return
            busy=True
            try:
                await exchange(ws,db,key,hook)
                if not done.done():
                    done.set_result(None)
            except Exception as e:
                if not done.done():
                    done.set_exception(e)
        async with serve(handler,host,port,origins=[None],**opts) as server:
            print(server.sockets[0].getsockname()[1], flush=True)
            await done


def cli():
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument("root",type=Path)
    cmds=parser.add_subparsers(dest="cmd",required=True)
    cmds.add_parser("init").add_argument("--days", type=int, default=7)
    pair=cmds.add_parser("pair")
    pair.add_argument("public",type=Path)
    pair.add_argument("fingerprint")
    for name in ("show","log"):
        cmds.add_parser(name)
    for name in ("text","file"):
        p=cmds.add_parser(name)
        p.add_argument("value")
        p.add_argument("--reply-to",type=uid)
        if name=="file":
            p.add_argument("--rev",default="r1")
    out=cmds.add_parser("export")
    out.add_argument("id", type=uid)
    out.add_argument("dest", type=Path)
    cmds.add_parser("allow").add_argument("offer", type=Path)
    cmds.add_parser("revoke").add_argument("id",type=uid)
    for name in ("listen","connect"):
        p=cmds.add_parser(name)
        p.add_argument("host")
        p.add_argument("port",type=int)
        p.add_argument("--send",type=uid)
    a=parser.parse_args()
    root=a.root
    if a.cmd=="init":
        init(root, a.days)
        return
    require((root/"public.pem").is_file())
    if a.cmd=="pair":
        require(not (root/"state.sqlite").exists(),"use a new directory for a new peer")
        cert=a.public.read_text(encoding="utf-8")
        der=ssl.PEM_cert_to_DER_cert(cert)
        require(digest(der)==a.fingerprint and digest(der)!=fingerprint(root/"public.pem"))
        with (root/"peer.pem").open("x") as f:
            f.write(ssl.DER_cert_to_PEM_cert(der))
        return
    require((root/"peer.pem").is_file(),"pair first")
    db=Ledger(root)
    try:
        if a.cmd=="show":
            print(json.dumps(db.show(),ensure_ascii=True,indent=2))
        elif a.cmd=="log":
            print(json.dumps(db.db.execute("SELECT * FROM log").fetchall(),indent=2))
        elif a.cmd in ("text","file"):
            m={"type":"message" if a.cmd=="text" else "offer","id":fresh()}
            data=None
            if a.reply_to:
                m["reply_to"]=a.reply_to
            if a.cmd=="text":
                m["text"]=a.value
            else:
                with open(a.value,"rb") as f:
                    data=f.read(MAX+1)
                m.update(size=len(data),rev=a.rev,sha256=digest(data))
            print(db.stage(m,data))
        elif a.cmd=="export":
            m, data, status=db.one("in",a.id)
            require(status=="stored" and data is not None and digest(data)==control(m)["sha256"])
            require(a.dest.suffix==".bin" and not a.dest.is_symlink(),"choose a new .bin path")
            with a.dest.open("xb") as f:
                f.write(data)
        elif a.cmd=="allow":
            require(a.offer.stat().st_size<=16386)
            db.permit(a.offer.read_text(encoding="utf-8").rstrip("\r\n"))
        elif a.cmd=="revoke":
            db.revoke(a.id)
        else:
            # One active transport per relationship directory on this host.
            with (root/"link.lock").open("a") as lock:
                lock_exclusive(lock)
                asyncio.run(run(db,a.host,a.port,a.cmd=="listen",a.send))
    finally:
        db.db.close()


if __name__=="__main__":
    os.umask(0o077)
    cli()
