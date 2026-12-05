# proxy-dl

[English README](README_EN.md)

# 8 GB 的 ISO 坏了几 MB？只补坏段，不重下。

烂网络下大文件下载的三个噩梦——**下到一半断线、代理时快时慢、下完才发现损坏**——`proxy-dl` 一次解决：

| 场景 | 普通下载器 | proxy-dl |
|------|-----------|----------|
| 断线了 | 从头再来 | 从断掉的**字节位置**继续 |
| 代理不稳 | 单连接卡死 | 多段并行 + 自动退避重试 |
| 文件损坏 | 整个重下 8 GB | `verify --repair` **只重写坏的那几段** |
| 没装 Python | — | 双击 exe 就能用 |

**30 秒上手**：

```sh
# 下载（自动并发、断点续传）
python proxydl.py download https://example.com/big.iso

# 下完发现坏块？只补坏的
python proxydl.py verify big.iso --url https://example.com/big.iso --repair
```

或者**双击 exe** → 浏览器界面自动打开 → 贴链接 → 下载。就这么简单。

![proxy-dl 浏览器界面](https://raw.githubusercontent.com/WUBAT964/proxy-dl/main/docs/screenshot-ui.png)

## 特性

- ✅ **显式代理** — `--proxy http://127.0.0.1:8080`，也自动读取 `HTTP_PROXY` / `HTTPS_PROXY` 环境变量
- ✅ **分段并行** — 默认按 CPU 线程数自动并发（留 2~8 线程给系统，且不超过段数），烂代理下单段超时不再拖垮整个下载
- ✅ **断点续传** — 每段完成即落盘，中断后重跑自动跳过已完成段
- ✅ **逐段校验修复** — `verify --repair` 逐段和远端比对，只重写损坏的那几段（ISO 坏块克星）
- ✅ **SHA-256 校验** — 下载后或校验时验哈希
- ✅ **指数退避重试** — 网络抖动自动重试，不会一次失败就放弃
- ✅ **断流续读** — 传到一半掉线，从断掉的字节位置继续，不重传整段
- ✅ **图形界面** — 浏览器 UI（零依赖、跨平台）或 tkinter 桌面 UI
- ✅ **独立 exe** — Windows 单文件，无需安装 Python，双击即用
- ✅ **核心零依赖** — 下载引擎只用 Python 标准库（3.8+），Windows / Linux / macOS 通吃。部分增强功能按需加载：`pycryptodome`（旧版 Chrome Cookie 解密，exe 已内置）、7-Zip/UnRAR 或 `rarfile`（RAR）、`zstandard`（.zst）、`playwright`/`selenium`（浏览器 JS 渲染后端）。**缺任何一个都不影响核心下载**，只是对应功能不可用并给出提示。

## 网盘分享链接 + 提取码（v1.2.0 新增）

在 Web UI 顶部的「网盘分享链接」区：

**页面分两版**：默认「简易版」只需贴链接 + 点下载（自动识别网盘分享链接）；「高级版」提供提取码、Cookie、并发/分段/校验等全部选项。切换会记住选择。

**Cookie 自动读取**（点 Cookie 框旁的「自动读取」）：自动从本机浏览器已登录会话里取该站点 Cookie 填入。

浏览器适配：

| 浏览器 | 支持情况 |
|--------|----------|
| Firefox | ✅ 明文存储，可直接自动读取（最省事） |
| Chrome / Edge 旧版 | ✅ v10/v11 加密，用 DPAPI 解密读取 |
| Chrome / Edge 新版（127+） | ❌ 应用绑定加密（v20/v21），刻意防外部读取——会明确提示，请用 Firefox 或手动复制 |
| 浏览器正在运行且锁定数据库 | ⚠️ 提示完全关闭浏览器后重试 |
| Brave / Chromium | ✅ 同 Chrome 逻辑（Linux/macOS 路径已适配） |

**按系统的密钥来源**：Windows 从 `Local State` 取密钥经 DPAPI 解密；macOS 从系统钥匙串取 `Safe Storage` 密码，用 PBKDF2-HMAC-SHA1 派生；Linux 多为明文。三平台都已适配，AES 解密统一需要 `pycryptodome`。

命令行：`python cookie_helper.py --list-browsers` 看本机识别到哪些浏览器；`python cookie_helper.py --drive baidu --json` 读取指定站点。解密加密 Cookie 需要 `pycryptodome`（`pip install pycryptodome`）；exe 已内置，浏览器 UI 点「自动读取」即可。

## 多系统适配（说实话）

| 平台 | 核心下载 | 浏览器 UI | Cookie 自动读取 | RAR 解压 | 安装包 |
|------|---------|----------|----------------|---------|--------|
| Windows | ✅ | ✅ | ✅（旧版加密可读） | ✅ 装 7-Zip/UnRAR | ✅ setup.exe / 便携 zip / 单文件 exe |
| macOS | ✅ | ✅ | ✅ Keychain 派生 | ⚠️ 需 `brew install p7zip`/unrar | ✅ 通用 tar.gz（需 Python 3.8+） |
| Linux | ✅ | ✅ | ✅ 多为明文 | ⚠️ 需装 unrar/p7zip | ✅ 通用 tar.gz（需 Python 3.8+） |

- **核心引擎和浏览器 UI 三平台完全一致**——这是"通吃"真正覆盖的部分。
- **Windows**：Release 里有 setup.exe（安装向导跟随系统语言）、便携 zip、单文件 exe，都无需 Python。
- **macOS/Linux**：下载 Release 里的 `proxy-dl-universal.tar.gz`（仅 77 KB），解压后 `./proxy-dl-unix.sh` 启动浏览器 UI，需系统已有 Python 3.8+。
- **独立 exe 和 PowerShell 版只支持 Windows**；macOS/Linux 若想要单文件，可自行 `pip install pyinstaller` 打包。
- 浏览器扩展（Chrome/Edge）三平台通用。

**手动获取 Cookie**（高级版网盘面板有「? 怎么获取 Cookie？」帮助）：
1. 用 Chrome / Edge 登录对应网盘网页
2. 按 `F12` → `Network`（网络）标签
3. 刷新页面，点列表里任意一个请求
4. 右侧 `Headers` → `Request Headers` → 找到 `Cookie:`
5. 复制冒号后**整行**粘贴到 Cookie 框

公开分享通常不用填；只有提示"需要登录"时才需要。Cookie 等同登录凭据，**不要发给别人或提交到公开仓库**，本工具只在本地请求里带上它。

1. 粘贴分享链接（Google Drive / OneDrive / Dropbox / pCloud / MEGA / 百度 / 夸克 / 蓝奏云 / 任意直链）
2. 填提取码（如果有）
3. 需要登录才能列目录的网盘，填你自己的 Cookie
4. 点「解析文件列表」→ 勾选想下的文件 → 「下载选中」

命令行也能解析：

```bash
python netdisk.py 'https://pan.baidu.com/s/xxxx' --code abcd
python netdisk.py <url> --code 1234 --cookie 'BDUSS=...' --json
```

解析出的文件会连同必要的 UA / Cookie 请求头一起交给分段下载引擎。

**JS 渲染页面怎么处理？**
- **国际网盘为主**：Google Drive / OneDrive / Dropbox / pCloud 都有内置适配器，直接解析公开分享链接拿到直链，零依赖又快。
- **MEGA** 是客户端加密（密钥在 URL `#` 片段里），服务端无法解析，会明确提示用浏览器后端或官方客户端。
- 国内网盘（百度/夸克/蓝奏云）也保留了适配器；阿里云盘消费者版 API 端点频繁变动，会**诚实报错**并提示用浏览器后端。
- 真正的 SPA（页面是空壳、内容靠 JS 渲染）用可选后端 `netdisk_browser.py`：
  ```bash
  pip install playwright && playwright install chromium   # 只需装一次
  python netdisk_browser.py 'https://...' --wait 5 --out urls.json
  ```
  它会真正渲染页面、模拟点击下载按钮、抓取网络请求里的直链。**独立脚本，不影响主程序零依赖和单文件 exe。**

**能力边界（说实话）**：
- 支持匿名可访问的分享页；需要登录的网盘必须由你提供 Cookie
- 不破解提取码、不绕过限速、不突破账号权限——非会员限速是服务端行为，任何下载器都突破不了
- OneDrive 等个别平台没有适配器，拿到真实直链后用普通下载即可

## 浏览器扩展（推荐给网盘用户）

`extension/` 里有 Chrome/Edge 通用扩展（Manifest V3）。加载后在网盘页面右键或点工具栏图标，就能扫页面直链、一键下载。**Cookie 由浏览器自己通过扩展 API 提供，不用 F12 手动复制，也绕开了新版 Chrome 的应用绑定加密。**

```text
chrome://extensions → 开发者模式 → 加载已解压的扩展程序 → 选 extension 目录
```

详见 [extension/README.md](extension/README.md)。

## 压缩下载与自动解压（v1.7.0）

- **下载后自动解压**：`python proxydl.py download <url> --extract`，支持 zip / tar / tar.gz / tgz / tar.bz2 / tar.xz / gz / bz2 / xz / **rar**（zst 需 `pip install zstandard`；rar 需本机 7-Zip 或 UnRAR）。`--extract-dir` 指定解压目录，默认同目录。Web UI 和浏览器扩展里也有「下载后解压」勾选框。
- **流式解压**：服务器用 `Content-Encoding: gzip/deflate/br` 传输时，边下边解压写出，省内存。

**为什么不做"分片压缩并行下载"**：HTTP Range 作用在压缩后的字节上，单独解压每个分片会失败（gzip 流无法随机访问）。正确做法是先并发下载压缩包各段、合并、再整体解压——本工具就是这样。

安全：解压时拒绝路径穿越（zip-slip）和绝对路径，跳过符号链接/设备文件。

## 下载到哪 / 自定义目录

**默认**：不指定路径时，所有下载进程序所在目录下的 `downloads/` 文件夹。

**自定义**：在「保存到」框填完整路径，如 `D:/下载/big.iso`。Web UI 批量下载网盘文件时，这个框按**目录**处理，每个文件保留自己的名字。

**PowerShell 版**：`proxydl.ps1`，单文件、无需 Python，功能对齐核心（代理 / 分段并行 / 断点续传 / 校验修复 / SHA-256）。

## 三种用法

### 1. 独立 exe（无需 Python）⭐

下载 `dist/proxy-dl.exe`（或从 Releases 获取），双击即打开浏览器界面。自带图标、无需安装任何东西。

也可以命令行调用（exe 内嵌完整 CLI）：
```cmd
proxy-dl.exe --help
```

### 2. 图形界面（有 Python）

```bash
# 浏览器 UI（推荐，任何平台都能跑，不需要 tkinter）
python proxydl_web.py
# 然后打开 http://127.0.0.1:8765

# tkinter 桌面 UI（需要 Python 自带 tkinter）
python proxydl_gui.py
```

### 3. 命令行

```bash
python proxydl.py --help
```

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
| `-w, --workers` | 并行段数 | 自动（CPU 线程数−2~8，不超过段数） |
| `--chunk SIZE` | 每段大小，支持 `8m` / `512k` | `8m` |
| `--no-resume` | 忽略已有进度，从头下 | 关 |
| `--no-parallel` | 强制单流（服务器不支持 Range 时自动降级） | 关 |
| `--no-keepalive` | 关闭连接复用（兼容会破坏 keep-alive 的服务器） | 关 |
| `--sha256 HASH` | 期望的 SHA-256 | 无 |
| `--timeout SEC` | 单请求超时 | 60 |
| `--retries N` | 每段重试次数 | 5 |
| `--insecure` | 跳过 TLS 证书校验（自签名站点） | 关 |
| `--segment SIZE` | `verify` 的校验段大小 | `4m` |
| `--repair` | `verify` 时修复损坏段 | 关 |

## 工作原理

1. `probe`：先发 `HEAD`，拿文件大小、ETag、是否支持 Range。HEAD 被拦就退化成 1 字节的 `GET Range` 探测。
2. `download`：按 `--chunk` 把文件切成若干字节区间，线程池并发请求，每个 worker 用**独立文件句柄**写入自己的区间（无锁竞争）。数据以 256 KB 块流式写出，**内存恒定**不随段大小增长。每段成功后把段号写进 `.proxydl.json`（最多每秒写一次，避免磁盘抖动）。
3. 中断重跑：读取 state，跳过已完成段，只补缺口。传输中途掉线时，从**断掉的精确字节位置**重连，不重传整段。
4. `verify`：同样切段，默认并发校验（按 CPU，2~12，`-w` 可调），逐段请求远端字节和本地比对；`--repair` 只重写差异段。

进度只剩单个文件 + 一个几 KB 的 state 文件，没有数据库、没有临时目录膨胀。

### v1.1.0 性能增强

| 优化 | 效果 |
|------|------|
| 流式块传输 | 内存从 O(段数×段大小) 降到 O(并发数×256KB) |
| 断流按字节续读 | 掉线不再重传整段，烂代理下省大量流量 |
| 并行校验/修复 | `verify -w 12` 多段并发（基准测 8 并发约 1.6x，高延迟网络更明显）|
| 独立文件句柄 | 消除写盘锁竞争 |
| state 写入节流 | 2000 段的下载从 2000 次写盘降到 ≤ 时长秒数 |
| 速度 EMA 平滑 | 进度显示不再跳动 |
| 每线程独立 opener | 避免 HTTP handler 跨线程共享状态 |
| **HTTP keep-alive 连接复用**（v1.3.0） | 每个 worker 一条长连接，省掉每段一次 TLS 握手。实测 20 段下载：TCP 连接 21→5（4.2x），耗时 0.44s→0.29s（**1.51x 加速**）；代理场景握手更贵，收益更大 |
| **流式 SHA-256**（v1.4.0） | 下载时按段顺序同步算哈希，不再二次读盘。8 GB 文件省约 40 秒（校验 204 MB/s） |
| **批量进度更新**（v1.4.0） | 每 ~1MB 加一次锁（原每 256KB），锁竞争降 4 倍 |

## 测试

```bash
python -m unittest -v test_proxydl
```

12 个测试覆盖：元数据探测、并行下载、SHA-256 校验/失败、断点续传、逐段校验（含并行）、损坏检测与修复、流式块传输、**断流续传**（模拟截断响应）。测试用内置 HTTP 服务器模拟 Range 响应，不需要外网。

## 真实场景

这个项目提炼自一个被烂网络折磨的场景：某台机器出海必须走不稳定的本地代理，下载 8 GB ISO 时断断续续，文件还出现坏块。传统的 `wget -c` 只能续传最后一个连接，无法定位坏块；`proxy-dl` 的 `verify --repair` 能在几分钟内只修补损坏的几段，而不是重下整盘。

## License

MIT © WUBAT964
