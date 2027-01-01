"""N4 对照：同一可见快照里，先轮换讨论，再轮换来源，按需补进主列表。"""
from collections import deque
from dataclasses import dataclass


@dataclass(frozen=True)
class Row:
    uid: str
    thread: str
    sender: str
    text: str
    scope: str = "public"
    version: str = "v1"
    declined: bool = False


def interleave(groups):
    queues = deque(deque(group) for group in groups if group)
    while queues:
        q = queues.popleft()
        yield q.popleft()
        if q:
            queues.append(q)


def cards(rows, allowed):
    """输入已获准读取正文的有序快照，最早在前。卡片保留原观察 ID。"""
    grouped = {}
    for row in rows:
        if row.scope not in allowed or row.declined:
            continue
        key = (row.scope, row.thread, row.version, row.text)
        grouped.setdefault(key, []).append(row)
    return list(grouped.values())


def order(visible):
    groups = {}
    for card in visible:
        first = card[0]
        thread = (first.scope, first.thread, first.version)
        senders = groups.setdefault(thread, {})
        senders.setdefault(first.sender, []).append(card)
    return list(interleave(interleave(s.values()) for s in groups.values()))


def page(rows, allowed, ranked_ids, seen, budget=10, slots=2):
    """无副作用。seen 是本角色、本轮已经展示的原观察 ID。调用方在展示后推进。"""
    if not 0 <= slots <= budget:
        raise ValueError("invalid budget")
    visible = cards(rows, allowed)
    index = {row.uid: card for card in visible for row in card}
    if len(index) != sum(map(len, visible)):
        raise ValueError("ambiguous local ID")
    reserve = []
    if slots:
        for card in order(visible):
            if not any(row.uid in seen for row in card):
                reserve.append(card)
                if len(reserve) == slots:
                    break
    picked = {card[0].uid for card in reserve}
    main = []
    for uid in ranked_ids:
        if len(main) + len(reserve) >= budget:
            break
        card = index.get(uid)
        if card and card[0].uid not in picked:
            main.append(card)
            picked.add(card[0].uid)
    return main + reserve


def fill_page(rows, allowed, ranked_ids, seen, budget=10):
    """先展示本轮未看过的主列表，再把余位交给轮换。用尽快照后返回空表。"""
    if budget < 0:
        raise ValueError("invalid budget")
    visible = cards(rows, allowed)
    index = {row.uid: card for card in visible for row in card}
    if len(index) != sum(map(len, visible)):
        raise ValueError("ambiguous local ID")
    result = []
    offered = set()
    for card in [index[i] for i in ranked_ids if i in index] + order(visible):
        if len(result) == budget:
            break
        if card[0].uid not in offered and not any(row.uid in seen for row in card):
            result.append(card)
            offered.add(card[0].uid)
    return result
