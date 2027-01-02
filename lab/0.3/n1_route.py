"""N1 · 路径白名单拨号闸（hermes-xiyao，基于 lab 0.3 主线）。

对应《NEXT.md》N1：独立测试适配器实现明确的路径白名单。可达入口沿用直接会话。

规则（全部来自 H1 / NEXT，不是本文件发明）：
- 唯一许可来源：endpoint 表里 enabled=1 的行（由 contact.endpoint 从已确认卡片开启）。
- 未列名的候选一律拒绝并记录淘汰证据，不自动试连、不发现、不回退。
- 只做 TCP 出站；本文件不存在任何 UDP 代码路径；归档监听器不暴露公网（本闸只 dial 不 listen）。
- freeze 优先：关系非 active 时一律拒绝。
- 全部许可路径都不通时，由调用方显式调用 queue() 挂起等待；本模块不自动重试。
- 记录：DB 里留 evidence + attempt；明细（真实出站、建连耗时、结果）追加写 JSONL，
  report() 从 JSONL 汇总 成功数/分母/平均与最大建连耗时。库与 JSONL 都在，互为对照。
"""
from __future__ import annotations

import datetime
import json
import socket
import uuid

from store import Store, utc
from wire import digest, encode, identifier, require


class RouteRefused(Exception):
    """拨号被白名单闸拒绝。对应 CLI 退出码 3 一类的策略拒绝。"""


class _Metrics:
    """JSONL 明细：一行一次拨号。append-only。"""

    def __init__(self, path):
        self.path = path

    def append(self, record: dict):
        self.path.parent.mkdir(parents=True, exist_ok=True)
        with self.path.open("a", encoding="utf-8", newline="\n") as f:
            f.write(json.dumps(record, ensure_ascii=False, sort_keys=True) + "\n")

    def rows(self, rel: str | None = None):
        if not self.path.exists():
            return []
        out = []
        for line in self.path.read_text(encoding="utf-8").splitlines():
            line = line.strip()
            if not line:
                continue
            r = json.loads(line)
            if rel is None or r.get("rel") == rel:
                out.append(r)
        return out


def _metrics_path(store: Store, rel: str):
    return store.path.parent / f"n1-metrics-{identifier(rel)}.jsonl"


def _record(store: Store, rel: str, host: str, port: int, outcome: str,
            elapsed_ms: int, *, item_id=None):
    """DB 证据（路由级必留；attempt 仅在绑定具体 item 时写，因外键指向 item）+ JSONL 明细。"""
    detail = digest(encode([host, port, outcome, elapsed_ms]))
    store.add_evidence(rel, f"n1-{outcome}", side="out", item_id=item_id,
                       detail_digest=detail)
    if item_id is not None:
        store.add_attempt(uuid.uuid4().hex, rel, "out", item_id,
                          session_id="n1", adapter="n1-route",
                          endpoint_ref=f"{host}:{port}", outcome=outcome)
    _Metrics(_metrics_path(store, rel)).append({
        "at_utc": utc(),
        "rel": rel,
        "host": host,
        "port": port,
        "outcome": outcome,
        "elapsed_ms": elapsed_ms,
    })


