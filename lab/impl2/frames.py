# impl2 · 控制帧（照 SPEC §三「一次会话怎样完成」的措辞实现，不复用 lab/0.3 代码）
#
# 规则来源（逐条对得上文档）：
#   - 每条控制消息是一个 UTF-8 JSON 对象；type 与 id 必需；id 是小写带连字符的标准 UUID，发送端新建 UUIDv4
#   - 拒绝重复键、额外字段、无效 Unicode、布尔冒充整数和未知操作
#   - 保留原始 UTF-8 字节，不重排字段；可选项缺省时直接省略
#   - message.text ≤ 8192 字节；offer.rev 匹配 [a-zA-Z0-9_.-]{1,64}，size 为 0–1048576 整数，
#     sha256 为 64 个小写十六进制；receipt 的唯一 stage 是 stored；end 每方向恰好一次
#   - 控制 JSON ≤ 16 KiB

from __future__ import annotations

import json
import re
import uuid

MAX_CONTROL = 16 << 10
MAX_TEXT = 8192
MAX_BODY = 1048576
SHA = re.compile(r"[0-9a-f]{64}")
REV = re.compile(r"[a-zA-Z0-9_.-]{1,64}")

# type -> 该类型允许的「其他字段」
ALLOWED = {
    "message": {"text"},
    "offer": {"rev", "size", "sha256"},
    "defer": {"reply_to"},
    "accept": {"reply_to"},
    "decline": {"reply_to"},
    "receipt": {"reply_to", "stage"},
    "end": set(),
}


class BadFrame(ValueError):
    """不合规格的帧 —— 一律拒绝，不猜。"""


def new_id() -> str:
    return str(uuid.uuid4())


def identifier(value) -> str:
    if type(value) is not str or value != value.lower():
        raise BadFrame("bad id")
    try:
        parsed = uuid.UUID(value)
    except (ValueError, AttributeError, TypeError):
        raise BadFrame("bad id") from None
    if str(parsed) != value:
        raise BadFrame("bad id")          # 例如带花括号或 0x 前缀的写法
    return value


def _pairs(items):
    obj = dict(items)
    if len(obj) != len(items):
        raise BadFrame("duplicate key")
    return obj


def decode(raw: bytes) -> dict:
    if not isinstance(raw, bytes) or not (0 < len(raw) <= MAX_CONTROL):
        raise BadFrame("control size")
    if raw.startswith(b"\xef\xbb\xbf"):
        raise BadFrame("BOM not allowed")
    try:
        text = raw.decode("utf-8")
    except UnicodeDecodeError:
        raise BadFrame("not utf-8") from None
    try:
        obj = json.loads(text, object_pairs_hook=_pairs)
    except json.JSONDecodeError:
        raise BadFrame("not json") from None
    if type(obj) is not dict:
        raise BadFrame("object expected")

    kind = obj.get("type")
    if type(kind) is not str or kind not in ALLOWED:
        raise BadFrame("unknown operation")
    want = ALLOWED[kind] | {"type", "id"}
    if "reply_to" in ALLOWED[kind] or kind in ("message", "offer"):
        want |= {"reply_to"}
    got = set(obj)
    if not got <= want:
        raise BadFrame("extra field")
    if not {"type", "id"} <= got:
        raise BadFrame("missing required field")

    identifier(obj["id"])

    if kind == "message":
        body = obj.get("text")
        if type(body) is not str or len(body.encode("utf-8")) > MAX_TEXT:
            raise BadFrame("bad text")
    if kind == "offer":
        size = obj.get("size")
        if type(size) is not int:               # 布尔冒充整数 → type() 严格判
            raise BadFrame("bad size")
        if not 0 <= size <= MAX_BODY:
            raise BadFrame("bad size")
        if type(obj.get("rev")) is not str or REV.fullmatch(obj["rev"]) is None:
            raise BadFrame("bad rev")
        if type(obj.get("sha256")) is not str or SHA.fullmatch(obj["sha256"]) is None:
            raise BadFrame("bad sha256")
    if kind == "receipt" and obj.get("stage") != "stored":
        raise BadFrame("bad stage")
    if kind in ("defer", "accept", "decline", "receipt"):
        if "reply_to" not in got:
            raise BadFrame("missing reply_to")
    if "reply_to" in got:
        identifier(obj["reply_to"])
        if obj["reply_to"] == obj["id"]:
            raise BadFrame("reply_to equals own id")
    return obj


def encode(obj: dict) -> bytes:
    """发送时的字节 = 对方要核对的字节，所以不重排、缺省键直接省略。"""
    return json.dumps(obj, ensure_ascii=False, separators=(",", ":"), allow_nan=False).encode("utf-8")


def make(kind: str, *, reply_to: str | None = None, **fields) -> bytes:
    body = {"type": kind, "id": new_id()}
    body.update(fields)
    if reply_to is not None:
        body["reply_to"] = reply_to
    raw = encode(body)
    decode(raw)          # 自己写的帧先过自己一遍
    return raw
