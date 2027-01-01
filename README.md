# Conduit
潮涌

相关内容还在持续更新中，现阶段笔记在谷歌云盘内部更新；这里是代码与实施规格。

## 目录

- `lab/0.2/` — Linux 参考切片，原样归档（来自 Conduit-Inbox-Lab-0.2.zip）
- `lab/0.2-win/` — 同一实验的 Windows 移植（cryptography 生成证书、Windows 文件锁），12 项检查全过

## 跑一遍（Windows，Python 3.11+）

```bash
python -m pip install -r requirements.txt
cd lab/0.2-win
python check.py
```

应看到与 `expected.txt` 相同的 12 行。
