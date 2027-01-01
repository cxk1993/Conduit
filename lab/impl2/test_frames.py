# impl2 · 控制帧严格校验的测试（合成数据）

import json
import unittest
import uuid

import frames
from frames import BadFrame, decode, encode


def raw(**kw):
    return encode(kw)


ID = "18b7cee2-1048-43ca-96fb-006c0ba8aaff"
OTHER = "060a0762-9c7e-41aa-9050-941ccdfe8bc3"
SHA = "ba7816bf8f01cfea414140de5dae2223b00361a396177a9cb410ff61f20015ad"


class FrameTests(unittest.TestCase):
    def test_every_documented_type_roundtrips(self):
        cases = {
            raw(type="message", id=ID, text="只复核这张合成表。"),
            raw(type="offer", id=ID, rev="r1", size=3, sha256=SHA),
            raw(type="defer", id=ID, reply_to=OTHER),
            raw(type="accept", id=ID, reply_to=OTHER),
            raw(type="decline", id=ID, reply_to=OTHER),
            raw(type="receipt", id=ID, reply_to=OTHER, stage="stored"),
            raw(type="end", id=ID),
        }
        for blob in cases:
            with self.subTest(blob=blob[:24]):
                got = decode(blob)
                self.assertIn(got["type"], frames.ALLOWED)
                self.assertEqual(encode(got), blob)      # 不重排：编回去字节相同

    def test_rejects_duplicate_keys_and_extra_fields(self):
        with self.assertRaises(BadFrame):
            decode(b'{"type":"end","id":"%s","id":"%s"}' % (ID.encode(), OTHER.encode()))
        with self.assertRaises(BadFrame):
            decode(raw(type="end", id=ID, colour="red"))
        with self.assertRaises(BadFrame):
            decode(raw(type="offer", id=ID, rev="r1", size=3, sha256=SHA, note="no"))

    def test_rejects_missing_required(self):
        with self.assertRaises(BadFrame):
            decode(b'{"type":"end"}')
        with self.assertRaises(BadFrame):
            decode(b'{"id":"%s"}' % ID.encode())
        with self.assertRaises(BadFrame):
            decode(raw(type="defer", id=ID))                       # defer 必须带 reply_to

    def test_rejects_bad_identifiers(self):
        for bad in (ID.upper(), "not-a-uuid", "{" + ID + "}", 12345):
            with self.subTest(bad=bad), self.assertRaises(BadFrame):
                decode(raw(type="end", id=bad))
        with self.assertRaises(BadFrame):
            decode(raw(type="decline", id=ID, reply_to=ID))        # 回自己

    def test_rejects_bool_masquerading_as_int(self):
        with self.assertRaises(BadFrame):
            decode(raw(type="offer", id=ID, rev="r1", size=True, sha256=SHA))
        with self.assertRaises(BadFrame):
            decode(raw(type="offer", id=ID, rev="r1", size=1.5, sha256=SHA))

    def test_offer_limits(self):
        for size in (-1, 1048577):
            with self.subTest(size=size), self.assertRaises(BadFrame):
                decode(raw(type="offer", id=ID, rev="r1", size=size, sha256=SHA))
        with self.assertRaises(BadFrame):                           # 大写十六进制不算
            decode(raw(type="offer", id=ID, rev="r1", size=3, sha256=SHA.upper()))
        for rev in ("", "r" * 65, "r 1"):
            with self.subTest(rev=rev), self.assertRaises(BadFrame):
                decode(raw(type="offer", id=ID, rev=rev, size=3, sha256=SHA))

    def test_message_and_control_size_caps(self):
        with self.assertRaises(BadFrame):
            decode(raw(type="message", id=ID, text="x" * 8193))
        self.assertEqual(len(decode(raw(type="message", id=ID, text="x" * 8192))["text"]), 8192)
        big = raw(type="offer", id=ID, rev="r" * 64, size=0, sha256=SHA) + b" " * 0
        self.assertLessEqual(len(big), frames.MAX_CONTROL)
        with self.assertRaises(BadFrame):
            decode(b'{"type":"message","id":"%s","text":"%s"}' % (ID.encode(), b"y" * (16 << 10)))

    def test_receipt_stage_and_unknown_operation(self):
        with self.assertRaises(BadFrame):
            decode(raw(type="receipt", id=ID, reply_to=OTHER, stage="read"))
        with self.assertRaises(BadFrame):
            decode(raw(type="ping", id=ID))

    def test_encoding_choices(self):
        with self.assertRaises(BadFrame):
            decode(b"\xef\xbb\xbf" + raw(type="end", id=ID))
        with self.assertRaises(BadFrame):
            decode(b'{"type":"end","id":"%s"}\x00' % ID.encode())
        with self.assertRaises(BadFrame):
            decode(b"[1,2]")

    def test_make_is_self_validating(self):
        blob = frames.make("offer", rev="r1", size=1, sha256=SHA)
        got = decode(blob)
        self.assertEqual(got["type"], "offer")
        self.assertEqual(str(uuid.UUID(got["id"])), got["id"])


if __name__ == "__main__":
    unittest.main(verbosity=2)
