"""N3 · 引用与大件（lab）——引用描述 + 固定版本拉取 + 撤权复核。

本机实验：只用 127.0.0.1 的本地 HTTP 服务与合成数据。
workdir/tmp/<sha>.part 是受限临时文件；workdir/objects/<sha> 是核验后的本地对象索引。
两个目录分开：没核验完的字节不许进对象目录。
"""
from __future__ import annotations

import hashlib
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path

MAX_SIZE = 8 << 20
CHUNK = 64 << 10
TIMEOUT = 10


class Refused(ValueError):
    """引用被拒：origin / 跳转 / 被拒 / 缺失 / 超限 / 摘要不符。"""


def origin(url):
    u = urllib.parse.urlsplit(url)
    if u.scheme not in ("http", "https") or not u.hostname:
        raise Refused("bad url")
    try:
        port = u.port
    except ValueError:                     # :bad 端口 -> 仍抛 Refused，不漏出裸 ValueError
        raise Refused("bad url") from None
    return (u.scheme, u.hostname.lower(), port or (443 if u.scheme == "https" else 80))


def redact(url):
    """带权限的东西不写进记录：去掉 userinfo 与查询串，只留 scheme/host[:port]/path。"""
    u = urllib.parse.urlsplit(url)
    host = u.hostname or ""
    if ":" in host and not host.startswith("["):
        host = "[%s]" % host
    try:
        port = u.port
    except ValueError:
        port = None
    netloc = host + (":%d" % port if port else "")
    return urllib.parse.urlunsplit((u.scheme, netloc, u.path, "", ""))


def make_reference(url, *, sha256, size, version=None):
    if (
        not isinstance(sha256, str)
        or len(sha256) != 64
        or any(c not in "0123456789abcdef" for c in sha256)
    ):
        raise Refused("sha256")
    if not isinstance(size, int) or isinstance(size, bool) or size < 0 or size > MAX_SIZE:
        raise Refused("size")
    origin(url)
    return {
        "kind": "reference",
        "url": url,
        "sha256": sha256,
        "size": size,
        "version": version or sha256,
    }


class _CheckedRedirect(urllib.request.HTTPRedirectHandler):
    def __init__(self, allowed):
        super().__init__()
        self.allowed = set(allowed)

    def redirect_request(self, req, fp, code, msg, headers, newurl):
        if origin(newurl) not in self.allowed:
            raise Refused("redirect off allowlist")
        return super().redirect_request(req, fp, code, msg, headers, newurl)


def fetch(ref, workdir, allowed, *, max_size=None, timeout=TIMEOUT):
    """按引用拉一份固定版本。返回 {state: present|stored|partial, ...} 或抛 Refused。"""
    max_size = MAX_SIZE if max_size is None else max_size
    workdir = Path(workdir)
    tmp_dir = workdir / "tmp"
    obj_dir = workdir / "objects"
    tmp_dir.mkdir(parents=True, exist_ok=True)
    obj_dir.mkdir(parents=True, exist_ok=True)

    sha, size = ref["sha256"], ref["size"]
    if size > max_size:
        raise Refused("too_big")
    if origin(ref["url"]) not in set(allowed):
        raise Refused("origin not allowed")

    final = obj_dir / sha
    if final.exists():
        data = final.read_bytes()
        if len(data) == size and hashlib.sha256(data).hexdigest() == sha:
            return {"state": "present", "sha256": sha, "bytes": size}
        # 损坏对象：移到隔离区，不留在 objects/ 让以后每次 fetch 都失败
        quarantine = workdir / "quarantine"
        quarantine.mkdir(parents=True, exist_ok=True)
        final.replace(quarantine / (sha + ".corrupt"))

    part = tmp_dir / (sha + ".part")
    start = part.stat().st_size if part.exists() else 0
    if start > size:
        part.unlink()
        start = 0

    headers = {"Range": "bytes=%d-" % start} if start else {}
    opener = urllib.request.build_opener(_CheckedRedirect(allowed))
    req = urllib.request.Request(ref["url"], headers=headers)
    try:
        resp = opener.open(req, timeout=timeout)
    except urllib.error.HTTPError as e:
        if e.code in (401, 403):
            raise Refused("denied %d" % e.code) from None
        if e.code in (404, 410):
            raise Refused("missing %d" % e.code) from None
        raise Refused("http %d" % e.code) from None
    except Refused:
        raise
    except OSError as e:
        raise Refused("unreachable: %s" % e) from None

    with resp:
        status = getattr(resp, "status", 200)
        if status == 200:
            start = 0
            mode = "wb"
        elif status == 206:
            cr = resp.headers.get("Content-Range", "")
            if not cr.startswith("bytes %d-" % start):
                raise Refused("bad content-range")
            mode = "ab"
        else:
            raise Refused("unexpected status %s" % status)

        got = start
        try:
            with open(part, mode) as f:
                while True:
                    chunk = resp.read(CHUNK)
                    if not chunk:
                        break
                    got += len(chunk)
                    if got > size or got > max_size:
                        f.close()
                        part.unlink(missing_ok=True)
                        raise Refused("too_big")
                    f.write(chunk)
        except Refused:
            raise
        except OSError:
            return {"state": "partial", "sha256": sha, "bytes": got}

    if got < size:
        return {"state": "partial", "sha256": sha, "bytes": got}
    if got > size:
        part.unlink(missing_ok=True)
        raise Refused("too_big")

    with open(part, "rb") as f:
        digest = hashlib.sha256(f.read()).hexdigest()
    if digest != sha:
        part.unlink(missing_ok=True)      # 同址换版：不拼接、不保留
        raise Refused("digest mismatch")
    part.replace(final)
    return {"state": "stored", "sha256": sha, "bytes": size}
