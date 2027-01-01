# N3 · 引用与大件（lab）

把「引用」当一等公民：一封信里可以只放一个**引用描述**（url + 固定版本的 sha256 + size），
收件方自己决定要不要拉、能不能拉。拉的时候：只认可登记的 origin，按固定版本核对摘要，大件可以断点续传。

- `reference.py` —— 引用描述 + 固定版本拉取（本机 HTTP 服务、合成数据）
- `test_reference.py` —— 8 项测试

## 跑

```bash
cd lab/n3-reference
python -m unittest test_reference -v
```

只用标准库（urllib），不需要新依赖。

## 要点

- **临时区 / 对象区分开**：`workdir/tmp/<sha>.part` 是没核验完的字节；`workdir/objects/<sha>` 是核验过的对象。
- **固定版本**：引用里 sha256 + size 都钉死；同址换版（内容变了）→ 摘要不符 → 拒收、不留 .part。
- **origin 白名单**：请求的 origin 不在名单 → 拒；跳转目标不在名单 → 拒（`_CheckedRedirect`）。
- **断点续传**：半途断开 → `partial`（.part 留着）；再次 `fetch` 带 `Range:` 续，收完仍要核摘要。
- **受限**：读到的字节超过 size / max_size → 删 .part 抛 `too_big`。
- **带权限链接**：`redact(url)` 去掉查询串，令牌不进记录。
- **被拒/缺失**：401/403 → `denied`；404/410 → `missing`。
