"""Read-only checkout bridge for the archived lab. Set CONDUIT_REPO to its root."""
import argparse
import hashlib
import importlib.metadata
import os
from pathlib import Path
import platform
import re
import subprocess
import sys
import tempfile

FILES = {
    "inbox.py": "75efbc8a87090f3e0d8adc5c17612806285e7d982b3abb69ea95afa55983b417",
    "check.py": "4cd219169204ce8378a030a7f8b2e189c278b4fd347d47ef8ff1e6823748ec5b",
    "expected.txt": "0b9efa1a5f7639ae4fcca1a4e72f18486a60f0e45ef586e05e29bfb2da295dde",
    "sample.csv": "bab8cbae08abefcbec14b38be8bb92ecb71df392ad571a0973e8ffc5faa3fabb",
}


def require(ok, why):
    if not ok:
        raise SystemExit(why)


def prepare(dest):
    require("CONDUIT_REPO" in os.environ, "Set CONDUIT_REPO to a Conduit checkout.")
    src = Path(os.environ["CONDUIT_REPO"]) / "lab" / "0.2-win"
    for name, sha in FILES.items():
        data = (src / name).read_bytes().replace(b"\r\n", b"\n")
        require(hashlib.sha256(data).hexdigest() == sha, "Baseline mismatch: " + name)
        (dest / name).write_bytes(data)
    require(sys.version_info >= (3, 11), "Needs Python 3.11+")
    print(platform.system(), platform.python_version(), file=sys.stderr)
    matched = True
    for name, minimum in [("websockets", (15, 0, 1)), ("cryptography", (50, 0, 2))]:
        v = importlib.metadata.version(name)
        print(name, v, file=sys.stderr)
        if not re.fullmatch(r"[0-9]+(?:\.[0-9]+){1,2}", v) or tuple(map(int, v.split("."))) < minimum:
            matched = False
    if not matched:
        print("ENV-MISMATCH: diagnostic run only; not a qualifying repo result", file=sys.stderr)
    return matched


def run(tmp, *args):
    return subprocess.check_output(
        [sys.executable, "-X", "utf8", "-B", str(tmp / "inbox.py"), *args],
        cwd=tmp, timeout=40, encoding="utf-8"
    )


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("args", nargs=argparse.REMAINDER,
                        help="check | NODE init/pair/text/offer/allow/listen/connect/show/log/export/revoke ...")
    args = parser.parse_args().args
    require(args, "Use: python lab.py check")
    with tempfile.TemporaryDirectory() as td:
        tmp = Path(td)
        matched = prepare(tmp)
        if args == ["check"]:
            result = subprocess.check_output(
                [sys.executable,"-X","utf8","-B","check.py"],cwd=tmp,timeout=150,
                encoding="utf-8",env={**os.environ,"PYTHONUTF8":"1"})
            print(result, end="")
            require(result.splitlines()==(tmp/"expected.txt").read_text(encoding="utf-8").splitlines(),
                    "FAIL: output differs from expected.txt")
            require(matched, "12 matched; ENV-MISMATCH. Install the pinned dependencies for qualification.")
            print("BASELINE OK: 12 matched (local processes only)")
            return
        require(len(args)>=2,"Use NODE and action")
        node, act, *rest = args
        require(act in ("init","pair","text","offer","allow","revoke","listen","connect","show","log","export"),
                "Unknown action")
        root = str(Path(node).absolute())
        if act == "offer":
            require(len(rest)==1, "Use: NODE offer NEW.json (fixed synthetic CSV only)")
            out = Path(rest[0])
            require(out.suffix == ".json" and not out.exists(), "Choose a new .json path")
            offer = run(tmp,root,"file",str(tmp/"sample.csv")).rstrip("\r\n")
            with out.open("xb") as f:
                f.write(offer.encode("utf-8"))
            print(offer)
            return
        if act in ("allow","pair","export"):
            index = 1 if act=="export" else 0
            require(len(rest)>index, "missing path")
            rest[index]=str(Path(rest[index]).absolute())
        require(matched or act not in ("listen","connect") or
                (rest and rest[0]=="127.0.0.1"), "ENV-MISMATCH: use loopback only")
        code = subprocess.call(
            [sys.executable,"-X","utf8","-B",str(tmp/"inbox.py"),root,act,*rest],cwd=tmp,
            timeout=40,env={**os.environ,"PYTHONUTF8":"1"})
        raise SystemExit(code)


if __name__ == "__main__":
    os.umask(0o077)
    main()
