"""N4 双看板与宿主：按关系/角色过滤的本地查询层（仅使用 Python 标准库）。

核心不变式：
1. 先按当前有效授权筛选，再查询、排序、计数、去重——不返回隐藏数量或存在性。
2. 派生物（摘要/预览/索引/通知）必须有完整来源依据（derivative_sources），缺失则拒展。
3. 拒绝接收/处理的记录（decision_status='declined'）不得触发自动摘要。
4. 授权变更递增 grant_epoch，立即失效受影响的缓存、索引、通知与在途摘要任务；
   迟到的在途结果落库前二次核查，混合/失权摘要一律标为 invalidated 并拒绝激活。
5. 完全停用模型仍可浏览、跨栏定位、检索与排序；高优先级排序不授予任何取件或执行权限。
6. 看板连接关闭或下线不影响 SQLite 中的原始 objects / messages 记录。
"""

from __future__ import annotations

from collections import deque
import json
import re
import sqlite3
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

SCHEMA_PATH = Path(__file__).with_name("schema.sql")
_WORD_RE = re.compile(r"[A-Za-z0-9_]+|[\u4e00-\u9fff]+")


def utc_now() -> str:
    return datetime.now(timezone.utc).replace(microsecond=0).isoformat().replace("+00:00", "Z")


def tokenize(text: str) -> list[str]:
    """零依赖中英文分词：英文小写词 + 中文单字/二字切分。"""
    tokens: set[str] = set()
    for chunk in _WORD_RE.findall(text or ""):
        if chunk.isascii():
            tokens.add(chunk.lower())
        else:
            if len(chunk) == 1:
                tokens.add(chunk)
            else:
                for i in range(len(chunk) - 1):
                    tokens.add(chunk[i : i + 2])
                if len(chunk) <= 8:
                    tokens.add(chunk)
    return sorted(tokens)


class DualBoardError(Exception):
    """N4 查询层基类异常。"""


class DecisionDeclinedError(DualBoardError):
    """拒绝后的记录禁止自动摘要。"""


