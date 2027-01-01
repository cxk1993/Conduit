"""N2 演示：寄件人 S、保管者 K、收件人 R 永不同时在线（合成数据）。

v3 三期限：T=expires_at、R=recover_until、H=hard_until。python demo.py
"""
from __future__ import annotations

import sys
import tempfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import deposit as d  # noqa: E402

NOW = 1_800_000_000


def main():
    with tempfile.TemporaryDirectory() as tmp:
        keeper = Path(tmp) / "keeper"
        d.init_keeper(keeper)
        r_priv, r_pub = d.new_keypair()
        print("1 收件人 R 备好密钥对；保管目录已建（v3）")

        t1 = d.deposit(keeper, b"review my CSV, page 3 only", r_pub,
                       NOW + 86400, "一次校样复核", now=NOW,
                       hard_until=NOW + 90000, recover_span=600)
        print("2 S 放入邀请；ticket =", t1[:8] + "…")
        print("  保管者看到的：", next(m for m in d.list_deposits(keeper, now=NOW)
                                     if m["ticket"] == t1) | {"ticket": t1[:8] + "…"})

        got = d.take(keeper, t1, r_priv, now=NOW + 3600)
        print("3 R 首取（claimed；R = 首次 + 600s）：", got.decode())
        got2 = d.take(keeper, t1, r_priv, now=NOW + 3601)
        print("4 R 之前重取 → 同一内容（可恢复）：", got2 == got)
        try:
            d.take(keeper, t1, r_priv, now=NOW + 3600 + 600)      # R 到
        except d.RecoveryClosed:
            print("5 到 R → RecoveryClosed（仍是 claimed，还能 confirm）")
        print("  confirm →", d.confirm(keeper, t1, now=NOW + 3600 + 601), "；再取 →", end=" ")
        try:
            d.take(keeper, t1, r_priv, now=NOW + 3600 + 602)
        except d.Taken:
            print("Taken（结清）")

        t2 = d.deposit(keeper, b"stale invite", r_pub, NOW + 10, "过期样例", now=NOW,
                       hard_until=NOW + 100)
        try:
            d.take(keeper, t2, r_priv, now=NOW + 11)
        except d.Expired as e:
            by = {m["ticket"]: m["state"] for m in d.list_deposits(keeper, now=NOW + 11)}
            print("6 过 T → Expired（%s）；状态 = %s" % (e.reason, by[t2]))

        t3 = d.deposit(keeper, b"refused invite", r_pub, NOW + 86400, "拒保样例", now=NOW,
                       hard_until=NOW + 90000)
        d.keeper_refuse(keeper, t3)
        try:
            d.take(keeper, t3, r_priv, now=NOW)
        except d.Refused:
            print("7 保管者拒保 → Refused")

        print("N2 LOCAL OK (one host, synthetic only)")


if __name__ == "__main__":
    main()
