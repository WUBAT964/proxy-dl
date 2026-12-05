# Changelog

All notable changes to proxy-dl. Format follows [Keep a Changelog](https://keepachangelog.com/).

## [2.0.0] - 2026-12-05

### Added — IDM-style browser download assistant
- **Browser extension v2.0** (`extension/`, MV3):
  - Auto-capture browser downloads (>=4MB) and hand them to the local engine (opt-in, off by default)
  - Video/audio stream sniffing via response headers; batch download from the popup
  - Extended right-click menu: links, images, video, audio, selected text
  - Popup "IDM" tab: auto-capture toggle, global speed limit, concurrency slots, sniffed media list
- **Backend queue & scheduling**: `/api/queue/batch` (submit up to 100 URLs at once), `/api/config` (rate limit + concurrency slots), bounded semaphore (4 slots default), global token-bucket rate limiter, `queued` job status.

## [1.9.2] - 2026-12-05

### Changed
- **Disk-write fast path**: seek once at segment start instead of per 256KB block; seek only on a real stream jump (reconnect). Disk-write benchmark 1694 -> 2136 MB/s (+26%); end-to-end on throttled networks is network-bound so unchanged.

### Notes (benchmark honesty)
- Tested and rejected: READ_BLOCK 256KB->1MB (no end-to-end gain), probe HEAD vs ranged GET (tie), C++ SHA-256 (0.49x of hashlib), C++ file IO (0.01x of buffered Python).

## [1.9.1] - 2026-12-05

### Changed
- **Architecture: proxydl.py split into six modules** (was 1168 lines, now 130-line compatibility layer):
  - `pdl_core.py` — constants, HTTP keep-alive client, proxy/CONNECT, probing, range splitting
  - `pdl_state.py` — atomic resume-state persistence
  - `pdl_progress.py` — progress with EMA speed and UI callbacks
  - `pdl_transfer.py` — segmented parallel download engine
  - `pdl_verify.py` — SHA-256 and range verify/repair
  - `proxydl.py` — public API re-exports + CLI (fully backward compatible)
- Dependency graph is a clean DAG (no cycles). All 22 tests, CLI, and Web UI end-to-end verified.

## [1.9.0] - 2026-12-05

### Added
- **README 首页重写**: one-line value proposition, comparison table, 30-second quick start, real UI screenshot.
- **Drag & drop**: drop a URL anywhere on the page to fill the download box.
- **History retry**: one-click re-download from the history panel.
- **macOS / Linux universal package** (`proxy-dl-universal.tar.gz`, 78 KB) in Release.

### Changed
- Release description is fully bilingual (zh/en); installer wizard follows the OS language automatically.

## [1.8.1] - 2026-12-05

### Changed
- **Worker default is now CPU-thread-aware with no fixed ceiling**: `default_workers()` = logical threads minus a reserve of 2 (≤8 threads), 4 (≤32), or 8 (>32), with a floor of 4. A 256-thread machine now uses 248 workers instead of the old hard-capped 12. Actual threads are still clamped to the segment count, so no idle workers on small files. GUI reuses the core function instead of a divergent copy.

## [1.8.0] - 2026-12-05

### Changed
- **Default concurrency now scales with CPU**: `default_workers()` picks 2–12 based on core count (was a flat 6). CLI, Web UI, GUI and Web backend all use it.
- **Larger TCP socket buffers** (1 MB receive / 256 KB send) on the persistent connection, helping high-bandwidth/high-latency links where the default 64 KB window caps throughput at ~window/RTT.

### Fixed
- Version string was stale at `1.4.0` across releases due to CRLF/BOM edit mismatches; now correctly `1.8.0`.

### Notes (benchmark honesty)
- Controlled benchmark with a per-connection-throttled Range server: curl single-connection 11 MB/s vs proxy-dl 33–60 MB/s; keep-alive on vs off = 37 vs 30 MB/s (**1.24x**). Raising workers 6→12 gave ~12% in one run but was within noise in another, so the default stays conservative and CPU-scaled.
- Adaptive segment sizing was tested again (7-run medians) and **reverted**: it was slower, not faster. Fixed 8 MB chunks remain the default; `--chunk` still overrides.

## [1.7.4] - 2026-12-05

### Added
- **Default download folder**: downloads with no explicit path now go into `downloads/` next to the program, in every frontend (CLI, Web UI, extension, PowerShell). Absolute paths still honoured exactly.
- **PowerShell edition** (`proxydl.ps1`): single-file PowerShell 5.1+ downloader with proxy, segmented parallel download, resume, Range verify/repair and SHA-256 — no Python needed. End-to-end verified (single/parallel download, corruption detection, repair).

### Changed
- "Save as" placeholder now spells out the full-path format and the `downloads/` default.

## [1.7.3] - 2026-12-05

### Security / Correctness
- **Path traversal** via remote-supplied filenames: the netdisk resolver and browser extension now strip path components from file names before using them as output paths
- **SOCKS proxies** now fail early with a clear message instead of being silently treated as HTTP proxies (stdlib has no SOCKS client)
- **Silent truncated downloads**: single-stream downloads now compare written bytes with `Content-Length` and raise `incomplete download` instead of reporting success with a partial file
- **Repair data loss**: `verify --repair` no longer truncates the local file up-front (a cancelled/failed repair could destroy data); trailing bytes are trimmed only after successful verification
- RAR temp extraction directory now uses `tempfile.mkdtemp` instead of a PID-based predictable name

### Tests
- 22 tests (added integrity regression).

## [1.7.2] - 2026-12-05

### Security
- **Fixed a CSRF vulnerability** in the local Web service: arbitrary web pages could silently submit download jobs or read the download history via `fetch(..., mode:'no-cors')`. POST now requires `Content-Type: application/json` (which forces a CORS preflight that is refused) and rejects cross-origin `Origin` headers; GET rejects cross-origin reads too. Local UI, CLI/curl and the browser extension remain allowed.

### Tests
- 4 CSRF regression tests added (21 total).

## [1.7.1] - 2026-12-05

### Added
- RAR extraction support: auto-detects `7z` / `7za` / UnRAR / WinRAR / `rarfile`, extracts to a temp dir then validates member paths before moving into place (zip-slip protection applies)
- Clear error when no RAR backend is installed (suggests installing 7-Zip)

## [1.7.0] - 2026-12-05

### Added
- Auto-extraction (`--extract`, `--extract-dir`) for zip / tar / tar.gz / tgz / tar.bz2 / tar.xz / gz / bz2 / xz / zst, with zip-slip / absolute-path protection (`extract.py`)
- Streaming Content-Encoding decompression (gzip / deflate / br) during single-stream downloads; progress shows a byte counter since compressed size != decoded size
- Web UI and extension: "Extract after download" option

### Notes
- Range requests cannot be combined with Content-Encoding (decompression changes byte offsets), so segmented downloads don't request compressed transfer
- Archive files themselves are downloaded in parallel segments and extracted after assembly — that is the safe way to combine compression with parallel download

## [1.6.0] - 2026-12-05

### Added
- Browser extension (`extension/`, Manifest V3 for Chrome/Edge): right-click or popup to scan a drive page, auto-read the page's own cookies via `chrome.cookies` (bypasses app-bound encryption entirely), and hand downloads to the local proxy-dl service
- Extension README with install and permission notes

### Fixed
- Batch cloud downloads: "Save as" is now treated as a directory when multiple files are selected, so files keep their own names instead of overwriting each other
- **Resume with a different `--chunk`** previously mis-mapped segment indices and could produce a corrupted file — state now validates chunk/version and filters malformed indices
- **`verify --repair` on a longer local file** left stray trailing bytes while reporting OK — now truncates to remote size first
- **Cookie leak risk** in `cookie_helper.py`: `LIKE '%domain'` also matched unrelated hosts (e.g. `evil-baidu.com`) — replaced with exact domain/parent variants
- Extension cookie lookup by `domain` missed parent-domain cookies — now uses `getAll({url})`
- History writes raced between concurrent jobs — added lock + atomic replace; bounded job map to prevent memory growth
- Extension: `AbortSignal.timeout` fallback for older Chromium; full page URL as Referer; correct tab targeting for toasts

## [1.5.0] - 2026-12-05

### Fixed
- Single-stream downloads no longer emit `\r` progress artifacts into the Web UI log (quiet mode + listener now passed through)

### Added
- UI settings persistence via localStorage (directory, proxy, workers, mode, etc.)
- Download history panel (`/api/history`, last 100 jobs, local `.history.json`)
- Optional desktop notifications on job completion
- Streamed SHA-256 and cancellation for single-stream downloads too
- This CHANGELOG

## [1.4.2] - 2026-12-05

### Added
- One-click Cookie reader (`cookie_helper.py`) with browser auto-detection
- Browser support matrix: Firefox (plaintext), Chrome/Edge v10-v11 (DPAPI+AES-GCM), Brave/Chromium, multi-profile, macOS/Linux paths
- Honest errors for app-bound encryption (v20/v21) and locked browser databases
- `/api/cookie/auto` endpoint + UI "Auto-read" button with domain auto-detection

## [1.4.1] - 2026-12-05

### Added
- Simple / Advanced UI modes (remembered via localStorage)
- Redesigned dark UI: cards, tabs, large progress with ETA, colour-coded logs
- In-app Cookie acquisition guide (zh/en)

### Fixed
- Verified end-to-end download through the browser UI

## [1.4.0] - 2026-12-05

### Added
- Streamed SHA-256: hash segments in order during transfer, no disk re-read (~40s saved on 8GB)
- Batched progress updates (1 lock per ~1MB instead of per 256KB block)

## [1.3.0] - 2026-12-05

### Added
- HTTP keep-alive connection reuse (`PersistentFetcher`) with per-thread connections
- `--no-keepalive` escape hatch
- Benchmark: 21→5 TCP connections (4.2x), 0.44s→0.29s (1.51x)

## [1.2.1] - 2026-12-04

### Added
- International cloud drives: Google Drive, OneDrive/SharePoint, Dropbox, pCloud
- MEGA honest-error guidance (client-side encryption)
- Optional JS-rendering backend (`netdisk_browser.py`, Playwright/Selenium)

### Changed
- Aliyun Drive adapter fails honestly (consumer API endpoints rotate)

## [1.2.0] - 2026-12-04

### Added
- Cloud share resolver (`netdisk.py`) with access codes: Baidu, Quark, Lanzou, direct links
- Web UI share-link panel: resolve → select files → batch download
- `extra_headers` passthrough (Cookie/UA) through probe, range requests and downloads
- Simplified Chinese / English UI and READMEs
- Redesigned download icon (classic arrow + tray, anti-aliased)

## [1.1.0] - 2026-12-04

### Added
- Streaming block transfer (constant memory, O(workers × 256KB))
- Byte-accurate reconnect after mid-stream drops
- Parallel verify/repair with `-w`
- Throttled state writes (≤1/sec), EMA-smoothed speed, per-thread openers
- Browser UI (`proxydl_web.py`), tkinter UI (`proxydl_gui.py`)
- Standalone Windows exe via PyInstaller; cross-platform launchers

## [1.0.0] - 2026-12-04

### Added
- Initial CLI: explicit proxy, segmented parallel download, resume, HTTP Range verification and repair, SHA-256, exponential backoff
- 12 unit tests covering probing, download, resume, verify/repair, streaming and mid-stream resume
