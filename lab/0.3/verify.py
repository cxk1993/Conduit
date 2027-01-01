"""One command to run the independent candidate against H1."""

import re
import sqlite3
import sys
import tempfile
from importlib.metadata import version
from pathlib import Path
import subprocess

HERE = Path(__file__).resolve().parent
SPEC = HERE.parents[1] / "handoff" / "H1"


def run(*args):
    subprocess.run(
        [sys.executable, "-B", "-X", "utf8", "-u", *map(str, args)],
        cwd=HERE,
        check=True,
        timeout=240,
    )


def main():
    print(
        "Python", sys.version.split()[0], "SQLite", sqlite3.sqlite_version, flush=True
    )
    if sys.version_info < (3, 11) or sqlite3.sqlite_version_info < (3, 37):
        raise SystemExit("Requires Python 3.11+ and SQLite 3.37+")
    for package, minimum in (("cryptography", (50, 0, 2)), ("websockets", (15, 0, 1))):
        v = version(package)
        print(package, v, flush=True)
        if (
            not re.fullmatch(r"\d+(\.\d+)*", v)
            or tuple(map(int, v.split("."))) + (0, 0) < minimum
        ):
            raise SystemExit("Install stable versions from requirements.txt")
    if (HERE / "schema.sql").read_bytes().replace(b"\r\n", b"\n") != (
        SPEC / "schema.sql"
    ).read_bytes().replace(b"\r\n", b"\n"):
        raise SystemExit("schema differs from H1")
    run(SPEC / "check_schema.py")
    run("-m", "unittest", "discover", "-v", "-p", "test_*.py")
    with tempfile.TemporaryDirectory() as work:
        result = Path(work) / "actual.json"
        run("drive_contract.py", result)
        run(SPEC / "contract.py", result)
    run("demo.py")
    print("LAB3 LOCAL OK (one host, loopback only)")


if __name__ == "__main__":
    main()
