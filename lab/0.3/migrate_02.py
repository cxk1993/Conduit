"""把 lab 0.2 的 state.sqlite 只读导入 lab 0.3 新库（H1 T1 迁移脚本）。

旧库只读打开，不修改。旧放行（allowed 表）不迁移：许可要重新确认。
凭据（key.pem / peer.pem）不进新库。

用法：
    python migrate_02.py OLD_STATE.sqlite NEW.sqlite
"""
from __future__ import annotations

import json
import sqlite3
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))

from store import Store  # noqa: E402

_OUT_STATES = {"ready", "unknown", "peer-stored", "declined"}
_IN_STATES = {"stored"}


def migrate(old_path: Path, new_path: Path) -> dict:
    old_path, new_path = Path(old_path), Path(new_path)
    if not old_path.exists():
        raise FileNotFoundError(old_path)
    if new_path.exists():
        raise FileExistsError(f"{new_path} 已存在；迁移只写新库")

    src = sqlite3.connect(old_path.resolve().as_uri() + "?mode=ro", uri=True)
    src.row_factory = sqlite3.Row

    pin = src.execute("SELECT peer FROM binding").fetchone()["peer"]
    rel = "mig-" + pin[:12]

    store = Store(new_path, create=True)
    store.add_relationship(rel, pin, phase="readonly", disclose_stored=0)

    stats = {"rel": rel, "items": 0, "skipped": 0, "evidence": 0, "allowed_dropped": 0}

    for row in src.execute("SELECT side, id, raw, data, status FROM items ORDER BY rowid"):
        side, item_id, raw, data, status = (row["side"], row["id"], row["raw"],
                                            row["data"], row["status"])
        try:
            kind = json.loads(raw)["type"]
        except Exception:
            stats["skipped"] += 1
            continue
        if kind not in ("message", "offer"):
            stats["skipped"] += 1
            continue
        state = status
        if side == "in" and status not in _IN_STATES:
            stats["skipped"] += 1
            continue
        if side == "out" and status not in _OUT_STATES:
            stats["skipped"] += 1
            continue
        # old 'in' message rows stored with data NULL; old out offer rows carry payload
        store.insert_item(rel, side, item_id, kind, raw.encode("utf-8"),
                          state=state, bytes_=data, stopped=1)
        stats["items"] += 1

    stats["allowed_dropped"] = src.execute("SELECT COUNT(*) FROM allowed").fetchone()[0]

    for row in src.execute("SELECT at_time, id, event FROM log ORDER BY rowid"):
        store.add_evidence(rel, "legacy-" + str(row["event"]),
                           item_id=row["id"], detail_digest=None)
        stats["evidence"] += 1

    src.close()
    store.close()

    # 时间戳不随旧库保留（at_utc 由新库写入时刻生成）；需要旧时间请直接查旧库。
    return stats


if __name__ == "__main__":
    if len(sys.argv) != 3:
        raise SystemExit("usage: python migrate_02.py OLD_STATE.sqlite NEW.sqlite")
    out = migrate(Path(sys.argv[1]), Path(sys.argv[2]))
    print(json.dumps(out, ensure_ascii=False))
