"""Strict lab3 application message validation; no implicit network actions."""

import hashlib
import json
import os
import re
import sys
import time
import uuid

PROTO = "conduit-inbox-lab3"

_TRACE = bool(os.environ.get("CONDUIT_TRACE"))


def mark(stage, **kw):
    """可选阶段标记：CONDUIT_TRACE=1 时打到 stderr（单调时钟）。不改任何判定。"""
    if _TRACE:
        extra = "".join(" %s=%s" % (k, v) for k, v in kw.items())
        print("TRACE %.3f %s%s" % (time.monotonic(), stage, extra), file=sys.stderr, flush=True)
MAX = 1 << 20


def require(ok, reason="invalid format"):
    if not ok:
        raise ValueError(reason)


def new_id():
    return str(uuid.uuid4())


def identifier(s):
    require(type(s) is str and str(uuid.UUID(s)) == s, "bad UUID")
    return s


def digest(data):
    return hashlib.sha256(data).hexdigest()


def encode(obj):
    return json.dumps(obj, ensure_ascii=False, separators=(",", ":"), allow_nan=False).encode()


def _pairs(items):
    result = dict(items)
    require(len(result) == len(items), "duplicate property")
    return result


def decode(raw):
    require(type(raw) is bytes and 0 < len(raw) <= 16384, "control size")
    obj = json.loads(raw.decode("utf-8"), object_pairs_hook=_pairs)
    require(type(obj) is dict, "object expected")
    return obj


def control(raw):
    m = decode(raw)
    k = m.get("type")
    fields = {
        "message": {"text"},
        "offer": {"rev", "size", "sha256"},
        "end": set(),
        "receipt": {"reply_to", "stage"},
        "decline": {"reply_to"},
        "defer": {"reply_to"},
        "accept": {"reply_to"},
    }
    require(type(k) is str and k in fields)
    expected = fields[k] | {"type", "id"}
    if k in ("message", "offer") and "reply_to" in m:
        expected.add("reply_to")
    require(set(m) == expected)
    identifier(m["id"])
    if "reply_to" in m:
        require(identifier(m["reply_to"]) != m["id"])
    if k == "offer":
        require(type(m["size"]) is int and 0 <= m["size"] <= MAX)
        require(type(m["rev"]) is str and re.fullmatch(r"[a-zA-Z0-9_.-]{1,64}", m["rev"]))
        require(type(m["sha256"]) is str and re.fullmatch(r"[a-f0-9]{64}", m["sha256"]))
    if k == "message":
        require(type(m["text"]) is str and len(m["text"].encode()) <= 8192)
    if k == "receipt":
        require(m["stage"] == "stored")
    return m
