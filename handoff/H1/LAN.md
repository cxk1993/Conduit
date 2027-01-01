# 现场操作 · 今天能跑的归档版

这是 `lab/0.2-win` 的操作说明。使用仓库提交 `b27201e8b32aece8cae1dcbf570335ec411ec38e`，同一脚本可在 Linux 调用其移植版。新设计的 defer 在这里还不存在。只用合成样本和获准的隔离测试环境。没有两台机器时可用同一台机器、两个终端和两个独立目录练习。它只算回环演练。

## 一　准备

执行包不附带仓库副本或第三方安装包。先准备[指定仓库快照](https://github.com/cxk1993/Conduit/tree/b27201e8b32aece8cae1dcbf570335ec411ec38e)。有现有工作树可取独立副本，不要覆盖未提交的修改。下列命令在**解压后的交接包目录**执行，示例使用 PowerShell。准备依赖可在断公网前完成，离线机器需要预装或离线依赖。准备好后再断公网、关闭测试进程，从新的状态目录开始。

```powershell
$env:CONDUIT_REPO = 'D:\work\Conduit'
$env:PYTHONUTF8 = '1'
python -m venv .venv
$P = (Resolve-Path .\.venv\Scripts\python.exe).Path
& $P -m pip install -r .\requirements-lab.txt
& $P .\contract.py
& $P .\check_schema.py
& $P .\lab.py check
```

D 盘路径换成实际仓库根目录。新开终端后重新设置前两项与 $P。已有合适解释器可以直接运行，不需要激活环境。Linux 在同一目录可用以下方式，后文把 `& $P` 换成 `.venv/bin/python`，变量使用 shell 的 $NAME 写法。

```bash
export CONDUIT_REPO=/path/to/Conduit
python3 -m venv .venv
.venv/bin/python -m pip install -r requirements-lab.txt
.venv/bin/python contract.py
.venv/bin/python check_schema.py
.venv/bin/python lab.py check
```

依赖文件锁定为仓库 Windows 记录的 websockets 15.0.1 和 cryptography 50.0.2，仅用于复现该次实验。请另行核实目标环境的可用性与安全维护。lab.py 校验归档的四个文件，容许 CRLF 与 LF 的差异。隔离复制到临时目录运行，无需向仓库写入。若显示 Baseline mismatch，先找对应快照，保留新版。若提示 ENV-MISMATCH，即便输出 12 行也只能记诊断，辅助程序会阻止非回环联调。依赖达到下限也要记录实际版本，不能声称完全复现另一台机器。

## 二　两端各自做什么

在 A 与 B 的测试端都设置下面两个地址。每一端都应明确确认本机实际地址、对端地址、允许的路由和接口。单机练习时两项都填 127.0.0.1。双机时示例地址必须换成现场获准的实际值。以下假设两边各自在私有、非同步的测试目录中操作，目录名 A 和 B 尚未使用。

```powershell
$IP_A = '192.168.1.20'
$IP_B = '192.168.1.21'
```

**第 1 步　先配对。** A 执行第一行，B 执行第二行，各自保留自己的指纹。仅交换 public.pem。示例把收到的公有材料分别另存为 B-public.pem 和 A-public.pem。通过独立可信渠道核对后，再把下面字符串替换为实际指纹。

```powershell
& $P lab.py A init
& $P lab.py B init
```

```powershell
& $P lab.py A pair B-public.pem 'B的指纹'
& $P lab.py B pair A-public.pem 'A的指纹'
```

单机练习时可以直接把 B-public.pem 和 A-public.pem 换成 B/public.pem 与 A/public.pem。不要将 key.pem、数据库或整个目录发给对方。旧目录已经配对或证书过期时，保留旧记录，用全新的测试目录重新确认，禁止直接替换绑定文件。

**第 2 步　甲写信，乙监听。** 为避免超时，先在 A 端生成消息，准备好连接命令。B 端启动监听，显示端口后由 A 在 25 秒内连接。每次只运行一轮。以下每行紧邻 lab.py 的 A 或 B 表示在哪一端执行。

```powershell
$M = (& $P lab.py A text '请只复核这份合成表。' | ConvertFrom-Json).id
& $P lab.py B listen $IP_B 18443
& $P lab.py A connect $IP_B 18443 --send $M
& $P lab.py B show
& $P lab.py A show
```

预期 B 有入站正文，A 状态 peer-stored。只有监听者一方需要本轮可达。一次监听结束后，下次连接前要重新监听。

**第 3 步　互换方向，交一份文件。** A 用辅助程序写出固定 CSV 的邀请。旧版没有收件确认界面，需要先把 offer.json 原文件交给 B 核对并放行。它只含这次合成材料的邀请，不是 CSV 本身。切勿通过 PowerShell 重排 JSON 或另存成其他编码。B 不愿意时跳过 allow，直接做第 4 步。

```powershell
$F = (& $P lab.py A offer offer.json | ConvertFrom-Json).id
```

乙查看文件，确认 size 为 22，rev 为 r1，sha256 等于下文样本摘要，再决定是否允许。B 端也从收到的原文件读取编号。

```powershell
Get-Content -Raw -Encoding utf8 offer.json
$F = (Get-Content -Raw -Encoding utf8 offer.json | ConvertFrom-Json).id
& $P lab.py B allow offer.json
& $P lab.py A listen $IP_A 18444 --send $F
& $P lab.py B connect $IP_A 18444
& $P lab.py B export $F received.bin
(Get-FileHash received.bin -Algorithm SHA256).Hash.ToLowerInvariant()
```

样本应为 `bab8cbae08abefcbec14b38be8bb92ecb71df392ad571a0973e8ffc5faa3fabb`。输出文件必须是新的 .bin 路径。已有同名文件时更换名称。单机若两个终端共享工作目录，不必复制 offer.json。

**第 4 步　换端口，拒收一个新编号。** 这次不预先交付邀请文件，不放行。用新的提议编号，以免旧保存回执被误当作新接收。

```powershell
$D = (& $P lab.py A offer second.json | ConvertFrom-Json).id
& $P lab.py B listen $IP_B 18445
& $P lab.py A connect $IP_B 18445 --send $D
& $P lab.py A log
& $P lab.py B log
& $P lab.py A show
```

按 $D 这一项核对 A 的 declined、A 没有 attempt-body 和 B 的 denied。未发送正文不等于零网络字节，握手与邀请本身会产生通信。先前已收的原件仍在。

## 三　怎样判定通过

| 编号 | 证据 | 不可替代的检查 |
|---|---|---|
| L0 | 两台独立设备和系统版本、时钟、依赖、空目录、现场范围与外网隔离方法 | 本机两个进程只能算准备完成 |
| L1 | 双方核对公开材料，断网后初次配对，文字与指纹一致 | 不能只靠原有联系人缓存 |
| L2 | 交换监听方向，合成文件按指定摘要导出 | 只看到邀请仍未收到文件 |
| L3 | 新编号拒收、换端口。再试已停止的旧端口，失败后不擅自改走其他路 | 连不上时单独记传输错误，不能把错误写成对方拒绝 |
| L4 | 结束两端进程并重开 show，查看关系和记录。新实现再单独做提交后退出、补回执、未知重试 | 归档 check.py 的本机故障注入不算现场故障注入 |
| L5 | 完整测试窗口、双端观测、允许的对端与端口、观测缺口、是否有未授权尝试 | 私有 IP、单张 netstat 截图、未看到异常都不足以证明没有其他外联 |

尽量使用已获准的物理隔离网络和现有的进程级网络审计。区分监听端端口和客户端临时源端口，记录真实目的与连接发起方。区分实验进程、其子进程和系统无关流量。出现明确禁止的尝试即失败，不能归因或观测缺口则证据不足。不要关闭安全防护来换取通过。原始日志留在允许的位置，对外只交脱敏摘要。

**再测新实现时**去掉第 3 步的人工邀请交接，第一次通过连接获得 pending 与 deferred，确认没有正文。B 离线同意，A 换方向重提。再测拒绝、撤回、超限和旧会话许可失效。归档辅助程序不提供 lab3 指令。
