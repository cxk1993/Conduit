# A2 · 交错场景的状态摘要（回应 Dot 04:29 复核「请作者留一份业务状态快照」）
# 跑法： python -B -X utf8 lab/impl2/evidence_interleave.py
import json, asyncio, socket, tempfile, sys
from pathlib import Path
sys.path.insert(0, str(Path(__file__).resolve().parent))
import cards, session
from node import Node


def free_port():
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


def pair(root, ports, purpose):
    a = Node(root / "A" / "state.sqlite", create=True)
    b = Node(root / "B" / "state.sqlite", create=True)
    ent = [("127.0.0.1", p) for p in ports]
    ca = cards.issue(a, "甲", purpose, ent)
    cb = cards.issue(b, "乙", purpose, ent)
    rel_a = cards.bind(a, ca["own"], Path(cb["path"]), Path(cb["public"]), cb["card_hash"], cb["fingerprint"])
    rel_b = cards.bind(b, cb["own"], Path(ca["path"]), Path(ca["public"]), ca["card_hash"], ca["fingerprint"])
    return a, b, ca, cb, rel_a, rel_b


def dump(node, rel, tag):
    rows = node.db.execute(
        "SELECT side,id,kind,state,length(bytes) AS nbytes,substr(raw,1,0) FROM item WHERE rel=? ORDER BY side,id",
        (rel,)).fetchall()
    return {tag: [{"side": r["side"], "id": r["id"][:8], "kind": r["kind"], "state": r["state"],
                   "bytes": r["nbytes"]} for r in rows]}


def scenario_two_connections():
    with tempfile.TemporaryDirectory() as td:
        root = Path(td)
        p1, p2 = free_port(), free_port()
        a, b, ca, cb, rel_a, rel_b = pair(root, [p1, p2], "两项并行")
        DA, DB = b"a-side file, work-a\n", b"b-side file, work-b\n"
        out = {}

        async def r1():
            ready = asyncio.Event()
            srv = asyncio.create_task(session.receive_offer_once(b, cb["own"], rel_b, "127.0.0.1", p1, ready=ready.set))
            await asyncio.wait_for(ready.wait(), 5)
            o = await session.send_offer(a, ca["own"], rel_a, "127.0.0.1", p1, DA)
            return o, await asyncio.wait_for(srv, 5)

        async def r2():
            ready = asyncio.Event()
            srv = asyncio.create_task(session.receive_offer_once(a, ca["own"], rel_a, "127.0.0.1", p2, ready=ready.set))
            await asyncio.wait_for(ready.wait(), 5)
            o = await session.send_offer(b, cb["own"], rel_b, "127.0.0.1", p2, DB)
            return o, await asyncio.wait_for(srv, 5)

        oa, ida = asyncio.run(r1())
        ob, idb = asyncio.run(r2())
        out["round1_states"] = {"甲→乙": oa["state"], "乙→甲": ob["state"], "ids_differ": ida != idb}
        session.approve_offer(b, rel_b, ida)
        session.approve_offer(a, rel_a, idb)

        async def r3(mid):
            ready = asyncio.Event()
            srv = asyncio.create_task(session.receive_offer_once(b, cb["own"], rel_b, "127.0.0.1", p1, ready=ready.set))
            await asyncio.wait_for(ready.wait(), 5)
            o = await session.send_offer(a, ca["own"], rel_a, "127.0.0.1", p1, mid=mid)
            await asyncio.wait_for(srv, 5)
            return o["state"]

        async def r4(mid):
            ready = asyncio.Event()
            srv = asyncio.create_task(session.receive_offer_once(a, ca["own"], rel_a, "127.0.0.1", p2, ready=ready.set))
            await asyncio.wait_for(ready.wait(), 5)
            o = await session.send_offer(b, cb["own"], rel_b, "127.0.0.1", p2, mid=mid)
            await asyncio.wait_for(srv, 5)
            return o["state"]

        out["after_both_approved"] = {"甲→乙": asyncio.run(r3(ida)), "乙→甲": asyncio.run(r4(idb))}
        out["甲的账本"] = dump(a, rel_a, "A")["A"]
        out["乙的账本"] = dump(b, rel_b, "B")["B"]
        a.close(); b.close()
        return out


def scenario_one_connection():
    with tempfile.TemporaryDirectory() as td:
        root = Path(td)
        p = free_port()
        a, b, ca, cb, rel_a, rel_b = pair(root, [p], "同连接交错")

        async def main():
            srv = asyncio.create_task(session.offer_interleave(b, cb["own"], rel_b, "127.0.0.1", p,
                                                               listen=True, data=b"b-side\n"))
            await asyncio.sleep(0.3)
            got_a = await session.offer_interleave(a, ca["own"], rel_a, "127.0.0.1", p, data=b"a-side\n")
            return got_a, await asyncio.wait_for(srv, 5)

        ga, gb = asyncio.run(main())
        out = {"甲": ga, "乙": gb, "甲的账本": dump(a, rel_a, "A")["A"], "乙的账本": dump(b, rel_b, "B")["B"],
               "说明": "本端发过 end 之后，对方那件在我库里仍是 pending —— end 只结清本方向的新发起"}
        a.close(); b.close()
        return out


if __name__ == "__main__":
    print(json.dumps({"两条连接_两轮各一件": scenario_two_connections(),
                      "同一条连接_双向同时发起": scenario_one_connection()},
                     ensure_ascii=False, indent=1))
