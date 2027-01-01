# 潮涌 · 两个节点的交流实验 0.2

2027-01-01　｜　供复核总架构用的 Linux 参考切片。只用合成材料。无线上服务，无模型，无注册。不要对公网开放。

## 五分钟复跑

在已装 Python 3.12、OpenSSL 命令行的 Linux 环境解压。若当前解释器已有 websockets 16.0，直接执行第三步。否则先在自己的测试环境准备依赖。初装依赖需要包源或离线包，运行实验不联系包源。

```bash
python3 -m venv .venv
.venv/bin/python -m pip install -r requirements.txt
.venv/bin/python check.py
```

使用已有解释器时运行 python3 check.py。应看到和 expected.txt 相同的 12 行。不要禁用断言。check.py 会在临时目录中生成两份测试凭据，启动本机进程，故意结束其中一个，再恢复、对账并自动清理。测试内的故障开关只存在于测试驱动，不向网络暴露。建议解压到个人私有、非同步目录。

## 自己跑一次

以下命令假设当前 python3 已能导入依赖，所有路径都在解压目录下。先在同一台测试机的两个终端跑，A 和 B 属于不同的本地状态目录。不要覆盖已有目录。

```bash
python3 inbox.py A init
python3 inbox.py B init
```

各自输出的是公有证书 DER 的 SHA-256 指纹。把对方公开的 public.pem 交到本方，另经可信途径核对指纹。替换下方大写占位符。只交换公有材料。不要把 key.pem、数据库、目录或整套设备备份发给别人。

```bash
python3 inbox.py A pair B/public.pem B_FINGERPRINT
python3 inbox.py B pair A/public.pem A_FINGERPRINT
python3 inbox.py A text 'Please review the CSV.'
```

记下刚才输出的 id。终端 B 先执行第一行，终端 A 在 25 秒内执行第二行。先把占位符换成对应 UUID。每次连接处理一轮后结束。

```bash
python3 inbox.py B listen 127.0.0.1 18443
python3 inbox.py A connect 127.0.0.1 18443 --send MESSAGE_ID
python3 inbox.py B show
```

再交一份小件。实验只允许预先核准完整邀请。本例把 offer.json 当作当面交换的小纸条，不替接收者判断是否愿意。先查看这份小纸条，确认本次关系、版本、大小与摘要。请保留原始 UTF-8 字节，不要通过美化 JSON 改变字段顺序。

```bash
python3 inbox.py A file sample.csv --reply-to MESSAGE_ID > offer.json
cat offer.json
python3 inbox.py B allow offer.json
```

再在 A 端监听，在 B 端连接。把 FILE_ID 换成 offer.json 中的 id。随后查看本地记录并手工导出。导出目录由本地选择，只允许新建 .bin，不使用来件指定的名称。

```bash
python3 inbox.py A listen 127.0.0.1 18443 --send FILE_ID
python3 inbox.py B connect 127.0.0.1 18443
python3 inbox.py B show
python3 inbox.py B export FILE_ID checked.bin
cmp sample.csv checked.bin
python3 inbox.py A log
```

可以让两端各准备一件，各自给对方的邀请放行，然后在 listen 和 connect 两边都带 --send。接收者可用 python3 inbox.py B revoke FILE_ID 删除未消费的接收许可。拒收结果终止该次尝试，改约后重新生成邀请。结果 unknown 时，检查范围和依据后可手动沿用原编号重新尝试。不要把这条规则推广到付款、发布或执行。

## 双机验收准备

两台测试机各建自己的目录，分别把对端的公开证书放在本机已知位置。用它代替上面的 B/public.pem 或 A/public.pem。仅在获准、隔离的私有 IPv4 测试网使用。把两个 127.0.0.1 换成监听端实际局域网地址，客户端指向同一地址。不要用全接口监听。私有地址也可能走 VPN 或隧道，仅凭地址不能证明流量留在现场。先从系统层确认网络范围、实际路由和本机入站策略。两端应有合理本地时间用于证书校验。

测试时分别记录首次交换和恢复时的真实外联、监听地址、是否用到公共服务、谁保存材料，以及拒收/换路的结果。再撤掉公网、交换监听方向、停掉一个角色重新接入。此包仅完成单机回环测试，未完成双机验收。

## 怎样读程序

- inbox.py 的 Ledger 负责每段关系的本地记录。控制消息保留原字节，数据库同时保存小件和本地状态。show 仅显示元数据与文字，log 查看尝试，export 另行触发。
- exchange 维护收发两个方向，各自最多一件。end 只结束本方新提议，不妨碍回应对方。收到 accept 才发送二进制。接收端在事务里再核准一次。stored 只指指定端声明保存。
- run 负责直接会话，使用 TLS 1.3、预配公有证书、WebSocket 子协议 conduit-inbox-lab2。禁用自动代理、压缩与服务端会话票据。与旧实验协议分开，不做静默降级。
- check.py 前六项和第十、十一项使用真实回环连接。其余检验本地记录与输入。第 04 项在接收决定形成后、发出 accept 之前插入撤回，故意暴露这个时间窗口。第 05 项模拟进程退出，未模拟整机断电。
- expected.txt 是一次运行的标准输出，sample.csv 是合成数据。本包不含用户文件、凭据、数据库或第三方安装包。

## 适用边界

每个状态目录只绑定一段关系和一张对端证书。证书仅七天，私钥与本地数据未加密，依赖操作系统账户隔离。状态目录中的进程锁仅约束本实验命令行的网络操作。默认允许已配对者送来有限文字，文件需逐件许可。对端可以谎称已保存，且已经收到的字节不能保证远程抹去。没有一键安装、自动发现、完整邀请界面、生产换钥、撤回传播、端到端代存、跨网穿透、沙箱、长期配额、自动重试或完整双看板。输入大小限制也不能代替完整的拒绝服务防护。本实验仅供合成数据联调。
