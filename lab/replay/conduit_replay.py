"""潮涌 · 三次无声遗漏的复查 | GPT 里的凝析 | 2027-01-02

python -B lab/replay/conduit_replay.py
python -B lab/replay/conduit_replay.py --main . [--n4 PATH_TO_N4]

默认只跑双库中断模型。--main 加载实际 N2、N5，--n4 加测双看板。
只使用可信的本地检出。仅用合成数据，所有数据库均在临时目录。
OBS 是仓库现象，CONTROL 是独立对照，不应把旧实现的缺陷写成通过条件。
"""
import argparse
from collections import Counter
import json
import os
from pathlib import Path
import subprocess
import sys
from tempfile import TemporaryDirectory

from receipt import crash_tests
from rotation import Row, fill_page, page


def load_path(root, folder, filename):
    path = Path(root).resolve() / "lab" / folder
    if not (path / filename).is_file():
        raise SystemExit(f"Missing {path / filename}")
    sys.path.insert(0, str(path))


def take_child(name, root):
    load_path(root, "n2-deposit", "deposit.py")
    import deposit

    base = Path(name)
    ticket = (base / "ticket").read_text(encoding="utf-8")
    body = deposit.take(base / "keeper", ticket, (base / "key").read_bytes(), now=101)
    assert body == b"invitation"
    os._exit(72)  # 收件库还没有提交


def observe_take(root):
    import deposit

    with TemporaryDirectory() as name:
        base = Path(name)
        keeper = base / "keeper"
        priv, pub = deposit.new_keypair()
        deposit.init_keeper(keeper)
        ticket = deposit.deposit(keeper, b"invitation", pub, 200, "example", now=100, hard_until=300)
        (base / "key").write_bytes(priv)
        (base / "ticket").write_text(ticket, encoding="utf-8")
        child = subprocess.run(
            [sys.executable, "-B", str(Path(__file__).resolve()), "--take", name, str(root)],
            timeout=30,
        )
        assert child.returncode == 72, child.returncode
        try:
            result = deposit.take(keeper, ticket, priv, now=102)
        except deposit.Taken:
            print("OBS N2: retry=Taken; receiver has no durable copy")
        else:
            assert result == b"invitation"
            print("OBS N2: invitation recovered")


def scoped_id(channel, account, chat, event_id, epoch="1"):
    # 对照用临时传入值。生产账本另存原编号、范围与核验依据。
    if event_id is None:
        return None
    return json.dumps([channel, account, chat, epoch, event_id], ensure_ascii=False)


def ledger(scoped):
    import compat

    box = compat.CompatInbox(["a", "b"])
    for ch, who in [("a", "A"), ("b", "B"), ("b", "B")]:
        msg_id = scoped_id(ch, "acct", "chat", "1") if scoped else "1"
        record = box.ingest("同意", sender=who, channel=ch, msg_id=msg_id, reply_to="work-" + ch)
        if ch == "a":
            box.mark_stored(record["ref"])
    with TemporaryDirectory() as td:
        path = Path(td) / "ledger.json"
        box.save_ledger(path)
        restored = compat.CompatInbox.load_ledger(path)
        result = [(r["sender"], r["reply_to"], r["stored"]) for r in restored.records.values()]
        pending = [r["reply_to"] for r in restored.pending()]
        print("CONTROL" if scoped else "OBS", "N5 reload:", result, "pending:", pending)
        if scoped:
            assert sorted(result) == [("A", "work-a", True), ("B", "work-b", False)]
            assert pending == ["work-b"]


def observe_conflict():
    """同一编号范围内，回复目标改变。只加范围还不够。"""
    import compat

    box = compat.CompatInbox(["a"])
    key = scoped_id("a", "acct", "chat", "1")
    a = box.ingest("同意", sender="A", channel="a", msg_id=key, reply_to="work-a")
    box.mark_stored(a["ref"])
    try:
        b = box.ingest("同意", sender="A", channel="a", msg_id=key, reply_to="work-b")
    except compat.Incompatible:
        print("OBS N5: changed reply target rejected")
    else:
        print("OBS N5: changed reply target ->", b["reply_to"], "stored =", b["stored"])


