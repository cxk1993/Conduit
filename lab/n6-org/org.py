"""Conduit N6 · 组织与冲突（本地最小切片，合成数据）。

只为确实排他的工作声明范围、任期与代理；唯一占用由有权资源的资源端在
同一事务里判定。两份真实而冲突的声明相遇 → 该时段挂 contested，两份都不发，
其他时段与普通交流照常；没有共同规则就一直挂着，有约定规则才 resolve。

表：
  org(org, state)                      组织：active / dissolved
  representative(org, rep, term_until) 代表：任期（到期即失效）
  delegation(did, org, rep, agent, scope, until, state)  代理权限
  slot(slot, state, holder, claim_id, org)  资源端的时段：free / held / contested
  claim(cid, slot, org, agent, did, state, at)  granted / contested / rejected
  conflict(cid, slot, claim_a, claim_b, state, winner, resolved_at)
  message(mid, sender, recipient, body, at)    普通交流（与组织状态无关）
"""
from __future__ import annotations

import secrets
import sqlite3
import time
from contextlib import contextmanager
from pathlib import Path

DDL = """
CREATE TABLE IF NOT EXISTS org(
  org TEXT PRIMARY KEY,
  state TEXT NOT NULL CHECK(state IN ('active','dissolved'))
) STRICT;
CREATE TABLE IF NOT EXISTS representative(
  org TEXT NOT NULL REFERENCES org(org), rep TEXT NOT NULL,
  term_until INTEGER NOT NULL, PRIMARY KEY(org, rep)
) STRICT;
CREATE TABLE IF NOT EXISTS delegation(
  did TEXT PRIMARY KEY, org TEXT NOT NULL REFERENCES org(org), rep TEXT NOT NULL,
  agent TEXT NOT NULL, scope TEXT NOT NULL, until INTEGER NOT NULL,
  state TEXT NOT NULL CHECK(state IN ('live','revoked'))
) STRICT;
CREATE TABLE IF NOT EXISTS slot(
  slot TEXT PRIMARY KEY,
  state TEXT NOT NULL CHECK(state IN ('free','held','contested')),
  holder TEXT, claim_id TEXT, org TEXT
) STRICT;
CREATE TABLE IF NOT EXISTS claim(
  cid TEXT PRIMARY KEY, slot TEXT NOT NULL REFERENCES slot(slot), org TEXT NOT NULL,
  agent TEXT NOT NULL, did TEXT NOT NULL, state TEXT NOT NULL
  CHECK(state IN ('granted','contested','rejected')), at INTEGER NOT NULL
) STRICT;
CREATE TABLE IF NOT EXISTS conflict(
  cid INTEGER PRIMARY KEY, slot TEXT NOT NULL,
  claim_a TEXT NOT NULL, claim_b TEXT NOT NULL,
  state TEXT NOT NULL CHECK(state IN ('open','resolved')),
  winner TEXT, resolved_at INTEGER,
  rule TEXT, rule_version TEXT, resolved_by TEXT
) STRICT;
CREATE TABLE IF NOT EXISTS use_log(
  uid INTEGER PRIMARY KEY, slot TEXT NOT NULL, org TEXT NOT NULL, agent TEXT NOT NULL,
  at INTEGER NOT NULL
) STRICT;
CREATE TABLE IF NOT EXISTS message(
  mid INTEGER PRIMARY KEY, sender TEXT NOT NULL, recipient TEXT NOT NULL,
  body TEXT NOT NULL, at INTEGER NOT NULL
) STRICT;
PRAGMA user_version=2;
"""


class OrgError(Exception):
    pass


class NoAuthority(OrgError):
    pass


class OrgDissolved(OrgError):
    pass


class NotHolder(OrgError):
    pass


class NoConflict(OrgError):
    pass


def _now(now):
    return int(time.time()) if now is None else int(now)


