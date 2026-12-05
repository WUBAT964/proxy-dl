# proxy-dl

**Reliable downloads on unreliable networks.**

A zero-dependency downloader available as **CLI / browser UI / standalone exe**. Built for three real-world pain points:

- 🐢 Direct connections are blocked; you must use a flaky local proxy
- 🔌 Downloads die halfway and you have to start over
- 💾 A large ISO finishes corrupted, but you can't tell which part is bad — so you redownload everything

`proxy-dl` solves all three with **parallel segments + resume + HTTP Range byte-level verification and repair**.

[中文文档 / Chinese README](README.md)

## Features

- ✅ **Explicit proxy** — `--proxy http://127.0.0.1:8080`, or read `HTTP_PROXY` / `HTTPS_PROXY` automatically
- ✅ **Parallel segments** — 6 workers by default; one stalled segment no longer blocks the whole file
- ✅ **Resume** — every segment is journaled; rerun skips completed ones
- ✅ **Verify & repair** — `verify --repair` compares segment by segment and rewrites only the bad blocks
- ✅ **SHA-256 checking** — after download or during verification
- ✅ **Exponential backoff** — transient network failures retry automatically
- ✅ **Mid-stream resume** — a dropped connection resumes from the exact byte, not the segment start
- ✅ **Browser UI** — zero-dependency, cross-platform
- ✅ **Standalone exe** — Windows single file, no Python required, double-click to run
- ✅ **Zero-dependency core** — the download engine uses only the Python standard library (3.8+), Windows / Linux / macOS. Some extras load on demand: `pycryptodome` (older Chrome cookie decryption, bundled in the exe), 7-Zip/UnRAR or `rarfile` (RAR), `zstandard` (.zst), `playwright`/`selenium` (JS rendering backend). **Missing any of them never breaks core downloading** — only that feature is unavailable, with a clear hint.

## Cloud-drive share links + access codes (new in v1.2.0)

In the "Cloud share link" panel at the top of the Web UI:

**Two UI modes**: the default **Simple** mode only needs a link + one click (share links auto-detected); **Advanced** mode exposes access code, cookie, workers/chunk/verify options. The choice is remembered.

**Auto-read Cookie** (the "Auto-read" button next to the Cookie field): pulls the site's cookie from your local browser's logged-in session automatically.

Browser support:

| Browser | Status |
|---------|--------|
| Firefox | ✅ Plaintext store, auto-readable (easiest) |
| Older Chrome / Edge | ✅ v10/v11 encryption, decrypted via DPAPI |
| Chrome / Edge 127+ | ❌ App-bound encryption (v20/v21) deliberately blocks external readers — you'll get a clear message; use Firefox or copy manually |
| Browser running (DB locked) | ⚠️ Told to close the browser fully and retry |
| Brave / Chromium | ✅ Same as Chrome (Linux/macOS paths covered) |

**Key source by OS**: Windows reads the key from `Local State` via DPAPI; macOS reads the `Safe Storage` password from the login Keychain and derives the key with PBKDF2-HMAC-SHA1; Linux is usually plaintext. All three are covered; AES decryption needs `pycryptodome` on every platform.

CLI: `python cookie_helper.py --list-browsers` shows detected browsers; `python cookie_helper.py --drive baidu --json` reads a site. Encrypted cookies need `pycryptodome` (`pip install pycryptodome`); the exe bundles it, so the browser UI's "Auto-read" just works.

## Cross-platform support (the honest version)

| Platform | Core download | Browser UI | Cookie auto-read | RAR extract | Package |
|---------|--------------|-----------|-----------------|------------|--------|
| Windows | ✅ | ✅ | ✅ (older encrypted cookies readable) | ✅ install 7-Zip/UnRAR | ✅ setup.exe / portable zip / single-file exe |
| macOS | ✅ | ✅ | ✅ Keychain-derived key | ⚠️ need `brew install p7zip`/unrar | ✅ universal tar.gz (needs Python 3.8+) |
| Linux | ✅ | ✅ | ✅ usually plaintext | ⚠️ need unrar/p7zip | ✅ universal tar.gz (needs Python 3.8+) |

- **The core engine and browser UI are identical on all three** — that is what "works everywhere" really covers.
- **Windows**: Release has setup.exe (wizard follows OS language), portable zip and single-file exe — none need Python.
- **macOS/Linux**: grab `proxy-dl-universal.tar.gz` from Release (only 77 KB), extract and run `./proxy-dl-unix.sh` for the browser UI; Python 3.8+ required.
- **Standalone exe and PowerShell edition are Windows-only**; on macOS/Linux you can build a single file yourself with `pip install pyinstaller`.
- The browser extension (Chrome/Edge) works on all three platforms.

**Manual Cookie** (the "? How do I get a Cookie?" link in Advanced mode):
1. Sign in to the drive in Chrome / Edge
2. Press `F12` → `Network` tab
3. Refresh, click any request in the list
4. Right panel `Headers` → `Request Headers` → `Cookie:`
5. Copy the **entire line** after the colon into the Cookie field

