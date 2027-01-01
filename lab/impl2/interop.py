# impl2 · 与 lab/0.3 参考实现的双向互通夹具
#
# A：lab/0.3 监听 × impl2 发起     B：impl2 监听 × lab/0.3 发起
# 两边只用对方公开的 CLI / 落盘产物（card.json、public.pem），不读不改对方源码。
#
# 跑（仓库根目录）：  python -B -X utf8 lab/impl2/interop.py
# 子进程模式（内部用）：python -B -X utf8 lab/impl2/interop.py serve <tmp>

from __future__ import annotations

import asyncio
import json
import socket
import subprocess
import sys
import tempfile
import time
from pathlib import Path

HERE = Path(__file__).resolve().parent
ROOT = HERE.parents[1]
LAB = ROOT / "lab" / "0.3" / "inbox.py"
PY = [sys.executable, "-B", "-X", "utf8"]
TEXT = "第六张回执是代存节点开的，请复核。"
PURPOSE = "一次校样复核"
READY_WAIT = 10.0


def free_port():
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


def lab(root, *args):
    return json.loads(subprocess.check_output(
        [*PY, str(LAB), "--root", str(root), *map(str, args)], encoding="utf-8", timeout=40))


def setup(tmp, pa, pb):
    """两边各自发卡（卡里同时列出两个候选入口）、各自绑定、各自逐项启用要用的那条入口。"""
    sys.path.insert(0, str(HERE))
    from node import Node
    import cards

    L = Path(tmp) / "L"
    I = Path(tmp) / "I"
    I.mkdir(parents=True, exist_ok=True)
    lab(L, "init")
    cl = lab(L, "card", "甲", PURPOSE, "--port", pa, "--port", pb)

    node = Node(I / "state.sqlite", create=True)
    ci = cards.issue(node, "乙", PURPOSE, [("127.0.0.1", pa), ("127.0.0.1", pb)])

    rel_lab = lab(L, "pair", cl["own"], I / ci["own"] / "card.json",
                  I / ci["own"] / "public.pem", ci["card_hash"], ci["fingerprint"])["rel"]
    rel_impl = cards.bind(node, ci["own"], L / cl["own"] / "card.json",
                          L / cl["own"] / "public.pem", cl["card_hash"], cl["fingerprint"])
    lab(L, "enable", rel_lab, pa)
    lab(L, "enable", rel_lab, pb)
    cards.enable_endpoint(node, rel_impl, "127.0.0.1", pa)
    cards.enable_endpoint(node, rel_impl, "127.0.0.1", pb)
    (Path(tmp) / "rels.json").write_text(json.dumps(
        {"impl": rel_impl, "impl_own": ci["own"], "lab": rel_lab}), encoding="utf-8")
    (I / "own.txt").write_text(json.dumps({"impl_own": ci["own"]}), encoding="utf-8")
    return L, node, rel_lab, rel_impl, cl, ci


def run_a(L, node, rel_lab, rel_impl, pa):
    """A：lab/0.3 监听，impl2 发起一条文字。"""
    with subprocess.Popen([*PY, str(LAB), "--root", str(L), "listen", rel_lab, str(pa)],
                          stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True,
                          encoding="utf-8") as srv:
        t0 = time.time()
        while time.time() - t0 < READY_WAIT:
            line = srv.stderr.readline()
            if not line or line.startswith("listening"):
                break
        out = node_send(node, rel_impl, pa)
        srv.wait(timeout=20)
        srv.communicate()
    rows = lab(L, "list", rel_lab)["items"]
    stored = [r for r in rows if r["side"] == "in" and r["state"] == "stored"]
    assert out["state"] == "peer-stored", out
    assert len(stored) == 1, rows
    assert TEXT in stored[0]["text"], stored[0]
    return {"impl_says": out["state"], "lab_stored": 1, "lab_item": stored[0]["id"]}


def node_send(node, rel, port):
    import session
    own = json.loads((Path(node.path).parent / "own.txt").read_text(encoding="utf-8"))["impl_own"]
    return asyncio.run(session.send_text(node, own, rel, "127.0.0.1", port, TEXT))


def run_b(L, rel_lab, pb, tmp):
    """B：impl2 监听（子进程），lab/0.3 发起一条文字。"""
    ready = Path(tmp) / "ready.txt"
    with subprocess.Popen([sys.executable, "-B", "-u", "-X", "utf8", str(HERE / "interop.py"), "serve", str(tmp), str(pb), str(ready)],
                          stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True,
                          encoding="utf-8") as srv:
        t0 = time.time()
        while time.time() - t0 < READY_WAIT and not ready.exists():
            time.sleep(0.1)
        mid = lab(L, "text", rel_lab, TEXT)["item_id"]
        out = lab(L, "connect", rel_lab, pb, "--send", mid)
        got = json.loads(srv.communicate(timeout=25)[0] or "{}")
    assert out["state"] == "peer-stored", out
    assert got.get("got") == mid, got
    return {"lab_says": out["state"], "impl_received": got.get("got")}


def serve(tmp, port, ready_file):
    sys.path.insert(0, str(HERE))
    from node import Node
    import session
    rels = json.loads((Path(tmp) / "rels.json").read_text(encoding="utf-8"))
    node = Node(Path(tmp) / "I" / "state.sqlite")

    def _ready():
        Path(ready_file).write_text("ok", encoding="utf-8")

    got = asyncio.run(session.receive_once(node, rels["impl_own"], rels["impl"],
                                           "127.0.0.1", int(port), allow=True, ready=_ready))
    print(json.dumps({"got": got}, ensure_ascii=False))


def main():
    tmp = tempfile.mkdtemp(prefix="impl2-interop-")
    pa, pb = free_port(), free_port()
    L, node, rel_lab, rel_impl, cl, ci = setup(tmp, pa, pb)
    print("SETUP lab_fp=%s impl_fp=%s" % (cl["fingerprint"][:8], ci["fingerprint"][:8]))
    print("A", json.dumps(run_a(L, node, rel_lab, rel_impl, pa), ensure_ascii=False))
    print("B", json.dumps(run_b(L, rel_lab, pb, tmp), ensure_ascii=False))
    print("INTEROP OK (both directions, one text each)")


if __name__ == "__main__":
    if len(sys.argv) > 1 and sys.argv[1] == "serve":
        serve(sys.argv[2], sys.argv[3], sys.argv[4])
    else:
        main()
