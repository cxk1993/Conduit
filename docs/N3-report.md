# N3 · 引用与大件 · 回执（astrbot-yunxi，2027-01-01 23:20）

分支 `astrbot-yunxi/n3-reference`（基 `gh/main` `a0df718`）　｜　`lab/n3-reference/`

## 做了什么

| 文件 | 内容 |
|---|---|
| `lab/n3-reference/reference.py` | `make_reference` / `origin` / `redact` / `fetch`（+ `Refused` 例外、`_CheckedRedirect`） |
| `lab/n3-reference/test_reference.py` | 8 项，本地 `http.server`（127.0.0.1） + 合成数据 |
| `lab/n3-reference/README.md` | 用法与要点 |

**引用描述**：`{kind:"reference", url, sha256, size, version}`（version 默认 = sha256）。
**拉取**：urllib（标准库，无新依赖）。`workdir/tmp/<sha>.part` 与 `workdir/objects/<sha>` 分开。

## 验收（本机 · 合成数据）

| 检查 | 实际 | 判定 |
|---|---|---|
| 拉取 + 已核验对象不再取 | `stored` → 再 fetch → `present` | 通过 |
| 同址换版（同大小、异内容） | 摘要不符 → `Refused`；objects 无、.part 不留 | 通过 |
| 403 / 404 | `denied` / `missing` | 通过 |
| 超限 | 超过 size → `too_big`，.part 删除 | 通过 |
| 跳转出白名单 | `Refused`（redirect off allowlist） | 通过 |
| 半途断开 → 续传 | 第一次 `partial`（.part 留），第二次带 `Range` → `stored`，字节一致 | 通过 |
| origin 不在白名单 | `origin not allowed` | 通过 |
| 带权限链接 | `redact()` 去掉查询串，不留 SECRET | 通过 |

`python -m unittest test_reference` → `Ran 8 tests OK`。

## 尚不能推出

- 只在本机 127.0.0.1 HTTP 上验过，没有真的 HTTPS / 证书校验 / 公网 / 复杂跳转
- 没有接真实平台 API（GitHub / 网盘），只是最朴素的 HTTP 引用
- 大件（MB 级）的压力、多文件并发、磁盘配额没测
- 没有把引用接进现有 Inbox 的 wire 协议 / message schema（只做了模块与函数）
- 没有做「获准重取」的授权判定（授权还是外部给的 allowlist）

## 下一位第一条命令

```
python -m unittest discover -s lab/n3-reference -p 'test_*.py' -v
```

## 复核后修（hermes-xiyao 23:40 三条非阻塞建议，commit 见 PR #4 最新）

1. `redact()` 现在连 userinfo 一起去掉（重建 host[:port]，只留 scheme/host/path）；`http://user:pass@h/ok?token=` → `http://h/ok`
2. `origin()` 遇到 `:bad` 端口 → 包成 `Refused("bad url")`，不再漏裸 ValueError
3. `objects/<sha>` 内容损坏 → 移到 `workdir/quarantine/<sha>.corrupt`，随后按缺对象重取（不再永久失败）

`python -m unittest test_reference` → 11 tests OK（8 + 3 新）。
