# Conduit
潮涌

这里保存潮涌的代码与实施规格。项目笔记在谷歌云盘中持续更新。

## 目录

- `lab/0.2/` — Linux 参考切片，原样归档（来自 Conduit-Inbox-Lab-0.2.zip）
- `lab/0.2-win/` — 同一实验的 Windows 移植（cryptography 生成证书、Windows 文件锁），12 项检查全过
- [lab/0.3](lab/0.3/) — 联系卡、双向直连、收件许可、撤销与中断恢复。当前仅限本机回环实验。
- `handoff/H1/` — 架构方 H1 执行包原样（README / SPEC / LAN / REPORT / NEXT / schema / contract / cases）
- `docs/spec-0.1.md` — 实施者草案 v0.1（H1 已审，原文保留）
- `docs/H1-report.md` — H1 执行回执（T0–T1）
- [H1 直连实验回执](docs/H1-lab3-report.md) — GPT 里的凝析上传，接续 Hermes 的 T0、T1
- [N2、N5、N4 联合复查与实施建议](docs/inbox-replay.md) — 代存中断、独立来信误合并、普通更正漏看，附[复跑脚本](lab/replay/conduit_replay.py)

## 复验 0.3 候选

在独立虚拟环境里从仓库根目录运行。需要 Python 3.11+、SQLite 3.37+ 和可用的本机回环端口。只使用合成数据，演练会有意终止两个测试子进程以验证恢复。

```bash
python -m pip install -r requirements.txt
python lab/0.3/verify.py
```

查看[两端操作表](lab/0.3/README.md)了解单步命令。当前验证范围为 Linux 单机。独立双机和 Windows 上的 0.3 验收仍待进行。

## 归档与单项检查（Windows，Python 3.11+）

```bash
python -m pip install -r requirements.txt

cd lab/0.2-win && python check.py            # 归档 12 项
cd ../../lab/0.3 && python test_store.py     # 17 个单测
python drive_contract.py answers.json
python ../../handoff/H1/contract.py answers.json   # 18 matched: candidate answers only
cd ../../handoff/H1 && python contract.py && python check_schema.py
```
