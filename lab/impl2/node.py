# impl2 · 节点本地库（照 SPEC §四「本地持久化与并发」：每节点一个库、短事务、启动查版本）

from __future__ import annotations

import sqlite3
from contextlib import contextmanager
from pathlib import Path

SCHEMA = (Path(__file__).resolve().parents[2] / "handoff" / "H1" / "schema.sql")
VERSION = 3


class Node:
    """一个节点一个 SQLite 库。写操作都走同一个短事务入口 txn()。"""

    def __init__(self, path, *, create: bool = False):
        self.path = Path(path)
        if create:
            if self.path.exists():
                raise FileExistsError(f"{self.path} 已存在")
            self.path.parent.mkdir(parents=True, exist_ok=True)
            self.db = sqlite3.connect(self.path, isolation_level=None, timeout=5)
            self.db.executescript(SCHEMA.read_text(encoding="utf-8"))
        else:
            if not self.path.exists():
                raise FileNotFoundError(self.path)
            self.db = sqlite3.connect(self.path, isolation_level=None, timeout=5)
        self.db.execute("PRAGMA foreign_keys=ON")
        self.db.execute("PRAGMA synchronous=FULL")
        self.db.execute("PRAGMA busy_timeout=5000")
        self.db.row_factory = sqlite3.Row
        got = self.db.execute("PRAGMA user_version").fetchone()[0]
        if got != VERSION:
            self.db.close()
            raise RuntimeError(f"schema version {got} != {VERSION}")

    @contextmanager
    def txn(self):
        """BEGIN IMMEDIATE：检查与写入在同一事务里，避免先查后改的空档。"""
        if self.db.in_transaction:
            yield self.db
            return
        self.db.execute("BEGIN IMMEDIATE")
        try:
            yield self.db
            self.db.execute("COMMIT")
        except BaseException:
            if self.db.in_transaction:
                self.db.execute("ROLLBACK")
            raise

    def close(self):
        self.db.close()

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        self.close()
