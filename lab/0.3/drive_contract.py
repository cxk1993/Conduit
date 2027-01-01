"""把 H1 的 18 个场景用 lab/0.3 的实际实现驱动一遍，写出 answers.json。

用法：
    python drive_contract.py answers.json
    python ../../handoff/H1/contract.py answers.json
每案一个新库，全部是合成数据。
"""
from __future__ import annotations

import json
import sys
import tempfile
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))

from policy import Receiver, utc_plus  # noqa: E402
from store import Store  # noqa: E402

CASES = HERE.parent.parent / "handoff" / "H1" / "cases.json"
OFFER_ID = "18b7cee2-1048-43ca-96fb-006c0ba8aaff"
BODY = b"abc"
PIN = "a" * 64


def offer_raw(rev="r1"):
    import hashlib
    return (json.dumps({"type": "offer", "id": OFFER_ID, "rev": rev, "size": len(BODY),
                        "sha256": hashlib.sha256(BODY).hexdigest()},
                       separators=(",", ":"), ensure_ascii=False)).encode("utf-8")


def run_case(events: list[str]) -> dict:
    with tempfile.TemporaryDirectory() as d:
        store = Store(Path(d) / "state.sqlite", create=True)
        store.add_relationship("rel-1", PIN)
        recv = Receiver(store, "rel-1", OFFER_ID)
        trace = []
        for ev in events:
            if ev == "offer":
                trace.append(recv.on_offer(offer_raw("r1")))
            elif ev == "changed":
                trace.append(recv.on_offer(offer_raw("r2")))
            elif ev == "approve":
                trace.append(recv.approve("一次校样复核", utc_plus(24)))
            elif ev == "deny":
                trace.append(recv.deny())
            elif ev == "revoke":
                trace.append(recv.revoke())
            elif ev == "drop":
                trace.append(recv.drop())
            elif ev == "bytes":
                trace.append(recv.on_bytes(BODY))
            elif ev == "corrupt":
                trace.append(recv.on_bytes(b'bad'))
            elif ev == "ack":
                trace.append(recv.ack())
            elif ev == "hide":
                trace.append(recv.hide())
            elif ev == "pin-change":
                trace.append(recv.pin_changed())
            elif ev == "full":
                trace.append(recv.set_full())
            else:
                raise ValueError("unknown event: " + ev)
        snap = recv.snapshot()
        store.close()
    return {"trace": trace, "state": snap["state"], "commits": snap["commits"]}


def main():
    out = Path(sys.argv[1] if len(sys.argv) > 1 else "answers.json")
    cases = json.loads(CASES.read_text(encoding="utf-8"))
    answers = {c["id"]: run_case(c["events"]) for c in cases}
    out.write_text(json.dumps(answers, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    print(f"wrote {out} ({len(answers)} cases)")


if __name__ == "__main__":
    main()
