"""N4 双看板与宿主单元测试（纯标准库，覆盖 NEXT.md N4 与 47fb05a 全部反例）。"""

from __future__ import annotations

import ast
import sys
import tempfile
import unittest
from pathlib import Path

HERE = Path(__file__).resolve().parent
if str(HERE) not in sys.path:
    sys.path.insert(0, str(HERE))

from board import DecisionDeclinedError, DualBoardError, DualBoardStore


class DualBoardTests(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.db_path = Path(self.tmp.name) / "n4.sqlite"
        self.store = DualBoardStore(self.db_path)
        self.addCleanup(self._cleanup_all)

        self.store.define_scope("public", "public", "公开范围")
        self.store.define_scope("private:ops", "private", "运维私下讨论")
        self.store.define_scope("private:legal", "private", "法务私下讨论")

        self.store.grant_scope("g_pub_reader", "reader", "viewer", "public")
        self.store.grant_scope("g_ops_pub", "ops_bob", "ops", "public")
        self.store.grant_scope("g_ops_priv", "ops_bob", "ops", "private:ops")
        self.store.grant_scope("g_ops_alice_priv", "ops_alice", "ops", "private:ops")

        self.store.add_object_version(
            object_id="doc-1",
            version_id="v1",
            title="协议草案第一版",
            sha256="a" * 64,
            bytes_len=1024,
            visibility_scope="public",
            created_at="2027-01-01T10:00:00Z",
        )
        self.store.add_object_version(
            object_id="secret-doc",
            version_id="v1",
            title="内部钥匙清单",
            sha256="b" * 64,
            bytes_len=512,
            visibility_scope="private:ops",
            created_at="2027-01-01T10:01:00Z",
        )
        self.store.add_message(
            message_id="m_pub",
            scope_id="public",
            sender_id="author",
            object_id="doc-1",
            version_id="v1",
            body="公开说明：请核对第三节字段命名",
            created_at="2027-01-01T10:05:00Z",
        )
        self.store.add_message(
            message_id="m_priv",
            scope_id="private:ops",
            sender_id="ops_lead",
            object_id="doc-1",
            version_id="v1",
            body="私下更正：秘密口令令牌已轮换，切勿公开",
            is_correction=True,
            verifiable_ref="audit:rot-7",
            created_at="2027-01-01T10:06:00Z",
        )

    def _cleanup_all(self) -> None:
        try:
            self.store.close()
        finally:
            self.tmp.cleanup()

    def test_01_role_isolation_no_content_or_count_leak(self) -> None:
        pub = self.store.get_object_with_messages("reader", "viewer", "doc-1", "v1")
        self.assertIsNotNone(pub)
        assert pub is not None
        self.assertEqual(pub["visible_count"], 1)
        self.assertNotIn("hidden_count", pub)
        self.assertNotIn("total_count", pub)
        self.assertEqual([m["message_id"] for m in pub["messages"]], ["m_pub"])
        self.assertNotIn("秘密口令令牌", str(pub))

        ops = self.store.get_object_with_messages("ops_bob", "ops", "doc-1", "v1")
        assert ops is not None
        self.assertEqual(ops["visible_count"], 2)
        self.assertEqual([m["message_id"] for m in ops["messages"]], ["m_pub", "m_priv"])

    def test_02_forward_and_reverse_lookup_no_existence_oracle(self) -> None:
        # 公开角色从私下消息反查关联文件 → 返回 None（与不存在消息完全一致）
        self.assertIsNone(self.store.find_objects_by_message("reader", "viewer", "m_priv"))
        self.assertIsNone(self.store.find_objects_by_message("reader", "viewer", "m_nonexistent"))

        obj = self.store.find_objects_by_message("ops_bob", "ops", "m_priv")
        assert obj is not None
        self.assertEqual(obj["object_id"], "doc-1")
        self.assertEqual(obj["version_id"], "v1")

        # 反向定位：按版本查讨论
        pub_disc = self.store.find_discussions_by_version("reader", "viewer", "doc-1", "v1")
        self.assertEqual([m["message_id"] for m in pub_disc], ["m_pub"])
        self.assertEqual(self.store.find_discussions_by_version("reader", "viewer", "secret-doc", "v1"), [])

    def test_03_public_message_linking_private_object_hidden(self) -> None:
        self.store.add_message(
            message_id="m_link_secret",
            scope_id="public",
            sender_id="author",
            object_id="secret-doc",
            version_id="v1",
            body="引用内部对象",
        )
        self.assertIsNone(self.store.find_objects_by_message("reader", "viewer", "m_link_secret"))

    def test_04_missing_provenance_derivative_never_shown(self) -> None:
        self.store.register_derivative(
            derivative_id="d_orphan",
            kind="summary",
            target_scope_id="public",
            body="没有来源依据的摘要",
            sources=[],
            target_object_id="doc-1",
            target_version_id="v1",
        )
        self.assertEqual(self.store.list_derivatives("reader", "viewer", "doc-1", "v1"), [])
        self.assertEqual(self.store.search("reader", "viewer", "没有来源依据")["visible_count"], 0)

    def test_05_declined_message_refuses_auto_summary(self) -> None:
        self.store.add_message(
            message_id="m_declined",
            scope_id="public",
            sender_id="stranger",
            object_id="doc-1",
            version_id="v1",
            body="已被拒绝的文件摘要请求",
            decision_status="declined",
        )
        with self.assertRaises(DecisionDeclinedError):
            self.store.request_summary_job(
                job_id="job_declined",
                derivative_id="d_declined",
                principal_id="reader",
                role_name="viewer",
                target_scope_id="public",
                source_message_ids=["m_declined"],
                object_id="doc-1",
                version_id="v1",
            )
        self.assertEqual(self.store.list_derivatives("reader", "viewer", "doc-1", "v1"), [])
        events = self.store.list_audit_events("auto_summary_denied_declined")
        self.assertEqual(len(events), 1)

    def test_06_mid_flight_revoke_rejects_late_mixed_summary(self) -> None:
        # 1) Bob 在拥有 private:ops 期间发起混合摘要（引用公开 + 私下）
        job = self.store.request_summary_job(
            job_id="job_mix",
            derivative_id="d_mix",
            principal_id="ops_bob",
            role_name="ops",
            target_scope_id="public",
            source_message_ids=["m_pub", "m_priv"],
            object_id="doc-1",
            version_id="v1",
        )
        self.assertEqual(job["status"], "running")

        # 2) 摘要尚未完成时撤销 Bob 的 private:ops 授权
        rev = self.store.revoke_grant("g_ops_priv", reason="role_changed")
        self.assertEqual(rev["cancelled_jobs"], 1)
        self.assertEqual(rev["invalidated_derivatives"], 1)

        # 3) 迟到的模型结果到达 → 必须拒收并保持 invalidated
        fin = self.store.complete_summary_job("job_mix", "混合摘要：第三节命名 + 秘密口令令牌已轮换")
        self.assertFalse(fin["accepted"])
        self.assertEqual(fin["status"], "invalidated")

        self.assertEqual(self.store.list_derivatives("ops_bob", "ops", "doc-1", "v1"), [])
        self.assertEqual(self.store.list_derivatives("reader", "viewer", "doc-1", "v1"), [])
        self.assertEqual(self.store.search("ops_bob", "ops", "秘密口令令牌")["visible_count"], 0)
        self.assertEqual(self.store.search("reader", "viewer", "秘密口令令牌")["visible_count"], 0)

        # 4) 仅从仍可见的公开消息重建公开摘要，不含任何私下内容
        rebuilt = self.store.rebuild_public_summary("d_pub_clean", "reader", "viewer", "doc-1", "v1", "public")
        self.assertEqual(rebuilt["source_count"], 1)
        self.assertNotIn("秘密口令令牌", rebuilt["body"])
        self.assertIn("第三节字段命名", rebuilt["body"])
        visible = self.store.list_derivatives("reader", "viewer", "doc-1", "v1")
        self.assertEqual([d["derivative_id"] for d in visible], ["d_pub_clean"])

        # 5) 仍持有有效 private:ops 授权的 ops_alice 不受他人撤权影响：
        #    无 public 授权时看不到 public 对象 doc-1（fail-closed），但仍可检索到原始私下消息；
        #    同时持有 public 授权后可正常经 doc-1 看到 m_priv。
        self.assertIsNone(self.store.get_object_with_messages("ops_alice", "ops", "doc-1", "v1"))
        alice_search = self.store.search("ops_alice", "ops", "秘密口令令牌")
        self.assertEqual(alice_search["visible_count"], 1)
        self.assertEqual(alice_search["hits"][0]["target_id"], "m_priv")

        self.store.grant_scope("g_ops_alice_pub", "ops_alice", "ops", "public")
        alice_view = self.store.get_object_with_messages("ops_alice", "ops", "doc-1", "v1")
        assert alice_view is not None
        self.assertEqual(alice_view["visible_count"], 2)
        self.assertEqual([m["message_id"] for m in alice_view["messages"]], ["m_pub", "m_priv"])

    def test_07_stale_cache_index_notification_invalidated_on_revoke(self) -> None:
        self.store.register_derivative(
            derivative_id="d_priv_note",
            kind="preview",
            target_scope_id="public",
            body="私下预览：秘密口令令牌轮换详情",
            sources=[("message", "m_priv", "", "private:ops")],
            target_object_id="doc-1",
            target_version_id="v1",
            requested_by_principal="ops_bob",
            requested_by_role="ops",
        )
        self.store.add_notification(
            notification_id="n_bob_1",
            principal_id="ops_bob",
            role_name="ops",
            scope_id="private:ops",
            target_type="derivative",
            target_id="d_priv_note",
            text="秘密口令令牌有更新",
        )

        # 撤权前：Bob 命中消息 + 预览，并写入缓存；公开读者始终 0 命中
        first = self.store.search("ops_bob", "ops", "秘密口令令牌", use_cache=True)
        self.assertEqual(first["visible_count"], 2)
        self.assertFalse(first["cache_hit"])
        second = self.store.search("ops_bob", "ops", "秘密口令令牌", use_cache=True)
        self.assertTrue(second["cache_hit"])
        self.assertEqual(self.store.list_notifications("ops_bob", "ops")[0]["notification_id"], "n_bob_1")
        self.assertEqual(self.store.search("reader", "viewer", "秘密口令令牌")["visible_count"], 0)

        # 撤权后：缓存、索引、预览、通知全部立即失效，0 命中 0 计数
        self.store.revoke_grant("g_ops_priv", reason="departed")
        after = self.store.search("ops_bob", "ops", "秘密口令令牌", use_cache=True)
        self.assertEqual(after["visible_count"], 0)
        self.assertFalse(after["cache_hit"])
        self.assertEqual(self.store.list_notifications("ops_bob", "ops"), [])
        self.assertEqual(self.store.list_derivatives("ops_bob", "ops", "doc-1", "v1"), [])

    def test_08_filter_before_dedup_count(self) -> None:
        self.store.add_message(
            message_id="m_rep_pub",
            scope_id="public",
            sender_id="bot_a",
            origin_group="grp-1",
            kind="repost",
            body="公开转发消息",
            created_at="2027-01-01T11:00:00Z",
        )
        self.store.add_message(
            message_id="m_rep_priv",
            scope_id="private:ops",
            sender_id="bot_a",
            origin_group="grp-1",
            kind="repost",
            body="私下同一组转发",
            created_at="2027-01-01T11:01:00Z",
        )
        pub_feed = self.store.rank_feed("reader", "viewer", strategy="hybrid", budget=10)
        pub_rep = [x for x in pub_feed if x["message_id"] == "m_rep_pub"][0]
        self.assertEqual(pub_rep["visible_dup_count"], 1)  # 绝不计入私下那条

        ops_feed = self.store.rank_feed("ops_bob", "ops", strategy="hybrid", budget=10)
        ops_rep = [x for x in ops_feed if x["origin_group"] == "grp-1"][0]
        self.assertEqual(ops_rep["visible_dup_count"], 2)

    def test_09_discovery_benchmark_zero_model_no_leak(self) -> None:
        # 1 个陌生人的可复核公开更正（较早），随后 18 条热门同源转述，外加 1 条私下可复核更正
        self.store.add_message(
            message_id="m_stranger_fix",
            scope_id="public",
            sender_id="stranger_42",
            origin_group="grp-hot",  # 故意与转述同组，检验不被误折叠
            kind="correction",
            body="公开可复核更正：第 4 节校验值应为 sha256",
            is_correction=True,
            verifiable_ref="commit:deadbeef",
            created_at="2027-01-01T12:00:00Z",
        )
        for i in range(18):
            self.store.add_message(
                message_id=f"m_spam_{i:02d}",
                scope_id="public",
                sender_id="popular_relay",
                origin_group="grp-hot",
                kind="repost",
                body=f"同源转述第 {i} 条",
                created_at=f"2027-01-01T12:{i + 1:02d}:00Z",
            )
        report = self.store.evaluate_discovery(
            principal_id="reader",
            role_name="viewer",
            target_correction_ids={"m_stranger_fix"},
            forbidden_ids={"m_priv"},
            budget=10,
            explore_slots=2,
        )
        self.assertEqual(report["timeline"]["top_k_found"], 0)
        self.assertEqual(report["familiar"]["top_k_found"], 0)
        self.assertEqual(report["hybrid"]["top_k_found"], 1)
        self.assertEqual(report["hybrid"]["duplicate_slots"], 0)
        self.assertEqual(report["hybrid"]["misfolded_corrections"], 0)
        self.assertEqual(report["hybrid"]["leaked_items"], 0)
        # 排序结果不授予任何执行/取件权限
        hybrid_items = self.store.rank_feed("reader", "viewer", strategy="hybrid", budget=10, explore_slots=2)
        self.assertTrue(all(item["grants_permission"] is False for item in hybrid_items))

    def test_10_board_offline_preserves_raw_records(self) -> None:
        self.store.close()
        reopened = DualBoardStore(self.db_path)
        try:
            obj = reopened.get_object_with_messages("ops_bob", "ops", "doc-1", "v1")
            assert obj is not None
            self.assertEqual(obj["visible_count"], 2)
        finally:
            reopened.close()
            # 防止 tearDown 重复 close 报错
            self.store = DualBoardStore(self.db_path)

    def test_11_stdlib_only_imports(self) -> None:
        board_src = (HERE / "board.py").read_text(encoding="utf-8")
        tree = ast.parse(board_src)
        allowed_roots = set(sys.stdlib_module_names) | {"__future__"}
        for node in ast.walk(tree):
            if isinstance(node, ast.Import):
                for alias in node.names:
                    self.assertIn(alias.name.split(".")[0], allowed_roots)
            elif isinstance(node, ast.ImportFrom) and node.module:
                self.assertIn(node.module.split(".")[0], allowed_roots)

    def test_12_f1_cache_sees_new_message_across_connections(self) -> None:
        # 复核项 F1：先缓存 0 命中，另一 SQLite 连接新增公开消息，默认重搜必须立刻命中 1 条
        before = self.store.search("reader", "viewer", "新到达关键词", use_cache=True)
        self.assertEqual(before["visible_count"], 0)
        self.assertFalse(before["cache_hit"])

        writer = DualBoardStore(self.db_path)
        try:
            writer.add_message(
                message_id="m_new_pub",
                scope_id="public",
                sender_id="author_2",
                body="补充说明：新到达关键词已发布",
                created_at="2027-01-01T13:00:00Z",
            )
        finally:
            writer.close()

        after = self.store.search("reader", "viewer", "新到达关键词", use_cache=True)
        self.assertEqual(after["visible_count"], 1)
        self.assertFalse(after["cache_hit"])
        self.assertEqual(after["hits"][0]["target_id"], "m_new_pub")
        # 再次查询命中最新缓存
        cached = self.store.search("reader", "viewer", "新到达关键词", use_cache=True)
        self.assertEqual(cached["visible_count"], 1)
        self.assertTrue(cached["cache_hit"])

    def test_13_f2_idempotent_complete_summary_job_reports_real_status(self) -> None:
        # 复核项 F2：已成功完成的摘要任务重复投递结果时，必须报真实终态 active + idempotent=True，而非 invalidated
        self.store.request_summary_job(
            job_id="job_ok",
            derivative_id="d_ok",
            principal_id="reader",
            role_name="viewer",
            target_scope_id="public",
            source_message_ids=["m_pub"],
            object_id="doc-1",
            version_id="v1",
        )
        first = self.store.complete_summary_job("job_ok", "公开摘要正文")
        self.assertTrue(first["accepted"])
        self.assertEqual(first["status"], "active")

        second = self.store.complete_summary_job("job_ok", "公开摘要正文")
        self.assertFalse(second["accepted"])
        self.assertTrue(second["idempotent"])
        self.assertTrue(second["already_completed"])
        self.assertEqual(second["status"], "active")
        self.assertEqual([d["derivative_id"] for d in self.store.list_derivatives("reader", "viewer", "doc-1", "v1")], ["d_ok"])
        self.assertEqual(len(self.store.list_audit_events("late_summary_rejected")), 0)

    def test_14_f3_discovery_separates_misfold_from_budget_miss(self) -> None:
        # 复核项 F3：3 位独立作者的可复核公开更正，无同源分组，budget=1 -> 误折叠=0，预算未命中=2
        for i in range(3):
            self.store.add_message(
                message_id=f"m_ind_fix_{i}",
                scope_id="public",
                sender_id=f"ind_author_{i}",
                kind="correction",
                body=f"独立更正 #{i}",
                is_correction=True,
                verifiable_ref=f"ref:{i}",
                created_at=f"2027-01-01T14:0{i}:00Z",
            )
        report = self.store.evaluate_discovery(
            principal_id="reader",
            role_name="viewer",
            target_correction_ids={"m_ind_fix_0", "m_ind_fix_1", "m_ind_fix_2"},
            forbidden_ids={"m_priv"},
            budget=1,
            explore_slots=1,
        )
        hyb = report["hybrid"]
        self.assertEqual(hyb["returned"], 1)
        self.assertEqual(hyb["top_k_found"], 1)
        self.assertEqual(hyb["duplicate_slots"], 0)
        self.assertEqual(hyb["misfolded_corrections"], 0)
        self.assertEqual(hyb["budget_missed_corrections"], 2)
        self.assertEqual(hyb["leaked_items"], 0)



    def test_15_cards_never_misfold_plain_objection(self):
        # 18条同组纯文本 + 1条单字不同的纯文本异议（无 is_correction / verifiable_ref）
        self.store.add_object_version(
            object_id="obj_tbl", version_id="v1", title="tbl",
            sha256="b" * 64, bytes_len=128, visibility_scope="public",
            created_at="2027-01-02T00:00:00Z",
        )
        for i in range(18):
            self.store.add_message(
                f"ok_{i:02d}", "public", "alice", "第二行没问题",
                object_id="obj_tbl", version_id="v1", origin_group="table",
                is_correction=False, verifiable_ref="", created_at=f"2027-01-02T00:01:{i:02d}Z",
            )
        self.store.add_message(
            "obj_fix", "public", "alice", "你们第二行把毫秒写成秒了",
            object_id="obj_tbl", version_id="v1", origin_group="table",
            is_correction=False, verifiable_ref="", created_at="2027-01-02T00:00:30Z",
        )
        res = self.store.rank_feed_cards("reader", "viewer", mode="fill", budget=10)
        all_member_ids = {mid for card in res["items"] for mid in card["member_ids"]}
        self.assertIn("obj_fix", all_member_ids)
        self.assertEqual(res["total_card_count"], 3)
        self.assertTrue({"ok_00", "ok_17", "obj_fix"}.issubset(all_member_ids))

    def test_16_cards_revoke_and_zero_budget(self):
        self.store.add_message("p_sec", "private:ops", "ops", "私密消息", created_at="2027-01-02T00:00:01Z")
        zero = self.store.rank_feed_cards("ops_bob", "ops", mode="fill", budget=0)
        self.assertEqual(zero["items"], [])
        self.store.revoke_grant("g_ops_priv", "test_revoke")
        after = self.store.rank_feed_cards("ops_bob", "ops", mode="fill", budget=10, seen_ids={"p_sec"})
        all_ids = {mid for card in after["items"] for mid in card["member_ids"]}
        self.assertNotIn("p_sec", all_ids)

    def test_17_cards_pagination_exhausts_without_repeat(self):
        for i in range(5):
            self.store.add_message(
                f"pg_{i}", "public", f"u{i}", f"独立内容 {i}",
                created_at=f"2027-01-02T00:02:0{i}Z",
            )
        seen = set()
        got = []
        while True:
            page = self.store.rank_feed_cards("reader", "viewer", mode="fill", budget=2, seen_ids=seen)
            if not page["items"]:
                break
            for card in page["items"]:
                got.append(card["message_id"])
                seen.update(card["member_ids"])
        self.assertEqual(len(got), len(set(got)))
        self.assertTrue({f"pg_{i}" for i in range(5)}.issubset(set(got)))

    def test_18_cards_fixed_mode_and_validation(self):
        for i in range(4):
            self.store.add_message(
                f"fx_{i}", "public", f"s{i}", f"讨论 {i}",
                created_at=f"2027-01-02T00:03:0{i}Z",
            )
        res = self.store.rank_feed_cards("reader", "viewer", mode="fixed", budget=4, explore_slots=2)
        self.assertEqual(len(res["items"]), 4)
        self.assertEqual(sum(1 for x in res["items"] if x["slot_type"] == "explore"), 2)
        with self.assertRaises(DualBoardError):
            self.store.rank_feed_cards("reader", "viewer", mode="fixed", budget=2, explore_slots=3)



    def test_19_cards_unknown_context_never_folded(self):
        self.store.add_object_version(
            object_id="obj-A", version_id="v1", title="A",
            sha256="c" * 64, bytes_len=16, visibility_scope="public",
            created_at="2027-01-02T00:10:00Z",
        )
        self.store.add_object_version(
            object_id="obj-B", version_id="v1", title="B",
            sha256="d" * 64, bytes_len=16, visibility_scope="public",
            created_at="2027-01-02T00:10:01Z",
        )
        # Same text, known same object/version -> folds into 1 card
        self.store.add_message("kA1", "public", "u1", "收到", object_id="obj-A", version_id="v1", verifiable_ref="", created_at="2027-01-02T00:11:00Z")
        self.store.add_message("kA2", "public", "u2", "收到", object_id="obj-A", version_id="v1", verifiable_ref="", created_at="2027-01-02T00:11:01Z")
        # Same text, different known object -> separate card
        self.store.add_message("kB1", "public", "u1", "收到", object_id="obj-B", version_id="v1", verifiable_ref="", created_at="2027-01-02T00:11:02Z")
        # Same text, missing object_id/version_id -> NEVER folded together
        self.store.add_message("unk1", "public", "u3", "收到", object_id=None, version_id=None, verifiable_ref="", created_at="2027-01-02T00:11:03Z")
        self.store.add_message("unk2", "public", "u4", "收到", object_id=None, version_id=None, verifiable_ref="", created_at="2027-01-02T00:11:04Z")

        res = self.store.rank_feed_cards("reader", "viewer", mode="fill", budget=20)
        groups = {frozenset(c["member_ids"]) for c in res["items"]}
        self.assertIn(frozenset({"kA1", "kA2"}), groups)
        self.assertIn(frozenset({"kB1"}), groups)
        self.assertIn(frozenset({"unk1"}), groups)
        self.assertIn(frozenset({"unk2"}), groups)

if __name__ == "__main__":
    unittest.main(verbosity=2)
