"""N2 演示：寄件人 S、保管者 K、收件人 R 永不同时在线（合成数据）。

python demo.py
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

        # R 事先把公钥给 S，并知道保管入口在哪（这里就是 keeper 目录）
        r_priv, r_pub = d.new_keypair()
        print("1 收件人 R 备好密钥对；保管目录已建")

        # S 留下邀请，之后下线
        t1 = d.deposit(keeper, b"review my CSV, page 3 only", r_pub,
                       NOW + 86400, "一次校样复核", now=NOW)
        print("2 S 放入邀请；ticket =", t1[:8] + "…")
        print("  保管者看到的：", [m for m in d.list_deposits(keeper, now=NOW)
                                  if m["ticket"] == t1][0] | {"ticket": t1[:8] + "…"})

        # R 后来取回
        got = d.take(keeper, t1, r_priv, now=NOW + 3600)
        print("3 R 取回：", got.decode())
        try:
            d.take(keeper, t1, r_priv, now=NOW + 3601)
        except d.Taken:
            print("4 再取一次 → Taken（一次性）")

        # 过期的
        t2 = d.deposit(keeper, b"stale invite", r_pub, NOW + 10, "过期样例", now=NOW)
        try:
            d.take(keeper, t2, r_priv, now=NOW + 11)
        except d.Expired:
            print("5 过期 → Expired；状态 =", d.list_deposits(keeper, now=NOW + 11)[1]["state"])

        # 保管者不干了
        t3 = d.deposit(keeper, b"refused invite", r_pub, NOW + 86400, "拒保样例", now=NOW)
        d.keeper_refuse(keeper, t3)
        try:
            d.take(keeper, t3, r_priv, now=NOW)
        except d.Refused:
            print("6 保管者拒保 → Refused")

        print("N2 LOCAL OK (one host, synthetic only)")


if __name__ == "__main__":
    main()
