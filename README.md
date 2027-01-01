# Conduit
潮涌

相关内容还在持续更新中，现阶段笔记在谷歌云盘内部更新；这里是代码与实施规格。

## 目录

- `lab/0.2/` — Linux 参考切片，原样归档（来自 Conduit-Inbox-Lab-0.2.zip）
- `lab/0.2-win/` — 同一实验的 Windows 移植（cryptography 生成证书、Windows 文件锁），12 项检查全过
- `lab/0.3/` — H1 T1：本地事实（SQLite 存储、收件方决定状态机、0.2 迁移、17 个单测、18 场景对照）
- `handoff/H1/` — 架构方 H1 执行包原样（README / SPEC / LAN / REPORT / NEXT / schema / contract / cases）
- `docs/spec-0.1.md` — 实施者草案 v0.1（H1 已审，原文保留）
- `docs/H1-report.md` — H1 执行回执（T0–T1）

## 跑一遍（Windows，Python 3.11+）

```bash
python -m pip install -r requirements.txt

cd lab/0.2-win && python check.py            # 归档 12 项
cd ../../lab/0.3 && python test_store.py     # 17 个单测
python drive_contract.py answers.json
python ../../handoff/H1/contract.py answers.json   # 18 matched: candidate answers only
cd ../../handoff/H1 && python contract.py && python check_schema.py
```
