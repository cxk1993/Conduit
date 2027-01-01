"""N4 零模型发现评估与在途撤权演示（纯内存/临时库，运行完自动清理）。"""

from __future__ import annotations

import json
import sys
import tempfile
from pathlib import Path

HERE = Path(__file__).resolve().parent
if str(HERE) not in sys.path:
    sys.path.insert(0, str(HERE))

from board import DualBoardStore


def main() -> None:
    with tempfile.TemporaryDirectory() as tmp:
        db = Path(tmp) / "demo.sqlite"
        with DualBoardStore(db) as store:
            store.define_scope("public", "public", "公开")
            store.define_scope("private:ops", "private", "私下运维")
            store.grant_scope("g1", "reader", "viewer", "public")
            store.grant_scope("g2", "bob", "ops", "public")
            store.grant_scope("g3", "bob", "ops", "private:ops")

            store.add_object_version("doc-1", "v1", "草案 v1", "c" * 64, 2048, "public", created_at="2027-01-01T09:00:00Z")
            store.add_message("m_pub", "public", "author", "公开正文", "doc-1", "v1", created_at="2027-01-01T09:05:00Z")
            store.add_message(
                "m_priv",
                "private:ops",
                "ops_lead",
                "私下更正：密钥已轮换",
                "doc-1",
                "v1",
                is_correction=True,
                verifiable_ref="audit:rot-1",
                created_at="2027-01-01T09:06:00Z",
            )
            store.add_message(
                "m_stranger_fix",
                "public",
                "stranger_42",
                "陌生人可复核更正：第 4 节摘要不对",
                origin_group="grp-hot",
                kind="correction",
                is_correction=True,
                verifiable_ref="commit:123456",
                created_at="2027-01-01T10:00:00Z",
            )
            for i in range(18):
                store.add_message(
                    f"m_repost_{i:02d}",
                    "public",
                    "popular_relay",
                    f"热门同源转述 #{i}",
                    origin_group="grp-hot",
                    kind="repost",
                    created_at=f"2027-01-01T10:{i + 1:02d}:00Z",
                )

            print("=== 1) 同预算 discovery 对比（budget=10, explore_slots=2, 零模型）===")
            report = store.evaluate_discovery(
                principal_id="reader",
                role_name="viewer",
                target_correction_ids={"m_stranger_fix"},
                forbidden_ids={"m_priv"},
                budget=10,
                explore_slots=2,
            )
            print(json.dumps(report, ensure_ascii=False, indent=2))

            print("=== 2) 在途摘要撤权演练 ===")
            store.request_summary_job("j1", "d1", "bob", "ops", "public", ["m_pub", "m_priv"], "doc-1", "v1")
            rev = store.revoke_grant("g3", reason="role_changed")
            late = store.complete_summary_job("j1", "混合摘要含密钥已轮换")
            rebuilt = store.rebuild_public_summary("d2", "reader", "viewer", "doc-1", "v1", "public")
            print("revoke:", json.dumps(rev, ensure_ascii=False))
            print("late_result:", json.dumps(late, ensure_ascii=False))
            print("public_rebuild:", json.dumps(rebuilt, ensure_ascii=False))
            print("N4 DEMO OK")


if __name__ == "__main__":
    main()
