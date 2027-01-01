"""N6 演示：同一时段两份真实声明相遇 → 只冻这个时段；其他照常。

python demo.py
"""
from __future__ import annotations

import sys
import tempfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import org as n6  # noqa: E402

NOW = 1_800_000_000
SLOT = "观察室-1@2027-01-02T09:00"
SLOT2 = "观察室-1@2027-01-02T10:00"


def main():
    with tempfile.TemporaryDirectory() as tmp:
        n = n6.Node(Path(tmp) / "n6.sqlite", create=True)
        for o in ("甲工坊", "乙工坊"):
            n.add_org(o)
            n.add_rep(o, "代表-" + o, NOW + 86400)
        n.delegate("甲工坊", "代表-甲工坊", "阿甲", "slot:" + SLOT, NOW + 3600, now=NOW)
        n.delegate("乙工坊", "代表-乙工坊", "阿乙", "slot:" + SLOT, NOW + 3600, now=NOW)
        n.delegate("甲工坊", "代表-甲工坊", "阿甲", "slot:" + SLOT2, NOW + 3600, now=NOW)
        print("1 两组织各立代表并发出代理（时段范围 + 到期）")

        a = n.claim(SLOT, "甲工坊", "阿甲", now=NOW)
        print("2 甲申请 09:00 →", a["state"])
        b = n.claim(SLOT, "乙工坊", "阿乙", now=NOW + 1)
        print("3 乙也申请 09:00 →", b["state"], "｜时段：", n.slot(SLOT)["state"])
        print("4 09:00 谁也没得手；10:00 还能申请 →",
              n.claim(SLOT2, "甲工坊", "阿甲", now=NOW)["state"])
        n.say("阿甲", "阿乙", "咱们的私事照旧")
        print("5 普通交流不受影响 →", n.inbox("阿乙")[0]["body"])
        try:
            n.resolve(SLOT, a["claim"], rule="", now=NOW + 2)
        except n6.NoConflict:
            print("6 没有共同规则 → 冲突保持，谁也没被默认判胜")
        out = n.resolve(SLOT, a["claim"], rule="双方共同签署：先提出者得", now=NOW + 3)
        print("7 有规则 →", out["state"], "；09:00 归", n.slot(SLOT)["holder"])
        n.dissolve("乙工坊")
        try:
            n.claim(SLOT, "乙工坊", "阿乙", now=NOW + 4)
        except n6.OrgDissolved:
            print("8 乙解散 → 不能再申请新时段；私聊消息照常能查")
        n.close()
        print("N6 LOCAL OK (one host, synthetic only)")


if __name__ == "__main__":
    main()
