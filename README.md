# proxy-dl

**在不稳定网络下，把文件可靠地拉下来。**

一个纯标准库的 Python 命令行下载器。针对三类真实痛点设计：

- 🐢 直连被墙、必须走本地代理，且代理时快时慢
- 🔌 下到一半断线，重来又要从头
- 💾 大文件（ISO、镜像）下完发现损坏，却不知道坏在哪、只能整个重下

`proxy-dl` 用**分段并行 + 断点续传 + HTTP Range 逐段校验修复**解决这些问题的组合拳。

## 特性

- ✅ **显式代理** — `--proxy http://127.0.0.1:8080`，也自动读取 `HTTP_PROXY` / `HTTPS_PROXY` 环境变量
- ✅ **分段并行** — 默认 6 段并发，烂代理下单段超时不再拖垮整个下载
- ✅ **断点续传** — 每段完成即落盘，中断后重跑自动跳过已完成段
- ✅ **逐段校验修复** — `verify --repair` 逐段和远端比对，只重写损坏的那几段（ISO 坏块克星）
- ✅ **SHA-256 校验** — 下载后或校验时验哈希
- ✅ **指数退避重试** — 网络抖动自动重试，不会一次失败就放弃
- ✅ **零依赖** — 只用 Python 标准库，Python 3.8+，Windows / Linux / macOS 通吃

## 安装

```bash
# 直接下载单文件即可，无需安装依赖
curl -O https://raw.githubusercontent.com/WUBAT964/proxy-dl/main/proxydl.py
python proxydl.py --help

# 或者克隆仓库
git clone https://github.com/WUBAT964/proxy-dl.git
cd proxy-dl
python proxydl.py --help
```

## 用法

### 下载（最常用）

```bash
# 走本地代理下载大文件
python proxydl.py download https://example.com/big.iso -o big.iso \
    --proxy http://127.0.0.1:8080

# 带 SHA-256 校验，下完自动核对
python proxydl.py download https://example.com/big.iso -o big.iso \
    --proxy http://127.0.0.1:8080 \
    --sha256 9f86d081884c7d659a2feaa0c55ad015a3bf4f1b2b0b822cd15d6c15b0f00a08

# 调低并发 / 调小分段（代理很脆弱时）
python proxydl.py download https://example.com/big.iso -o big.iso \
    --workers 3 --chunk 4m --retries 8 --timeout 90
```

中断后（Ctrl+C 或掉线）**直接重跑同一条命令**，会自动读 `.proxydl.json` 续传。想从头下加 `--no-resume`。

### 查看远端文件信息

```bash
python proxydl.py info https://example.com/big.iso --proxy http://127.0.0.1:8080
# URL / Size / Range support / ETag / Last-Modified
```

### 逐段校验与修复（核心亮点）

```bash
# 只检查，输出损坏段数量
python proxydl.py verify https://example.com/big.iso big.iso --proxy http://127.0.0.1:8080

# 检查并修复：只重写损坏的段，不动完好的部分
python proxydl.py verify https://example.com/big.iso big.iso \
    --proxy http://127.0.0.1:8080 --repair

# 已知正确哈希时，先做整文件 SHA-256（更快），不符再逐段定位
python proxydl.py verify https://example.com/big.iso big.iso \
    --sha256 9f86d... --repair
```

`--repair` 会逐段向远端请求该字节区间，和本地比对，**只把不一致的段覆盖写回**。一个 8 GB 的 ISO 坏了几 MB，不用重下 8 GB。

> 前提：服务器支持 HTTP Range（`info` 命令会告诉你）。绝大多数 HTTP/FTP-over-HTTP 镜像都支持。

### 参数速查

| 参数 | 说明 | 默认 |
|------|------|------|
| `--proxy URL` | 代理地址；不填则读环境变量 | 环境变量 |
| `-o, --output` | 输出路径 | URL 文件名 |
| `-w, --workers` | 并行段数 | 6 |
| `--chunk SIZE` | 每段大小，支持 `8m` / `512k` | `8m` |
| `--no-resume` | 忽略已有进度，从头下 | 关 |
| `--no-parallel` | 强制单流（服务器不支持 Range 时自动降级） | 关 |
| `--sha256 HASH` | 期望的 SHA-256 | 无 |
| `--timeout SEC` | 单请求超时 | 60 |
| `--retries N` | 每段重试次数 | 5 |
| `--insecure` | 跳过 TLS 证书校验（自签名站点） | 关 |
| `--segment SIZE` | `verify` 的校验段大小 | `4m` |
| `--repair` | `verify` 时修复损坏段 | 关 |

## 工作原理

1. `probe`：先发 `HEAD`，拿文件大小、ETag、是否支持 Range。HEAD 被拦就退化成 1 字节的 `GET Range` 探测。
2. `download`：按 `--chunk` 把文件切成若干字节区间，线程池并发请求 `Range: bytes=start-end`，各自 seek 写回同一个文件的对应位置。每段成功后把段号写进 `.proxydl.json`。
3. 中断重跑：读取 state，跳过已完成段，只补缺口。
4. `verify`：同样切段，逐段请求远端字节和本地比对；`--repair` 只重写差异段。

进度只剩单个文件 + 一个几 KB 的 state 文件，没有数据库、没有临时目录膨胀。

## 测试

```bash
python -m unittest -v test_proxydl
```

9 个测试覆盖：元数据探测、并行下载、SHA-256 校验/失败、断点续传、逐段校验、损坏检测与修复。测试用内置 HTTP 服务器模拟 Range 响应，不需要外网。

## 真实场景

这个项目提炼自一个被烂网络折磨的场景：某台机器出海必须走不稳定的本地代理，下载 8 GB ISO 时断断续续，文件还出现坏块。传统的 `wget -c` 只能续传最后一个连接，无法定位坏块；`proxy-dl` 的 `verify --repair` 能在几分钟内只修补损坏的几段，而不是重下整盘。

## License

MIT © WUBAT964