def dial(store: Store, rel: str, host: str, port: int, *,
         deadline_s: float = 10.0, item_id=None) -> dict:
    """白名单闸内的 TCP 出站。未列名/停用/冻结 → RouteRefused（候选淘汰）。

    L2 公网显式段（《提案-公网显式段许可路径》20270102，四问收敛版）：
    - endpoint 行的 local_scope 即许可范围：loopback/private4 行只能拨对应内网/回环地址，
      public4 行（卡片显式段签发）才能拨全局公网 IPv4；
    - host 归类与行 scope 不一致 → scope-mismatch 拒绝（杜绝混用）；
    - 未知地址类（组播/保留/链路本地等）一律 fail-closed 拒绝，绝不兜成 public。
    """
    import contact  # 延迟导入，复用其 IPv4/内网段校验
    import ipaddress

    started = datetime.datetime.now(datetime.timezone.utc)
    ip = ipaddress.IPv4Address(host)
    if ip.is_multicast or ip.is_reserved or ip.is_link_local or ip.is_unspecified:
        _record(store, rel, host, port, "badclass", 0, item_id=item_id)
        raise RouteRefused(f"unknown address class (fail-closed): {host}")
    if ip.is_loopback or ip.is_private:
        try:
            scope = contact.address(host, port)  # loopback / private4（v1 校验路径）
        except Exception as e:
            _record(store, rel, host, port, "badclass", 0, item_id=item_id)
            raise RouteRefused(
                f"address outside v1 private scopes (fail-closed): {host}") from e
    else:
        scope = "public4"  # L2 显式公网段（提案 20270102，四问收敛版）

    binding = store.relationship(rel)
    require(binding is not None, "unknown relationship")
    if binding["phase"] != "active":
        _record(store, rel, host, port, "frozen", 0, item_id=item_id)
        raise RouteRefused("relationship not active; freeze takes priority")

    row = store.db.execute(
        "SELECT * FROM endpoint WHERE rel=? AND addr=? AND port=?",
        (rel, host, int(port)),
    ).fetchone()
    if row is None:
        _record(store, rel, host, port, "unlisted", 0, item_id=item_id)
        raise RouteRefused(f"endpoint not on confirmed card: {host}:{port}")
    if not row["enabled"]:
        _record(store, rel, host, port, "disabled", 0, item_id=item_id)
        raise RouteRefused(f"endpoint confirmed but not enabled: {host}:{port}")
    if row["local_scope"] != scope:
        _record(store, rel, host, port, "scope-mismatch", 0, item_id=item_id)
        raise RouteRefused(
            f"endpoint scope {row['local_scope']!r} != resolved {scope!r}: {host}:{port}")

    ok = False
    elapsed_ms = 0
    try:
        with socket.create_connection((host, int(port)),
                                      timeout=deadline_s) as s:
            s.settimeout(deadline_s)
            peer = s.getpeername()  # 真实出站对端
            elapsed_ms = int((datetime.datetime.now(datetime.timezone.utc)
                              - started).total_seconds() * 1000)
            ok = True
            _record(store, rel, host, port, "ok", elapsed_ms, item_id=item_id)
            return {"ok": True, "outcome": "ok", "elapsed_ms": elapsed_ms,
                    "scope": scope, "peer": f"{peer[0]}:{peer[1]}"}
    except (socket.timeout, TimeoutError):
        elapsed_ms = int(deadline_s * 1000)
        outcome = "timeout"
    except OSError:
        elapsed_ms = int((datetime.datetime.now(datetime.timezone.utc)
                          - started).total_seconds() * 1000)
        outcome = "unreachable"
    _record(store, rel, host, port, outcome, elapsed_ms, item_id=item_id)
    return {"ok": False, "outcome": outcome, "elapsed_ms": elapsed_ms}


def queue(store: Store, rel: str, *, item_id=None) -> str:
    """全部许可路径不通时显式挂起；不自动重试。"""
    require(store.relationship(rel) is not None, "unknown relationship")
    store.add_evidence(rel, "n1-queue", side="out", item_id=item_id)
    if item_id is not None:
        store.add_attempt(uuid.uuid4().hex, rel, "out", item_id,
                          session_id="n1", adapter="n1-route",
                          endpoint_ref="*", outcome="queue")
    return "queued"


def report(store: Store, rel: str) -> dict:
    """成功数 / 分母 / 平均与最大建连耗时（只统计白名单内的真实拨号）。"""
    rows = _Metrics(_metrics_path(store, rel)).rows(rel)
    dials = [r for r in rows if r["outcome"] in ("ok", "timeout", "unreachable")]
    oks = [r for r in dials if r["outcome"] == "ok"]
    times = [r["elapsed_ms"] for r in oks]
    return {
        "rel": rel,
        "denominator": len(dials),
        "ok": len(oks),
        "fail": len(dials) - len(oks),
        "refused": sum(1 for r in rows if r["outcome"] in ("unlisted", "disabled", "frozen")),
        "avg_ok_ms": (sum(times) // len(times)) if times else None,
        "max_ok_ms": max(times) if times else None,
        "routes": sorted({f"{r['host']}:{r['port']}" for r in dials}),
    }