class DualBoardStore:
    def __init__(self, db_path: str | Path) -> None:
        self.db_path = Path(db_path)
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        self.conn = sqlite3.connect(str(self.db_path))
        self.conn.row_factory = sqlite3.Row
        self.conn.execute("PRAGMA foreign_keys = ON")
        self.conn.executescript(SCHEMA_PATH.read_text(encoding="utf-8"))
        self.conn.commit()

    def close(self) -> None:
        if self.conn is not None:
            self.conn.close()
            self.conn = None  # type: ignore[assignment]

    def __enter__(self) -> "DualBoardStore":
        return self

    def __exit__(self, *_: Any) -> None:
        self.close()

    # ---------- 元数据与审计 ----------

    def grant_epoch(self) -> int:
        row = self.conn.execute("SELECT value FROM meta WHERE key = 'grant_epoch'").fetchone()
        return int(row["value"]) if row else 1

    def data_epoch(self) -> int:
        row = self.conn.execute("SELECT value FROM meta WHERE key = 'data_epoch'").fetchone()
        return int(row["value"]) if row else 1

    def _bump_meta_epoch(self, key: str) -> int:
        row = self.conn.execute("SELECT value FROM meta WHERE key = ?", (key,)).fetchone()
        next_epoch = (int(row["value"]) if row else 1) + 1
        self.conn.execute(
            "INSERT INTO meta (key, value) VALUES (?, ?) "
            "ON CONFLICT(key) DO UPDATE SET value = excluded.value",
            (key, str(next_epoch)),
        )
        return next_epoch

    def _bump_epoch(self) -> int:
        return self._bump_meta_epoch("grant_epoch")

    def _bump_data_epoch(self) -> int:
        next_epoch = self._bump_meta_epoch("data_epoch")
        # Purge invalidated and stale data_epoch cache rows
        self.conn.execute("DELETE FROM query_cache WHERE valid = 0 OR cache_key NOT LIKE ?", (f"%|%|%|{next_epoch}|%",))
        return next_epoch

    def _audit(self, event_type: str, detail: dict[str, Any], ts: str | None = None) -> None:
        self.conn.execute(
            "INSERT INTO audit_events (event_type, detail_json, created_at) VALUES (?, ?, ?)",
            (event_type, json.dumps(detail, ensure_ascii=False, sort_keys=True), ts or utc_now()),
        )

    def list_audit_events(self, event_type: str | None = None) -> list[dict[str, Any]]:
        if event_type:
            rows = self.conn.execute(
                "SELECT event_id, event_type, detail_json, created_at FROM audit_events "
                "WHERE event_type = ? ORDER BY event_id",
                (event_type,),
            ).fetchall()
        else:
            rows = self.conn.execute(
                "SELECT event_id, event_type, detail_json, created_at FROM audit_events ORDER BY event_id"
            ).fetchall()
        return [
            {
                "event_id": r["event_id"],
                "event_type": r["event_type"],
                "detail": json.loads(r["detail_json"]),
                "created_at": r["created_at"],
            }
            for r in rows
        ]

    # ---------- 范围与授权 ----------

    def define_scope(self, scope_id: str, kind: str, description: str = "") -> None:
        with self.conn:
            self.conn.execute(
                "INSERT INTO scopes (scope_id, kind, description) VALUES (?, ?, ?) "
                "ON CONFLICT(scope_id) DO UPDATE SET kind = excluded.kind, description = excluded.description",
                (scope_id, kind, description),
            )

    def grant_scope(
        self,
        grant_id: str,
        principal_id: str,
        role_name: str,
        scope_id: str,
        granted_at: str | None = None,
    ) -> int:
        ts = granted_at or utc_now()
        with self.conn:
            self.conn.execute(
                "INSERT INTO role_grants (grant_id, principal_id, role_name, scope_id, status, granted_at) "
                "VALUES (?, ?, ?, ?, 'active', ?)",
                (grant_id, principal_id, role_name, scope_id, ts),
            )
            epoch = self._bump_epoch()
            self._audit(
                "grant_added",
                {"grant_id": grant_id, "principal_id": principal_id, "role_name": role_name, "scope_id": scope_id},
                ts,
            )
        return epoch

    def allowed_scopes(self, principal_id: str, role_name: str) -> list[str]:
        rows = self.conn.execute(
            "SELECT DISTINCT scope_id FROM role_grants "
            "WHERE principal_id = ? AND role_name = ? AND status = 'active' ORDER BY scope_id",
            (principal_id, role_name),
        ).fetchall()
        return [r["scope_id"] for r in rows]

    def revoke_grant(
        self,
        grant_id: str,
        reason: str = "manual_revoke",
        revoked_at: str | None = None,
    ) -> dict[str, Any]:
        """撤权并立即复查/失效受影响的缓存、索引、通知与在途摘要任务。

        不删除原始 objects / messages。
        """
        ts = revoked_at or utc_now()
        with self.conn:
            grant = self.conn.execute(
                "SELECT grant_id, principal_id, role_name, scope_id, status FROM role_grants WHERE grant_id = ?",
                (grant_id,),
            ).fetchone()
            if not grant:
                raise DualBoardError(f"Grant not found: {grant_id}")
            if grant["status"] == "revoked":
                return {"grant_id": grant_id, "already_revoked": True, "grant_epoch": self.grant_epoch()}

            principal_id = grant["principal_id"]
            role_name = grant["role_name"]
            scope_id = grant["scope_id"]

            self.conn.execute(
                "UPDATE role_grants SET status = 'revoked', revoked_at = ?, reason = ? WHERE grant_id = ?",
                (ts, reason, grant_id),
            )
            epoch = self._bump_epoch()

            # 1) 失效该身份的全部查询缓存
            cache_cur = self.conn.execute(
                "UPDATE query_cache SET valid = 0 WHERE principal_id = ? AND role_name = ? AND valid = 1",
                (principal_id, role_name),
            )
            # 2) 失效该身份在该范围内的通知
            notif_cur = self.conn.execute(
                "UPDATE notifications SET valid = 0 "
                "WHERE principal_id = ? AND role_name = ? AND scope_id = ? AND valid = 1",
                (principal_id, role_name, scope_id),
            )
            # 3) 若该身份仍有其他 active grant 覆盖此 scope，不取消共享派生物；否则取消其在途摘要并失效其混合派生物
            still_has_scope = self.conn.execute(
                "SELECT 1 FROM role_grants WHERE principal_id = ? AND role_name = ? AND scope_id = ? AND status = 'active'",
                (principal_id, role_name, scope_id),
            ).fetchone()

            cancelled_jobs = 0
            invalidated_derivatives = 0
            invalidated_index = 0
            if not still_has_scope:
                # 找到所有引用了被撤销 scope 的派生物（含由该身份发起的混合摘要/个人派生物）
                affected_rows = self.conn.execute(
                    "SELECT DISTINCT d.derivative_id, d.target_scope_id, d.requested_by_principal, d.requested_by_role "
                    "FROM derivatives d "
                    "JOIN derivative_sources ds ON ds.derivative_id = d.derivative_id "
                    "WHERE ds.source_scope_id = ? AND d.status IN ('pending', 'active')",
                    (scope_id,),
                ).fetchall()
                for row in affected_rows:
                    same_requester = (
                        row["requested_by_principal"] == principal_id
                        and row["requested_by_role"] == role_name
                    )
                    # 跨范围混合派生物（如 public 目标却引用 private 来源）或该撤权者名下的派生物，一律立即失效
                    cross_scope_mixed = row["target_scope_id"] != scope_id
                    if same_requester or cross_scope_mixed:
                        did = row["derivative_id"]
                        self.conn.execute(
                            "UPDATE derivatives SET status = 'invalidated', invalidated_at = ?, "
                            "invalidation_reason = ? WHERE derivative_id = ?",
                            (ts, f"scope_revoked:{scope_id}:{reason}", did),
                        )
                        invalidated_derivatives += 1
                        jcur = self.conn.execute(
                            "UPDATE derivative_jobs SET status = 'cancelled_revoked', finished_at = ?, reason = ? "
                            "WHERE derivative_id = ? AND status = 'running'",
                            (ts, f"scope_revoked:{scope_id}:{reason}", did),
                        )
                        cancelled_jobs += jcur.rowcount
                        icur = self.conn.execute(
                            "UPDATE search_index SET valid = 0 WHERE target_type = 'derivative' AND target_id = ? AND valid = 1",
                            (did,),
                        )
                        invalidated_index += icur.rowcount
                        # 同时失效引用该派生物的通知（无论属于谁）
                        self.conn.execute(
                            "UPDATE notifications SET valid = 0 WHERE target_type = 'derivative' AND target_id = ? AND valid = 1",
                            (did,),
                        )

            result = {
                "grant_id": grant_id,
                "scope_id": scope_id,
                "grant_epoch": epoch,
                "invalidated_cache": cache_cur.rowcount,
                "invalidated_notifications": notif_cur.rowcount,
                "cancelled_jobs": cancelled_jobs,
                "invalidated_derivatives": invalidated_derivatives,
                "invalidated_index": invalidated_index,
            }
            self._audit("grant_revoked", result, ts)
            return result

    # ---------- 原始对象与消息 ----------

    def add_object_version(
        self,
        object_id: str,
        version_id: str,
        title: str,
        sha256: str,
        bytes_len: int,
        visibility_scope: str,
        owner_role: str = "owner",
        media_type: str = "text/plain",
        state: str = "stored",
        created_at: str | None = None,
    ) -> None:
        ts = created_at or utc_now()
        with self.conn:
            self.conn.execute(
                "INSERT INTO objects "
                "(object_id, version_id, title, media_type, sha256, bytes_len, visibility_scope, owner_role, state, created_at) "
                "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                (object_id, version_id, title, media_type, sha256, bytes_len, visibility_scope, owner_role, state, ts),
            )
            self._index_text(title, "object", object_id, visibility_scope, version_id)
            self._bump_data_epoch()

    def add_message(
        self,
        message_id: str,
        scope_id: str,
        sender_id: str,
        body: str,
        object_id: str | None = None,
        version_id: str | None = None,
        origin_group: str = "",
        kind: str = "note",
        is_correction: bool = False,
        verifiable_ref: str = "",
        decision_status: str = "accepted",
        created_at: str | None = None,
    ) -> None:
        ts = created_at or utc_now()
        with self.conn:
            self.conn.execute(
                "INSERT INTO messages "
                "(message_id, object_id, version_id, scope_id, sender_id, origin_group, kind, body, "
                "is_correction, verifiable_ref, decision_status, created_at) "
                "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                (
                    message_id,
                    object_id,
                    version_id,
                    scope_id,
                    sender_id,
                    origin_group,
                    kind,
                    body,
                    1 if is_correction else 0,
                    verifiable_ref,
                    decision_status,
                    ts,
                ),
            )
            if decision_status != "declined":
                self._index_text(body, "message", message_id, scope_id, "")
                self._bump_data_epoch()

    def _index_text(
        self,
        text: str,
        target_type: str,
        target_id: str,
        scope_id: str,
        target_version_id: str,
    ) -> None:
        for term in tokenize(text):
            self.conn.execute(
                "INSERT INTO search_index (term, target_type, target_id, target_version_id, scope_id, valid) "
                "VALUES (?, ?, ?, ?, ?, 1)",
                (term, target_type, target_id, target_version_id, scope_id),
            )

    def add_notification(
        self,
        notification_id: str,
        principal_id: str,
        role_name: str,
        scope_id: str,
        target_type: str,
        target_id: str,
        text: str,
        created_at: str | None = None,
    ) -> None:
        with self.conn:
            self.conn.execute(
                "INSERT INTO notifications "
                "(notification_id, principal_id, role_name, scope_id, target_type, target_id, text, valid, created_at) "
                "VALUES (?, ?, ?, ?, ?, ?, ?, 1, ?)",
                (notification_id, principal_id, role_name, scope_id, target_type, target_id, text, created_at or utc_now()),
            )

    # ---------- 派生物与在途摘要任务 ----------

    def _check_sources_info(self, source_message_ids: list[str]) -> list[sqlite3.Row]:
        if not source_message_ids:
            return []
        placeholders = ",".join("?" for _ in source_message_ids)
        rows = self.conn.execute(
            f"SELECT message_id, scope_id, object_id, version_id, decision_status, body "
            f"FROM messages WHERE message_id IN ({placeholders})",
            source_message_ids,
        ).fetchall()
        found = {r["message_id"] for r in rows}
        missing = set(source_message_ids) - found
        if missing:
            raise DualBoardError(f"Unknown source messages: {sorted(missing)}")
        return rows

    def request_summary_job(
        self,
        job_id: str,
        derivative_id: str,
        principal_id: str,
        role_name: str,
        target_scope_id: str,
        source_message_ids: list[str],
        object_id: str | None = None,
        version_id: str | None = None,
        model_id: str = "external-llm",
        started_at: str | None = None,
    ) -> dict[str, Any]:
        """创建在途摘要任务；拒绝的记录禁止自动摘要，无授权来源禁止发起。"""
        ts = started_at or utc_now()
        allowed = set(self.allowed_scopes(principal_id, role_name))
        src_rows = self._check_sources_info(source_message_ids)

        for r in src_rows:
            if r["decision_status"] == "declined":
                with self.conn:
                    self._audit(
                        "auto_summary_denied_declined",
                        {"job_id": job_id, "message_id": r["message_id"], "principal_id": principal_id},
                        ts,
                    )
                raise DecisionDeclinedError(f"Cannot summarize declined message: {r['message_id']}")
            if r["scope_id"] not in allowed:
                raise DualBoardError(f"Principal lacks active grant for source scope: {r['scope_id']}")

        epoch = self.grant_epoch()
        with self.conn:
            self.conn.execute(
                "INSERT INTO derivatives "
                "(derivative_id, kind, target_object_id, target_version_id, target_scope_id, "
                "requested_by_principal, requested_by_role, body, model_id, status, created_at) "
                "VALUES (?, 'summary', ?, ?, ?, ?, ?, '', ?, 'pending', ?)",
                (derivative_id, object_id, version_id, target_scope_id, principal_id, role_name, model_id, ts),
            )
            for r in src_rows:
                self.conn.execute(
                    "INSERT INTO derivative_sources "
                    "(derivative_id, source_type, source_id, source_version_id, source_scope_id) "
                    "VALUES (?, 'message', ?, '', ?)",
                    (derivative_id, r["message_id"], r["scope_id"]),
                )
            self.conn.execute(
                "INSERT INTO derivative_jobs "
                "(job_id, derivative_id, requested_by_principal, requested_by_role, start_epoch, status, started_at) "
                "VALUES (?, ?, ?, ?, ?, 'running', ?)",
                (job_id, derivative_id, principal_id, role_name, epoch, ts),
            )
        return {"job_id": job_id, "derivative_id": derivative_id, "start_epoch": epoch, "status": "running"}

    def complete_summary_job(
        self,
        job_id: str,
        generated_body: str,
        finished_at: str | None = None,
    ) -> dict[str, Any]:
        """在途摘要迟到结果到达时二次复核：若来源授权已撤销或任务已取消，拒收并标 invalidated。"""
        ts = finished_at or utc_now()
        with self.conn:
            job = self.conn.execute(
                "SELECT job_id, derivative_id, requested_by_principal, requested_by_role, status, reason "
                "FROM derivative_jobs WHERE job_id = ?",
                (job_id,),
            ).fetchone()
            if not job:
                raise DualBoardError(f"Job not found: {job_id}")
            did = job["derivative_id"]
            if job["status"] == "completed":
                deriv_now = self.conn.execute(
                    "SELECT status FROM derivatives WHERE derivative_id = ?",
                    (did,),
                ).fetchone()
                real_status = deriv_now["status"] if deriv_now else "missing"
                self._audit(
                    "duplicate_summary_receipt",
                    {"job_id": job_id, "derivative_id": did, "status": real_status},
                    ts,
                )
                return {
                    "job_id": job_id,
                    "derivative_id": did,
                    "accepted": False,
                    "idempotent": True,
                    "already_completed": True,
                    "status": real_status,
                }
            if job["status"] != "running":
                reject_reason = job["reason"] or job["status"]
                self._audit(
                    "late_summary_rejected",
                    {"job_id": job_id, "derivative_id": did, "reason": reject_reason},
                    ts,
                )
                return {
                    "job_id": job_id,
                    "derivative_id": did,
                    "accepted": False,
                    "idempotent": False,
                    "already_completed": False,
                    "status": "invalidated",
                    "reason": reject_reason,
                }

            deriv = self.conn.execute(
                "SELECT target_scope_id FROM derivatives WHERE derivative_id = ?",
                (did,),
            ).fetchone()
            sources = self.conn.execute(
                "SELECT source_type, source_id, source_scope_id FROM derivative_sources WHERE derivative_id = ?",
                (did,),
            ).fetchall()
            allowed_now = set(
                self.allowed_scopes(job["requested_by_principal"], job["requested_by_role"])
            )
            if not sources:
                reason = "missing_provenance"
            elif any(s["source_scope_id"] not in allowed_now for s in sources):
                reason = "mixed_source_revoked"
            else:
                reason = ""

            if reason:
                self.conn.execute(
                    "UPDATE derivatives SET status = 'invalidated', invalidated_at = ?, invalidation_reason = ? "
                    "WHERE derivative_id = ?",
                    (ts, reason, did),
                )
                self.conn.execute(
                    "UPDATE derivative_jobs SET status = 'cancelled_revoked', finished_at = ?, reason = ? WHERE job_id = ?",
                    (ts, reason, job_id),
                )
                self._audit(
                    "late_summary_rejected",
                    {"job_id": job_id, "derivative_id": did, "reason": reason},
                    ts,
                )
                return {"job_id": job_id, "derivative_id": did, "accepted": False, "status": "invalidated", "reason": reason}

            # 即使发起人仍有权，也不允许把无该范围授权的来源写入更宽目标范围索引而不留 source_scope_id
            self.conn.execute(
                "UPDATE derivatives SET body = ?, status = 'active' WHERE derivative_id = ?",
                (generated_body, did),
            )
            self.conn.execute(
                "UPDATE derivative_jobs SET status = 'completed', finished_at = ? WHERE job_id = ?",
                (ts, job_id),
            )
            # 若为混合来源，索引严格挂在最窄来源范围，避免通过宽范围搜索词泄露
            index_scope = deriv["target_scope_id"]
            if any(s["source_scope_id"] != deriv["target_scope_id"] for s in sources):
                # 取首个非目标范围（私密来源）作为索引隔离边界，且查询时仍会逐条复核全部 sources
                non_target = [s["source_scope_id"] for s in sources if s["source_scope_id"] != deriv["target_scope_id"]]
                index_scope = sorted(non_target)[0]
            self._index_text(generated_body, "derivative", did, index_scope, "")
            self._bump_data_epoch()
            return {"job_id": job_id, "derivative_id": did, "accepted": True, "status": "active"}

    def register_derivative(
        self,
        derivative_id: str,
        kind: str,
        target_scope_id: str,
        body: str,
        sources: list[tuple[str, str, str, str]],
        target_object_id: str | None = None,
        target_version_id: str | None = None,
        requested_by_principal: str = "",
        requested_by_role: str = "",
        model_id: str = "none",
        created_at: str | None = None,
    ) -> None:
        """直接登记派生物（含可构造无来源记录以测试 fail-closed 拒展）。

        sources 每项为 (source_type, source_id, source_version_id, source_scope_id)。
        """
        ts = created_at or utc_now()
        with self.conn:
            self.conn.execute(
                "INSERT INTO derivatives "
                "(derivative_id, kind, target_object_id, target_version_id, target_scope_id, "
                "requested_by_principal, requested_by_role, body, model_id, status, created_at) "
                "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, 'active', ?)",
                (
                    derivative_id,
                    kind,
                    target_object_id,
                    target_version_id,
                    target_scope_id,
                    requested_by_principal,
                    requested_by_role,
                    body,
                    model_id,
                    ts,
                ),
            )
            for stype, sid, sver, sscope in sources:
                self.conn.execute(
                    "INSERT INTO derivative_sources "
                    "(derivative_id, source_type, source_id, source_version_id, source_scope_id) "
                    "VALUES (?, ?, ?, ?, ?)",
                    (derivative_id, stype, sid, sver, sscope),
                )
            index_scope = target_scope_id
            for _, _, _, sscope in sources:
                if sscope != target_scope_id:
                    index_scope = sscope
                    break
            self._index_text(body, "derivative", derivative_id, index_scope, "")
            self._bump_data_epoch()

    def rebuild_public_summary(
        self,
        derivative_id: str,
        principal_id: str,
        role_name: str,
        object_id: str,
        version_id: str,
        target_scope_id: str = "public",
    ) -> dict[str, Any]:
        """仅从当前可见且未拒绝的目标范围消息重建摘要，绝不复用已失效混合摘要。"""
        allowed = set(self.allowed_scopes(principal_id, role_name))
        if target_scope_id not in allowed:
            raise DualBoardError(f"Caller lacks scope grant: {target_scope_id}")

        rows = self.conn.execute(
            "SELECT message_id, body, scope_id FROM messages "
            "WHERE object_id = ? AND version_id = ? AND scope_id = ? AND decision_status != 'declined' "
            "ORDER BY created_at, message_id",
            (object_id, version_id, target_scope_id),
        ).fetchall()
        body = " | ".join(r["body"] for r in rows)
        sources = [("message", r["message_id"], "", r["scope_id"]) for r in rows]
        self.register_derivative(
            derivative_id=derivative_id,
            kind="summary",
            target_scope_id=target_scope_id,
            body=body,
            sources=sources,
            target_object_id=object_id,
            target_version_id=version_id,
            requested_by_principal=principal_id,
            requested_by_role=role_name,
            model_id="none",
        )
        return {"derivative_id": derivative_id, "source_count": len(sources), "body": body}

    # ---------- 按角色/范围过滤的查询 API ----------

    def _is_derivative_visible(self, derivative_id: str, allowed: set[str]) -> bool:
        row = self.conn.execute(
            "SELECT target_scope_id, status FROM derivatives WHERE derivative_id = ?",
            (derivative_id,),
        ).fetchone()
        if not row or row["status"] != "active" or row["target_scope_id"] not in allowed:
            return False
        sources = self.conn.execute(
            "SELECT source_type, source_id, source_version_id, source_scope_id "
            "FROM derivative_sources WHERE derivative_id = ?",
            (derivative_id,),
        ).fetchall()
        # 无来源依据 => fail-closed 拒展
        if not sources:
            return False
        for s in sources:
            if s["source_scope_id"] not in allowed:
                return False
            if s["source_type"] == "message":
                m = self.conn.execute(
                    "SELECT scope_id, decision_status FROM messages WHERE message_id = ?",
                    (s["source_id"],),
                ).fetchone()
                if not m or m["scope_id"] not in allowed or m["decision_status"] == "declined":
                    return False
            elif s["source_type"] == "object":
                o = self.conn.execute(
                    "SELECT visibility_scope, state FROM objects WHERE object_id = ? AND version_id = ?",
                    (s["source_id"], s["source_version_id"]),
                ).fetchone()
                if not o or o["visibility_scope"] not in allowed or o["state"] != "stored":
                    return False
        return True

    def get_object_with_messages(
        self,
        principal_id: str,
        role_name: str,
        object_id: str,
        version_id: str | None = None,
    ) -> dict[str, Any] | None:
        allowed = self.allowed_scopes(principal_id, role_name)
        if not allowed:
            return None
        ph = ",".join("?" for _ in allowed)
        if version_id is not None:
            obj = self.conn.execute(
                f"SELECT * FROM objects WHERE object_id = ? AND version_id = ? AND visibility_scope IN ({ph})",
                [object_id, version_id, *allowed],
            ).fetchone()
        else:
            obj = self.conn.execute(
                f"SELECT * FROM objects WHERE object_id = ? AND visibility_scope IN ({ph}) "
                f"ORDER BY created_at DESC LIMIT 1",
                [object_id, *allowed],
            ).fetchone()
        if not obj:
            return None
        msgs = self.conn.execute(
            f"SELECT message_id, object_id, version_id, scope_id, sender_id, origin_group, kind, body, "
            f"is_correction, verifiable_ref, decision_status, created_at "
            f"FROM messages WHERE object_id = ? AND version_id = ? AND scope_id IN ({ph}) "
            f"ORDER BY created_at, message_id",
            [obj["object_id"], obj["version_id"], *allowed],
        ).fetchall()
        msg_list = [dict(m) for m in msgs]
        return {
            "object": dict(obj),
            "messages": msg_list,
            "visible_count": len(msg_list),
        }

    def find_objects_by_message(
        self,
        principal_id: str,
        role_name: str,
        message_id: str,
    ) -> dict[str, Any] | None:
        """正向定位：从消息查关联文件版本；任一端无权限均返回 None（不暴露存在性）。"""
        allowed = self.allowed_scopes(principal_id, role_name)
        if not allowed:
            return None
        ph = ",".join("?" for _ in allowed)
        msg = self.conn.execute(
            f"SELECT message_id, object_id, version_id, scope_id FROM messages "
            f"WHERE message_id = ? AND scope_id IN ({ph})",
            [message_id, *allowed],
        ).fetchone()
        if not msg or not msg["object_id"]:
            return None
        obj = self.conn.execute(
            f"SELECT * FROM objects WHERE object_id = ? AND version_id = ? AND visibility_scope IN ({ph})",
            [msg["object_id"], msg["version_id"], *allowed],
        ).fetchone()
        if not obj:
            return None
        return dict(obj)

    def find_discussions_by_version(
        self,
        principal_id: str,
        role_name: str,
        object_id: str,
        version_id: str,
    ) -> list[dict[str, Any]]:
        """反向定位：从文件版本查当前角色有权看到的讨论。"""
        res = self.get_object_with_messages(principal_id, role_name, object_id, version_id)
        return res["messages"] if res else []

    def list_derivatives(
        self,
        principal_id: str,
        role_name: str,
        object_id: str | None = None,
        version_id: str | None = None,
        kind: str | None = None,
    ) -> list[dict[str, Any]]:
        allowed = set(self.allowed_scopes(principal_id, role_name))
        if not allowed:
            return []
        clauses = ["status = 'active'"]
        params: list[Any] = []
        if object_id is not None:
            clauses.append("target_object_id = ?")
            params.append(object_id)
        if version_id is not None:
            clauses.append("target_version_id = ?")
            params.append(version_id)
        if kind is not None:
            clauses.append("kind = ?")
            params.append(kind)
        rows = self.conn.execute(
            f"SELECT * FROM derivatives WHERE {' AND '.join(clauses)} ORDER BY created_at, derivative_id",
            params,
        ).fetchall()
        out: list[dict[str, Any]] = []
        for r in rows:
            if self._is_derivative_visible(r["derivative_id"], allowed):
                out.append(dict(r))
        return out

    def list_notifications(self, principal_id: str, role_name: str) -> list[dict[str, Any]]:
        allowed = set(self.allowed_scopes(principal_id, role_name))
        if not allowed:
            return []
        ph = ",".join("?" for _ in allowed)
        rows = self.conn.execute(
            f"SELECT * FROM notifications WHERE principal_id = ? AND role_name = ? "
            f"AND valid = 1 AND scope_id IN ({ph}) ORDER BY created_at, notification_id",
            [principal_id, role_name, *sorted(allowed)],
        ).fetchall()
        out: list[dict[str, Any]] = []
        for r in rows:
            if r["target_type"] == "derivative" and not self._is_derivative_visible(r["target_id"], allowed):
                continue
            out.append(dict(r))
        return out

    def search(
        self,
        principal_id: str,
        role_name: str,
        query: str,
        use_cache: bool = True,
    ) -> dict[str, Any]:
        """先按授权过滤，再检索与计数；缓存绑定 grant_epoch 与 data_epoch，在撤权或跨连接数据变更后立即失效。"""
        allowed_list = self.allowed_scopes(principal_id, role_name)
        allowed = set(allowed_list)
        epoch = self.grant_epoch()
        d_epoch = self.data_epoch()
        terms = tokenize(query)
        cache_key = f"{principal_id}|{role_name}|{epoch}|{d_epoch}|{' '.join(terms)}"

        if not allowed or not terms:
            return {"query": query, "hits": [], "visible_count": 0, "cache_hit": False}

        if use_cache:
            cached = self.conn.execute(
                "SELECT payload_json FROM query_cache WHERE cache_key = ? AND valid = 1 AND grant_epoch = ?",
                (cache_key, epoch),
            ).fetchone()
            if cached:
                payload = json.loads(cached["payload_json"])
                payload["cache_hit"] = True
                return payload

        scope_ph = ",".join("?" for _ in allowed_list)
        term_ph = ",".join("?" for _ in terms)
        idx_rows = self.conn.execute(
            f"SELECT DISTINCT target_type, target_id, target_version_id, scope_id "
            f"FROM search_index WHERE valid = 1 AND scope_id IN ({scope_ph}) AND term IN ({term_ph}) "
            f"ORDER BY target_type, target_id",
            [*allowed_list, *terms],
        ).fetchall()

        hits: list[dict[str, Any]] = []
        for r in idx_rows:
            ttype, tid, tver = r["target_type"], r["target_id"], r["target_version_id"]
            if ttype == "message":
                m = self.conn.execute(
                    "SELECT message_id, scope_id, body, decision_status FROM messages WHERE message_id = ?",
                    (tid,),
                ).fetchone()
                if m and m["scope_id"] in allowed and m["decision_status"] != "declined":
                    hits.append({"target_type": "message", "target_id": tid, "scope_id": m["scope_id"], "snippet": m["body"]})
            elif ttype == "object":
                o = self.conn.execute(
                    "SELECT object_id, version_id, visibility_scope, title FROM objects WHERE object_id = ? AND version_id = ?",
                    (tid, tver),
                ).fetchone()
                if o and o["visibility_scope"] in allowed:
                    hits.append(
                        {"target_type": "object", "target_id": tid, "version_id": tver, "scope_id": o["visibility_scope"], "snippet": o["title"]}
                    )
            elif ttype == "derivative":
                if self._is_derivative_visible(tid, allowed):
                    d = self.conn.execute(
                        "SELECT target_scope_id, body FROM derivatives WHERE derivative_id = ?",
                        (tid,),
                    ).fetchone()
                    if d:
                        hits.append({"target_type": "derivative", "target_id": tid, "scope_id": d["target_scope_id"], "snippet": d["body"]})

        payload = {"query": query, "hits": hits, "visible_count": len(hits), "cache_hit": False}
        if use_cache:
            with self.conn:
                self.conn.execute(
                    "INSERT INTO query_cache (cache_key, principal_id, role_name, grant_epoch, payload_json, valid, created_at) "
                    "VALUES (?, ?, ?, ?, ?, 1, ?) "
                    "ON CONFLICT(cache_key) DO UPDATE SET payload_json = excluded.payload_json, valid = 1, grant_epoch = excluded.grant_epoch",
                    (cache_key, principal_id, role_name, epoch, json.dumps(payload, ensure_ascii=False), utc_now()),
                )
        return payload

    # ---------- 零模型发现价值排序与同预算评估 ----------

    def _prepare_hybrid_pool(
        self,
        rows: list[dict[str, Any]],
        sender_freq: dict[str, int],
        explore_slots: int,
    ) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
        """返回 (完整去重排序池, 探索槽候选) —— 供排序与误折叠/预算未命中指标分离计算使用。"""
        grouped: dict[str, list[dict[str, Any]]] = {}
        singles: list[dict[str, Any]] = []
        for r in rows:
            if r["origin_group"] and not r["is_correction"] and not r["verifiable_ref"]:
                grouped.setdefault(r["origin_group"], []).append(r)
            else:
                singles.append(r)

        deduped: list[dict[str, Any]] = []
        for r in singles:
            deduped.append({**r, "visible_dup_count": 1, "grants_permission": False})
        for _, grp in grouped.items():
            rep = sorted(grp, key=lambda x: (x["created_at"], x["message_id"]), reverse=True)[0]
            deduped.append({**rep, "visible_dup_count": len(grp), "grants_permission": False})

        explore_pool = sorted(
            [
                x
                for x in deduped
                if sender_freq[x["sender_id"]] <= 1 and (x["is_correction"] or x["verifiable_ref"])
            ],
            key=lambda x: (1 if x["verifiable_ref"] else 0, x["created_at"], x["message_id"]),
            reverse=True,
        )
        explore_ids = {x["message_id"] for x in explore_pool[:explore_slots]}
        main_pool = sorted(
            [x for x in deduped if x["message_id"] not in explore_ids],
            key=lambda x: (
                1 if x["verifiable_ref"] else 0,
                sender_freq[x["sender_id"]],
                x["created_at"],
                x["message_id"],
            ),
            reverse=True,
        )
        return main_pool, explore_pool

    def rank_feed(
        self,
        principal_id: str,
        role_name: str,
        strategy: str = "hybrid",
        budget: int = 10,
        explore_slots: int = 2,
    ) -> list[dict[str, Any]]:
        """零模型信息流排序：先按当前授权筛选，再统计频次、折叠同源与排序。"""
        allowed = self.allowed_scopes(principal_id, role_name)
        if not allowed or budget <= 0:
            return []
        ph = ",".join("?" for _ in allowed)
        # 第一步强制过滤范围与非拒绝状态
        rows = [
            dict(r)
            for r in self.conn.execute(
                f"SELECT message_id, object_id, version_id, scope_id, sender_id, origin_group, kind, body, "
                f"is_correction, verifiable_ref, decision_status, created_at "
                f"FROM messages WHERE scope_id IN ({ph}) AND decision_status != 'declined' "
                f"ORDER BY created_at DESC, message_id DESC",
                allowed,
            ).fetchall()
        ]
        # 所有统计（sender_freq / visible_dup_count）严格只基于已过滤的 rows！
        sender_freq: dict[str, int] = {}
        for r in rows:
            sender_freq[r["sender_id"]] = sender_freq.get(r["sender_id"], 0) + 1

        if strategy == "timeline":
            selected = rows[:budget]
            return [
                {**r, "visible_dup_count": 1, "grants_permission": False, "slot_type": "timeline"}
                for r in selected
            ]

        if strategy == "familiar":
            ordered = sorted(
                rows,
                key=lambda r: (sender_freq[r["sender_id"]], r["created_at"], r["message_id"]),
                reverse=True,
            )
            return [
                {**r, "visible_dup_count": 1, "grants_permission": False, "slot_type": "familiar"}
                for r in ordered[:budget]
            ]

        if strategy != "hybrid":
            raise DualBoardError(f"Unknown ranking strategy: {strategy}")

        main_pool, explore_pool = self._prepare_hybrid_pool(rows, sender_freq, explore_slots)
        reserved = [{**x, "slot_type": "explore"} for x in explore_pool[:explore_slots]]
        main_take = max(0, budget - len(reserved))
        result = [{**x, "slot_type": "main"} for x in main_pool[:main_take]] + reserved
        return result[:budget]

    def evaluate_discovery(
        self,
        principal_id: str,
        role_name: str,
        target_correction_ids: set[str],
        forbidden_ids: set[str],
        budget: int = 10,
        explore_slots: int = 2,
    ) -> dict[str, dict[str, Any]]:
        """同预算对比 timeline / familiar / hybrid 的发现率、重复占位、误折叠、预算未命中与泄露数。"""
        allowed = self.allowed_scopes(principal_id, role_name)
        if allowed:
            ph = ",".join("?" for _ in allowed)
            visible_rows = [
                dict(r)
                for r in self.conn.execute(
                    f"SELECT message_id, object_id, version_id, scope_id, sender_id, origin_group, kind, body, "
                    f"is_correction, verifiable_ref, decision_status, created_at "
                    f"FROM messages WHERE scope_id IN ({ph}) AND decision_status != 'declined' "
                    f"ORDER BY created_at DESC, message_id DESC",
                    allowed,
                ).fetchall()
            ]
        else:
            visible_rows = []
        visible_ids = {r["message_id"] for r in visible_rows}
        visible_targets = target_correction_ids & visible_ids
        sender_freq: dict[str, int] = {}
        for r in visible_rows:
            sender_freq[r["sender_id"]] = sender_freq.get(r["sender_id"], 0) + 1
        main_pool, explore_pool = self._prepare_hybrid_pool(visible_rows, sender_freq, explore_slots)
        hybrid_pool_ids = {x["message_id"] for x in main_pool} | {x["message_id"] for x in explore_pool[:explore_slots]}

        report: dict[str, dict[str, Any]] = {}
        for strategy in ("timeline", "familiar", "hybrid"):
            ranked = self.rank_feed(principal_id, role_name, strategy=strategy, budget=budget, explore_slots=explore_slots)
            ids = [x["message_id"] for x in ranked]
            id_set = set(ids)
            seen_groups: set[str] = set()
            dup_slots = 0
            for x in ranked:
                g = x["origin_group"]
                if g and not x["is_correction"]:
                    if g in seen_groups:
                        dup_slots += 1
                    else:
                        seen_groups.add(g)
            found = len(id_set & target_correction_ids)
            leaked = len(id_set & forbidden_ids)
            if strategy == "hybrid":
                # 仅在折叠阶段实际消失的可见目标计为误折叠；折叠后留存但因 budget 落选的计为预算未命中
                misfolded = len(visible_targets - hybrid_pool_ids)
                budget_missed = len((visible_targets & hybrid_pool_ids) - id_set)
            else:
                misfolded = 0
                budget_missed = len(visible_targets - id_set)
            report[strategy] = {
                "returned": len(ranked),
                "top_k_found": found,
                "top_k_target": len(target_correction_ids),
                "duplicate_slots": dup_slots,
                "misfolded_corrections": misfolded,
                "budget_missed_corrections": budget_missed,
                "leaked_items": leaked,
            }
        return report

    # ---------- PR #8 对照策略：严格原件折叠 + 讨论/来源双层轮换（可选，不改变 rank_feed 默认契约） ----------

    @staticmethod
    def _interleave(groups):
        queues = deque(deque(g) for g in groups if g)
        while queues:
            q = queues.popleft()
            yield q.popleft()
            if q:
                queues.append(q)

    def rank_feed_cards(
        self,
        principal_id: str,
        role_name: str,
        mode: str = "fill",
        budget: int = 10,
        explore_slots: int = 2,
        seen_ids: set[str] | None = None,
    ) -> dict[str, Any]:
        """严格按 (scope_id, object_id, version_id, body) 逐字折叠可见原件，保留全部 member_ids，提供 fill / fixed 轮换分页。

        - 先按当前角色授权与非 declined 过滤，再折叠、计数与排序。
        - seen_ids 由调用方在实际展示后推进（展现 != 已读，不自动发回执）。
        - 返回 grant_epoch / data_epoch 供调用方在撤权或数据变更后重置快照。
        """
        if budget < 0:
            raise DualBoardError("budget must be >= 0")
        if mode not in ("fill", "fixed"):
            raise DualBoardError(f"Unknown card rotation mode: {mode}")
        if mode == "fixed" and not (0 <= explore_slots <= budget):
            raise DualBoardError("explore_slots must be in [0, budget] for fixed mode")

        seen = set(seen_ids or ())
        g_epoch = self.grant_epoch()
        d_epoch = self.data_epoch()
        allowed = self.allowed_scopes(principal_id, role_name)
        if not allowed or budget == 0:
            return {
                "mode": mode,
                "items": [],
                "unseen_card_count": 0,
                "total_card_count": 0,
                "grant_epoch": g_epoch,
                "data_epoch": d_epoch,
            }

        ph = ",".join("?" for _ in allowed)
        rows = [
            dict(r)
            for r in self.conn.execute(
                f"SELECT message_id, object_id, version_id, scope_id, sender_id, origin_group, kind, body, "
                f"is_correction, verifiable_ref, decision_status, created_at "
                f"FROM messages WHERE scope_id IN ({ph}) AND decision_status != 'declined' "
                f"ORDER BY created_at ASC, message_id ASC",
                allowed,
            ).fetchall()
        ]

        # 严格仅对同权限域、同对象、同版本、逐字相同的正文折叠；保留全部原始 message_id
        grouped: dict[tuple[str, ...], list[dict[str, Any]]] = {}
        for r in rows:
            if r["object_id"] and r["version_id"]:
                key = ("thread", r["scope_id"], r["object_id"], r["version_id"], r["body"])
            else:
                # 缺少可靠讨论/版本定位时不凭同文合并，默认分开展示
                key = ("standalone", r["message_id"])
            grouped.setdefault(key, []).append(r)

        def _make_card(members: list[dict[str, Any]], slot_type: str = "card") -> dict[str, Any]:
            rep = members[0]
            return {
                **rep,
                "member_ids": [m["message_id"] for m in members],
                "visible_dup_count": len(members),
                "grants_permission": False,
                "slot_type": slot_type,
            }

        raw_cards = list(grouped.values())
        unseen_cards = [c for c in raw_cards if not any(m["message_id"] in seen for m in c)]

        # 双层轮换：先讨论 (scope, object, version)，再来源 (sender_id)
        by_thread: dict[tuple[str, str, str], dict[str, list[list[dict[str, Any]]]]] = {}
        for c in raw_cards:
            first = c[0]
            if first["object_id"] and first["version_id"]:
                th = (first["scope_id"], first["object_id"], first["version_id"])
            else:
                th = (first["scope_id"], f"standalone:{first['message_id']}", "")
            by_thread.setdefault(th, {}).setdefault(first["sender_id"], []).append(c)
        rotated = list(self._interleave(self._interleave(s.values()) for s in by_thread.values()))

        # 主列表排序：基于已过滤的 rows 计算 sender_freq，保持确定性
        sender_freq: dict[str, int] = {}
        for r in rows:
            sender_freq[r["sender_id"]] = sender_freq.get(r["sender_id"], 0) + 1
        main_ranked = sorted(
            raw_cards,
            key=lambda c: (
                1 if c[0]["verifiable_ref"] else 0,
                sender_freq[c[0]["sender_id"]],
                c[-1]["created_at"],
                c[-1]["message_id"],
            ),
            reverse=True,
        )

        selected: list[dict[str, Any]] = []
        picked: set[str] = set()
        if mode == "fill":
            for c in main_ranked + rotated:
                if len(selected) >= budget:
                    break
                rep_id = c[0]["message_id"]
                if rep_id not in picked and not any(m["message_id"] in seen for m in c):
                    selected.append(_make_card(c, "main" if c in main_ranked else "rotate"))
                    picked.add(rep_id)
        else:
            reserve: list[dict[str, Any]] = []
            if explore_slots:
                for c in rotated:
                    rep_id = c[0]["message_id"]
                    if not any(m["message_id"] in seen for m in c):
                        reserve.append(_make_card(c, "explore"))
                        picked.add(rep_id)
                        if len(reserve) == explore_slots:
                            break
            main_part: list[dict[str, Any]] = []
            for c in main_ranked:
                if len(main_part) + len(reserve) >= budget:
                    break
                rep_id = c[0]["message_id"]
                if rep_id not in picked and not any(m["message_id"] in seen for m in c):
                    main_part.append(_make_card(c, "main"))
                    picked.add(rep_id)
            selected = main_part + reserve

        return {
            "mode": mode,
            "items": selected,
            "unseen_card_count": len(unseen_cards),
            "total_card_count": len(raw_cards),
            "grant_epoch": g_epoch,
            "data_epoch": d_epoch,
        }