Public shares usually need none; only fill it when told "login required". A Cookie is your login credential — **never share it or commit it**. It is only attached to local requests.

1. Paste a share link (Google Drive / OneDrive / Dropbox / pCloud / MEGA / Baidu / Quark / Lanzou / any direct link)
2. Enter the access code if required
3. For drives that require login to list files, provide **your own** cookie
4. Click "Resolve files" → check the ones you want → "Download selected"

From the CLI:

```bash
python netdisk.py 'https://pan.baidu.com/s/xxxx' --code abcd
python netdisk.py <url> --code 1234 --cookie 'BDUSS=...' --json
```

Resolved files are downloaded with the required UA / Cookie headers intact.

**JS-rendered pages**
- **International drives first**: Google Drive / OneDrive / Dropbox / pCloud have built-in adapters that turn public share links into direct downloads — zero dependency, fast.
- **MEGA** uses client-side encryption (key in the URL fragment); server-side resolution is impossible, so it tells you to use the browser backend or official client.
- Chinese drives (Baidu / Quark / Lanzou) are still supported. Aliyun Drive's consumer API rotates frequently; it now **fails honestly** and points to the browser backend.
- True SPAs (empty shell + JS-rendered content) use the optional `netdisk_browser.py` backend:
  ```bash
  pip install playwright && playwright install chromium   # one-time
  python netdisk_browser.py 'https://...' --wait 5 --out urls.json
  ```
  It renders the page, clicks download buttons, and captures direct links from network requests. **Separate script — the main program and single-file exe stay zero-dependency.**

**Honest limits**:
- Anonymous-accessible shares work; login-gated drives need you to supply a cookie
- No code cracking, no rate-limit bypass, no permission escalation — server-side throttling can't be beaten by any downloader
- OneDrive and a few others have no adapter; grab the real direct link and use normal download

## Browser extension (recommended for cloud drives)

`extension/` contains a Chrome/Edge Manifest V3 extension. Right-click or use the toolbar popup on a drive page to scan direct links and download them. **Cookies come from the browser itself via the extension API — no F12 copying, and no app-bound encryption problem.**

```text
chrome://extensions -> Developer mode -> Load unpacked -> select the extension folder
```

See [extension/README.md](extension/README.md).

## Compressed downloads & auto-extraction (v1.7.0)

- **Extract after download**: `python proxydl.py download <url> --extract` supports zip / tar / tar.gz / tgz / tar.bz2 / tar.xz / gz / bz2 / xz (zst needs `pip install zstandard`). `--extract-dir` picks the destination. Same toggle exists in the Web UI and browser extension.
- **Streaming decompression**: when the server sends `Content-Encoding: gzip/deflate/br`, decode on the fly while writing.