class Node:
    def __init__(self, path, *, create: bool = False):
        p = Path(path)
        if create:
            if p.exists():
                raise FileExistsError(p)
            db = sqlite3.connect(p, isolation_level=None, timeout=5)
            db.executescript(DDL)
        else:
            db = sqlite3.connect(p, isolation_level=None, timeout=5)
        db.execute("PRAGMA foreign_keys=ON")
        db.row_factory = sqlite3.Row
        if db.execute("PRAGMA user_version").fetchone()[0] != 2:
            db.close()
            raise OrgError("schema version mismatch")
        self.db = db

    def close(self):
        self.db.close()

    @contextmanager
    def tx(self):
        self.db.execute("BEGIN IMMEDIATE")
        try:
            yield
        except BaseException:
            self.db.execute("ROLLBACK")
            raise
        else:
            self.db.execute("COMMIT")

    # ---------- 组织 / 代表 / 代理 ----------

    def add_org(self, org):
        with self.tx():
            self.db.execute("INSERT INTO org(org,state) VALUES(?,'active')", (org,))

    def add_rep(self, org, rep, term_until):
        with self.tx():
            self.db.execute(
                "INSERT INTO representative(org,rep,term_until) VALUES(?,?,?)",
                (org, rep, int(term_until)),
            )

    def dissolve(self, org):
        with self.tx():
            self.db.execute("UPDATE org SET state='dissolved' WHERE org=?", (org,))

    def delegate(self, org, rep, agent, scope, until, *, now=None):
        """代表在任期内把某一范围的代理权给 agent。返回 did。"""
        now = _now(now)
        r = self.db.execute(
            "SELECT r.term_until, o.state FROM representative r JOIN org o USING(org) "
            "WHERE r.org=? AND r.rep=?", (org, rep)).fetchone()
        if r is None or r["term_until"] <= now:
            raise NoAuthority("rep term expired or unknown")
        if r["state"] != "active":
            raise OrgDissolved(org)
        if until <= now:
            raise NoAuthority("delegation already expired")
        did = secrets.token_hex(8)
        with self.tx():
            self.db.execute(
                "INSERT INTO delegation(did,org,rep,agent,scope,until,state) "
                "VALUES(?,?,?,?,?,?,'live')", (did, org, rep, agent, scope, int(until)))
        return did

    def _authority(self, org, agent, slot, now):
        rows = self.db.execute(
            "SELECT d.did, d.scope, d.until, d.rep, d.state AS dstate, r.term_until, "
            "o.state AS ostate FROM delegation d JOIN representative r "
            "ON r.org=d.org AND r.rep=d.rep JOIN org o ON o.org=d.org "
            "WHERE d.org=? AND d.agent=?", (org, agent)).fetchall()
        for row in rows:
            if row["ostate"] != "active":
                continue
            if row["dstate"] != "live":
                continue
            if row["until"] <= now or row["term_until"] <= now:
                continue
            if row["scope"] in ("*", "slot:" + slot):
                return row
        return None

    # ---------- 唯一占用 ----------

    def claim(self, slot, org, agent, *, now=None):
        """资源端的唯一占用：同一事务里查授权与现有占用。返回 dict。"""
        now = _now(now)
        cid = secrets.token_hex(8)
        with self.tx():
            # 授权与组织状态都在同一 BEGIN IMMEDIATE 事务内读（复核备注 TOCTOU）
            o = self.db.execute("SELECT state FROM org WHERE org=?", (org,)).fetchone()
            if o is None or o["state"] != "active":
                raise OrgDissolved(org)
            auth = self._authority(org, agent, slot, now)
            if auth is None:
                raise NoAuthority("no live authority for this slot")
            row = self.db.execute("SELECT * FROM slot WHERE slot=?", (slot,)).fetchone()
            if row is None:
                self.db.execute(
                    "INSERT INTO slot(slot,state,holder,claim_id,org) VALUES(?,'free',NULL,NULL,NULL)",
                    (slot,))
                row = self.db.execute("SELECT * FROM slot WHERE slot=?", (slot,)).fetchone()
            if row["state"] == "free":
                self.db.execute(
                    "INSERT INTO claim(cid,slot,org,agent,did,state,at) VALUES(?,?,?,?,?,'granted',?)",
                    (cid, slot, org, agent, auth["did"], now))
                self.db.execute(
                    "UPDATE slot SET state='held', holder=?, claim_id=?, org=? WHERE slot=?",
                    (agent, cid, org, slot))
                return {"state": "granted", "claim": cid}
            if row["state"] == "held":
                if row["org"] == org and row["holder"] == agent:
                    return {"state": "already-held", "claim": row["claim_id"]}
                self.db.execute(
                    "INSERT INTO claim(cid,slot,org,agent,did,state,at) VALUES(?,?,?,?,?,'contested',?)",
                    (cid, slot, org, agent, auth["did"], now))
                self.db.execute(
                    "INSERT INTO conflict(slot,claim_a,claim_b,state) VALUES(?,?,?,'open')",
                    (slot, row["claim_id"], cid))
                self.db.execute("UPDATE slot SET state='contested' WHERE slot=?", (slot,))
                return {"state": "conflict", "claim": cid, "against": row["claim_id"]}
            # contested：不加新声明，保持冲突
            return {"state": "contested", "claim": None}

    def open_conflict(self, slot):
        r = self.db.execute(
            "SELECT cid FROM conflict WHERE slot=? AND state='open' ORDER BY cid DESC LIMIT 1",
            (slot,)).fetchone()
        return None if r is None else r["cid"]

    def resolve(self, slot, winner_cid, *, rule, rule_version="v1", resolved_by="caller", now=None):
        """只有约定了共同规则（rule 非空）才收口；否则保持冲突。
        裁决记录（规则文本/版本/裁决者/时间）与执行许可分开：resolve 只记结果，
        实际动用前由 use() 复查今天的执行人是否还在任。"""
        if not rule:
            raise NoConflict("no agreed rule; keep the conflict")
        now = _now(now)
        with self.tx():
            cf = self.db.execute(
                "SELECT * FROM conflict WHERE slot=? AND state='open'", (slot,)).fetchone()
            if cf is None:
                raise NoConflict(slot)
            if winner_cid not in (cf["claim_a"], cf["claim_b"]):
                raise NoConflict("winner not one of the two claims")
            loser = cf["claim_b"] if winner_cid == cf["claim_a"] else cf["claim_a"]
            self.db.execute("UPDATE claim SET state='rejected' WHERE cid=?", (loser,))
            w = self.db.execute("SELECT org,agent FROM claim WHERE cid=?", (winner_cid,)).fetchone()
            self.db.execute(
                "UPDATE slot SET state='held', holder=?, claim_id=?, org=? WHERE slot=?",
                (w["agent"], winner_cid, w["org"], slot))
            self.db.execute(
                "UPDATE conflict SET state='resolved', winner=?, resolved_at=?, "
                "rule=?, rule_version=?, resolved_by=? WHERE cid=?",
                (winner_cid, now, rule, rule_version, resolved_by, cf["cid"]))
        return {"state": "resolved", "winner": winner_cid, "rule": rule,
                "rule_version": rule_version, "resolved_by": resolved_by}

    def use(self, slot, org, agent, *, now=None):
        """实际动用前由资源端复查：名额还归这个组织，且这位执行人今天仍有授权。
        裁决给了 A 所在的组织，不等于 A 的执行者今天还能用；组织可另派有现时授权的人履约。"""
        now = _now(now)
        with self.tx():
            # 授权/持有/组织状态的读都在同一个 BEGIN IMMEDIATE 事务里（复核备注 TOCTOU）
            s = self.db.execute("SELECT * FROM slot WHERE slot=?", (slot,)).fetchone()
            if s is None or s["state"] != "held" or s["org"] != org:
                raise NotHolder(slot)
            o = self.db.execute("SELECT state FROM org WHERE org=?", (org,)).fetchone()
            if o is None or o["state"] != "active":
                raise OrgDissolved(org)
            if self._authority(org, agent, slot, now) is None:
                raise NoAuthority("no live authority at use time")
            self.db.execute("INSERT INTO use_log(slot,org,agent,at) VALUES(?,?,?,?)",
                            (slot, org, agent, now))
        return {"state": "allowed", "slot": slot, "agent": agent}

    def slot(self, slot):
        r = self.db.execute("SELECT * FROM slot WHERE slot=?", (slot,)).fetchone()
        return dict(r) if r else None

    # ---------- 普通交流（与组织状态无关） ----------

    def say(self, sender, recipient, body, *, now=None):
        with self.tx():
            cur = self.db.execute(
                "INSERT INTO message(sender,recipient,body,at) VALUES(?,?,?,?)",
                (sender, recipient, body, _now(now)))
            return cur.lastrowid

    def inbox(self, recipient):
        return [dict(r) for r in self.db.execute(
            "SELECT * FROM message WHERE recipient=? ORDER BY mid", (recipient,))]
