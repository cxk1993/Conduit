# A2 × lab/0.3 · 一个文件的最小互通验收（照 Dot 12:04 验收单逐项）
# 跑法： python -B -X utf8 lab/impl2/accept_file.py
import sys, json, asyncio, subprocess, time, hashlib, tempfile
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
import interop as I
import session

SAMPLE = b"abc"
SHA = "ba7816bf8f01cfea414140de5dae2223b00361a396177a9cb410ff61f20015ad"
SAMPLE2 = b"xyz"
SHA2 = hashlib.sha256(SAMPLE2).hexdigest()


def _serve_offer(tmp, pb, tag):
    ready = Path(tmp) / f"ready-{tag}.txt"
    srv = subprocess.Popen([sys.executable, "-B", "-u", "-X", "utf8", str(HERE / "interop.py"),
                            "serve_offer", str(tmp), str(pb), str(ready)],
                           stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True, encoding="utf-8")
    t0 = time.time()
    while time.time() - t0 < 10 and not ready.exists():
        time.sleep(0.1)
    return srv


def _lab_listen(L, rel_lab, pa):
    srv = subprocess.Popen([*I.PY, str(I.LAB), "--root", str(L), "listen", rel_lab, str(pa)],
                           stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True, encoding="utf-8")
    t0 = time.time()
    while time.time() - t0 < 10:
        line = srv.stderr.readline()
        if not line or line.startswith("listening"):
            break
    return srv


def lab_to_a2():
    tmp = tempfile.mkdtemp(prefix="accept-l2a-")
    pa, pb = I.free_port(), I.free_port()
    L, node, rel_lab, rel_impl, cl, ci = I.setup(tmp, pa, pb)
    payload = Path(tmp) / "sample.bin"
    payload.write_bytes(SAMPLE)
    f = I.lab(L, "file", rel_lab, str(payload))
    mid = f["item_id"]
    rec = {"方向": "lab/0.3 → A2", "id": mid, "rev": "r1", "sample_sha": SHA}

    srv = _serve_offer(tmp, pb, "a")
    out = I.lab(L, "connect", rel_lab, pb, "--send", mid)
    got = json.loads(srv.communicate(timeout=25)[0] or "{}")
    row = node.db.execute("SELECT state, bytes IS NULL AS nullbytes FROM item WHERE rel=? AND side='in' AND id=?",
                          (rel_impl, mid)).fetchone()
    rec["1_邀请"] = {"lab_says": out["state"], "impl_got": got.get("got"),
                     "impl_state": row["state"], "bytes_null": bool(row["nullbytes"])}

    session.approve_offer(node, rel_impl, mid)
    row = node.db.execute("SELECT state, bytes IS NULL AS nullbytes FROM item WHERE rel=? AND side='in' AND id=?",
                          (rel_impl, mid)).fetchone()
    rec["2_批准"] = {"impl_state": row["state"], "bytes_null": bool(row["nullbytes"])}

    srv = _serve_offer(tmp, pb, "b")
    out2 = I.lab(L, "connect", rel_lab, pb, "--retry", "--send", mid)
    got2 = json.loads(srv.communicate(timeout=25)[0] or "{}")
    row = node.db.execute("SELECT state, bytes FROM item WHERE rel=? AND side='in' AND id=?",
                          (rel_impl, mid)).fetchone()
    body = bytes(row["bytes"])
    rec["3_重提后"] = {"lab_says": out2["state"], "impl_got": got2.get("got"), "impl_state": row["state"]}

    rec["4_独立核对"] = {"len": len(body), "sha256": hashlib.sha256(body).hexdigest(),
                     "equals_sample": body == SAMPLE, "sha_ok": hashlib.sha256(body).hexdigest() == SHA}
    items = I.lab(L, "list", rel_lab)["items"]
    rec["lab_out"] = [i for i in items if i.get("id") == mid]
    return rec


def a2_to_lab():
    tmp = tempfile.mkdtemp(prefix="accept-a2l-")
    pa, pb = I.free_port(), I.free_port()
    L, node, rel_lab, rel_impl, cl, ci = I.setup(tmp, pa, pb)   # 新关系
    rec = {"方向": "A2 → lab/0.3", "sample_sha": SHA2}

    srv = _lab_listen(L, rel_lab, pa)
    out = asyncio.run(session.send_offer(node, ci["own"], rel_impl, "127.0.0.1", pa, SAMPLE2))
    srv.wait(timeout=20); srv.communicate()
    mid = out["id"]
    rec["id"] = mid
    rec["1_邀请"] = {"impl_says": out["state"], "lab_state": [i["state"] for i in I.lab(L, "list", rel_lab)["items"] if i.get("id") == mid]}

    ap = I.lab(L, "approve", rel_lab, mid, I.PURPOSE)
    rec["2_批准"] = {"lab_approve": ap.get("state")}

    srv = _lab_listen(L, rel_lab, pa)
    out2 = asyncio.run(session.send_offer(node, ci["own"], rel_impl, "127.0.0.1", pa, mid=mid))
    srv.wait(timeout=20); srv.communicate()
    rec["3_重提后"] = {"impl_says": out2["state"]}

    dest = Path(tmp) / "out.bin"
    I.lab(L, "export", rel_lab, mid, str(dest))
    body = dest.read_bytes() if dest.exists() else b""
    rec["4_独立核对"] = {"len": len(body), "sha256": hashlib.sha256(body).hexdigest(),
                     "equals_sample": body == SAMPLE2, "sha_ok": hashlib.sha256(body).hexdigest() == SHA2}
    return rec


if __name__ == "__main__":
    print(json.dumps({"lab→A2": lab_to_a2(), "A2→lab": a2_to_lab()}, ensure_ascii=False, indent=1))