**Why not "compressed parallel chunks"**: HTTP Range applies to compressed bytes; decompressing individual chunks fails (gzip streams aren't seekable). The correct approach — implemented here — is to download archive segments in parallel, assemble, then extract once.

Security: path traversal (zip-slip) and absolute paths are rejected; symlinks/devices are skipped.

## Where downloads go / custom folder

**Default**: with no path specified, files land in the `downloads/` folder next to the program.

**Custom**: put a full path in "Save as", e.g. `D:/Downloads/big.iso`. In batch cloud downloads that field is treated as a **directory** and each file keeps its own name.

**PowerShell edition**: `proxydl.ps1` — single file, no Python needed, same core features (proxy / parallel segments / resume / verify-repair / SHA-256).

## Three ways to use it

### 1. Standalone exe (no Python needed) ⭐

Download `releases/proxy-dl.exe` (or from Releases), double-click — the browser UI opens. Icon included, nothing to install.

```cmd
proxy-dl.exe --help      :: CLI is embedded too
```

### 2. Graphical UI (with Python)

```bash
# Browser UI — recommended, works everywhere, no tkinter needed
python proxydl_web.py
# then open http://127.0.0.1:8765

# tkinter desktop UI — needs Python built with tkinter
python proxydl_gui.py
```

Both UIs have a **中文 / EN language switch** in the top-right corner.

### 3. Command line

```bash
python proxydl.py --help
```

## Install

```bash
# Single file, no dependencies
curl -O https://raw.githubusercontent.com/WUBAT964/proxy-dl/main/proxydl.py
python proxydl.py --help

# Or clone the repo
git clone https://github.com/WUBAT964/proxy-dl.git
cd proxy-dl
python proxydl.py --help
```

## Usage

### Download

```bash
python proxydl.py download https://example.com/big.iso -o big.iso \
    --proxy http://127.0.0.1:8080

# With checksum verification
python proxydl.py download https://example.com/big.iso -o big.iso \
    --sha256 9f86d081884c7d659a2feaa0c55ad015a3bf4f1b2b0b822cd15d6c15b0f00a08

# Fragile proxy: fewer workers, smaller chunks, more retries
python proxydl.py download https://example.com/big.iso -o big.iso \
    --workers 3 --chunk 4m --retries 8 --timeout 90
```

After Ctrl+C or a disconnect, **rerun the same command** — progress is read from `.proxydl.json`. Use `--no-resume` to start over.

### Inspect remote file

```bash
python proxydl.py info https://example.com/big.iso
# URL / Size / Range support / ETag / Last-Modified
```

### Verify & repair (the killer feature)

```bash
# Only check — reports how many segments differ
python proxydl.py verify https://example.com/big.iso big.iso

# Check and repair — only bad segments are overwritten
python proxydl.py verify https://example.com/big.iso big.iso --repair -w 12

# Known good checksum: SHA-256 first (faster), then byte-level locate on mismatch
python proxydl.py verify https://example.com/big.iso big.iso --sha256 9f86d... --repair
```

`--repair` requests each byte range from the server, compares it locally, and **overwrites only the differing blocks**. An 8 GB ISO with a few MB of corruption takes minutes instead of a full redownload.

> Requires HTTP Range support (`info` tells you). Almost all HTTP mirrors support it.

### Options

| Option | Description | Default |
|--------|-------------|---------|
| `--proxy URL` | Proxy URL; blank = environment variables | env |
| `-o, --output` | Output path | URL basename |
| `-w, --workers` | Parallel segments / verify workers | 6 |
| `--chunk SIZE` | Segment size, e.g. `8m` / `512k` | `8m` |
| `--no-resume` | Ignore saved progress | off |
| `--no-parallel` | Single stream (auto fallback when no Range) | off |
| `--no-keepalive` | Disable connection reuse (for servers that break on keep-alive) | off |
| `--sha256 HASH` | Expected SHA-256 | none |
| `--timeout SEC` | Per-request timeout | 60 |
| `--retries N` | Retries per segment | 5 |
| `--insecure` | Skip TLS certificate verification | off |
| `--segment SIZE` | `verify` block size | `4m` |
| `--repair` | Overwrite bad segments in `verify` | off |

## How it works

1. `probe` — `HEAD` for size, ETag, Range support; falls back to a 1-byte `GET Range` if HEAD is blocked.
2. `download` — splits the file into byte ranges; each worker has its **own file handle** (no lock contention) and streams data in **256 KB blocks** with **constant memory**. Segment numbers are journaled at most once per second.
3. Resume — reads the state and skips completed segments; a mid-stream drop reconnects from the exact byte reached.
4. `verify` — splits into segments, verifies in parallel by default (`-w` to tune), and `--repair` rewrites only differing blocks.

State is a single file plus a few-KB JSON — no database, no temp-directory bloat.

### v1.1.0 performance

| Optimization | Effect |
|--------------|--------|
| Streaming blocks | Memory O(workers × 256KB) instead of O(segments × chunk) |
| Byte-accurate reconnect | No full-segment retransmission on drops |
| Parallel verify | `verify -w 12`; benchmark ~1.6x at 8 workers, better on high-latency links |
| Independent file handles | No disk-write lock contention |
| Throttled state writes | 2000 segments → at most one write per second |
| EMA speed | Progress display no longer jumps |
| Per-thread openers | No shared HTTP handler state across threads |
| **HTTP keep-alive reuse** (v1.3.0) | One long-lived connection per worker instead of one handshake per segment. Benchmark (20 segments): TCP connections 21→5 (4.2x), time 0.44s→0.29s (**1.51x faster**); bigger gains over proxied HTTPS where handshakes are expensive |
| **Streamed SHA-256** (v1.4.0) | Hash segments in order during transfer instead of re-reading the file (~40s saved on 8 GB) |
| **Batched progress** (v1.4.0) | One lock per ~1MB instead of per 256KB block — 4x less lock contention |

## Tests

```bash
python -m unittest -v test_proxydl
```

12 tests cover: probing, parallel download, SHA-256 pass/fail, resume, parallel verify, corruption detection and repair, streaming blocks, and **mid-stream resume** (simulated truncated responses). Tests use a built-in HTTP server — no internet required.

## Real-world origin

This project came from a machine that must reach the internet through an unstable local proxy: 8 GB ISO downloads kept stalling and ending up with bad blocks. `wget -c` can only resume the last connection and can't locate corruption. `proxy-dl`'s `verify --repair` patches only the damaged segments in minutes instead of redownloading the whole image.

## System compatibility

- **Windows** — high-DPI aware, Chinese font fallback, `proxy-dl.bat` launches with `pythonw` (no console)
- **macOS** — aqua theme, PingFang/Heiti font fallback
- **Linux / other Unix** — `proxy-dl.sh` launcher, Noto/WenQuanYi CJK font fallback
- **No Python at all** — use the standalone `releases/proxy-dl.exe`

## License

MIT © WUBAT964
