# lab 0.2 · Windows 移植

来源：`lab/0.2/`（Linux 参考切片，原样归档）。行为不变，只改环境依赖。

## 改动

1. `fcntl.flock` → `msvcrt.locking`（`lock_exclusive()`；非 Windows 仍走 fcntl）。
2. `init` 不再调用 `openssl` 子进程，改用 `cryptography` 生成 EC P-256 自签证书：CN=inbox.invalid、SAN DNS:inbox.invalid、basicConstraints critical CA:FALSE，默认 7 天。
3. `init --days N`：有效期可调，默认 7。换钥/续期仍未设计。
4. PEM 读取显式 utf-8；子进程输出显式 utf-8。
5. `Ledger.__init__` 绑定校验失败时关闭 sqlite 连接。Windows 下未释放的句柄会挡住临时目录清理，原版在 Linux 上看不出来。

## 复跑

```bash
python check.py
```

与 `expected.txt` 相同的 12 行。本机：Windows 11 / Python 3.14.9 / websockets 15.0.1 / cryptography 50.0.2。

原版要求 Python 3.12 + websockets 16.0；这里按 websockets 15.0.1 跑通，`connect(..., proxy=None)` 在 15.0.1 已存在。