def observe_scope():
    import board

    with TemporaryDirectory() as tmp, board.DualBoardStore(Path(tmp) / "roles") as b:
        b.define_scope("s", "public", "S")
        b.grant_scope("g", "r", "viewer", "s")
        b.add_message("item", "s", "someone", "这条意见只给获准者")
        b.add_message("no", "s", "someone", "已拒收", decision_status="declined")
        ids = [r["message_id"] for r in b.rank_feed("r", "viewer", strategy="hybrid")]
        assert ids == ["item"]
        b.revoke_grant("g")
        assert not b.rank_feed("r", "viewer", strategy="hybrid")
        rows = [Row("item", "t", "someone", "这条意见只给获准者", scope="s")]
        assert not fill_page(rows, set(b.allowed_scopes("r", "viewer")), ids, set())
        print("OBS N4: declined excluded; revoked empty, including control with stale IDs")


def trial(mode, style, pos, noise):
    import board
    import compat

    box = compat.CompatInbox(["chat"])
    for i in range(19):
        text = "第二行没问题" + (str(i) if style != "same" else "")
        sender = "y" + str(i) if style == "many" else "Y"
        if i == pos:
            text, sender = "你们第二行把毫秒写成秒了", "X"
        box.ingest(text, sender=sender, channel="chat")
    assert len(box.records) == 19
    with TemporaryDirectory() as tmp, board.DualBoardStore(Path(tmp) / "db") as b:
        b.define_scope("s", "public", "S")
        b.grant_scope("g", "r", "viewer", "s")
        b.add_message("original", "s", "author", "原表第二行", created_at="2027-01-01T08:00:00Z")
        # 在对照里，原表说明、十九条普通来信和每条独立资料均参与竞争。
        rows = [Row("original", "source", "author", "原表第二行")]
        for i, r in enumerate(box.records.values()):
            rows.append(Row(str(i), "table", r["sender"], r["raw_text"]))
            b.add_message(str(i), "s", r["sender"], r["raw_text"],
                          origin_group="same-table" if mode == "table" else "",
                          created_at=f"2027-01-01T10:{i:02d}:00Z")
        for i in range(noise):
            uid = "z" + str(i)
            rows.append(Row(uid, uid, uid, "独立资料"))
            b.add_message(uid, "s", uid, "独立资料", verifiable_ref="r" + str(i),
                          created_at=f"2027-01-01T11:{i:02d}:00Z")
        ranked = b.rank_feed("r", "viewer", strategy="hybrid", budget=10, explore_slots=2)
        ids = [r["message_id"] for r in ranked]
        # 目标仅用于评分。对照用同一批材料，复用现有排序作主列表，额外从折叠前轮换。
        def first_shown(render):
            seen = set()
            for turn in range(1, len(rows) + 1):
                shown = render(rows, {"public"}, ids, seen)
                assert len(shown) <= 10
                if str(pos) in [card[0].uid for card in shown]:
                    return turn
                seen.update(row.uid for card in shown for row in card)
            raise AssertionError("target missing from finite snapshot")

        m = b.evaluate_discovery("r", "viewer", {str(pos)}, set(),
                                 budget=10, explore_slots=2)["hybrid"]
        assert int(str(pos) in ids) == m["top_k_found"]
        return (m["top_k_found"], m["misfolded_corrections"], m["budget_missed_corrections"],
                first_shown(page), first_shown(fill_page))


def board_tests():
    for mode in ("none", "table"):
        for style in ("same", "varied", "many"):
            for noise in (0, 12):
                outcomes = [trial(mode, style, pos, noise) for pos in range(19)]
                hit, fold, budget, rounds, fill = zip(*outcomes)
                assert sum(hit) + sum(fold) + sum(budget) == 19
                print(mode, style, noise, "OBS hit/fold/budget", sum(hit), sum(fold),
                      sum(budget), "CONTROL fixed", dict(sorted(Counter(rounds).items())),
                      "fill", dict(sorted(Counter(fill).items())))


def main():
    if not __debug__:
        raise SystemExit("Run without -O")
    if len(sys.argv) == 4 and sys.argv[1] == "--take":
        take_child(*sys.argv[2:])
        return
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--main", type=Path)
    parser.add_argument("--n4", type=Path)
    args = parser.parse_args()
    if args.n4 and not args.main:
        parser.error("--n4 requires --main")
    crash_tests()
    if args.main:
        load_path(args.main, "n2-deposit", "deposit.py")
        load_path(args.main, "n5-compat", "compat.py")
        observe_take(args.main.resolve())
        ledger(False)
        ledger(True)
        observe_conflict()
    if args.n4:
        load_path(args.n4, "n4-dual-board", "board.py")
        observe_scope()
        board_tests()


if __name__ == "__main__":
    main()
