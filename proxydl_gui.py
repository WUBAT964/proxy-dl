#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""proxy-dl GUI - cross-platform tkinter front-end. No third-party deps.

Run:  python proxydl_gui.py
      pythonw proxydl_gui.py     (Windows, no console window)
"""

from __future__ import annotations

import argparse
import os
import queue
import sys
import threading
import tkinter as tk
from tkinter import filedialog, messagebox, ttk
from typing import Optional

import proxydl


# --------------------------------------------------------------------------
# System adaptation: DPI, fonts, platform quirks
# --------------------------------------------------------------------------
IS_WIN = sys.platform.startswith("win")
IS_MAC = sys.platform == "darwin"


def enable_dpi_awareness() -> None:
    """Make the window crisp on high-DPI displays (Windows only)."""
    if not IS_WIN:
        return
    try:
        import ctypes
        # Per-monitor DPI awareness v2 (Win 10 1703+); fall back to v1.
        try:
            ctypes.windll.shcore.SetProcessDpiAwareness(2)
        except Exception:
            try:
                ctypes.windll.user32.SetProcessDPIAware()
            except Exception:
                pass
    except Exception:
        pass


def suitable_font(size: int = 10) -> tuple:
    """Return a font tuple whose first available family supports Chinese."""
    candidates = (
        ["Microsoft YaHei UI", "Microsoft YaHei", "SimHei"] if IS_WIN else
        ["PingFang SC", "Heiti SC", "STHeiti"] if IS_MAC else
        ["Noto Sans CJK SC", "WenQuanYi Micro Hei", "Source Han Sans SC"]
    )
    try:
        families = set(tk.font.families())
        for name in candidates:
            if name in families:
                return (name, size)
    except Exception:
        pass
    return ("TkDefaultFont", size)


def default_workers() -> int:
    """Match the CLI/Web default: scale with CPU, cap at 12."""
    try:
        cpu = os.cpu_count() or 2
    except Exception:
        cpu = 2
    return max(2, min(12, max(4, cpu * 2)))


I18N = {
    "zh": {
        "title": "proxy-dl - 可靠的下载工具", "source": "下载源", "options": "选项",
        "url": "URL:", "save": "保存到:", "proxy": "代理:", "browse": "浏览...",
        "proxyPh": "留空则读取环境变量 HTTP_PROXY / HTTPS_PROXY",
        "workers": "并发:", "chunk": "分段:", "timeout": "超时(秒):", "retries": "重试:",
        "resume": "断点续传", "repair": "修复损坏段", "insecure": "跳过证书校验",
        "sha": "SHA-256:", "progress": "进度", "logs": "日志",
        "ready": "就绪 - 输入 URL 后点击「开始下载」",
        "download": "开始下载", "info": "查看文件信息", "verify": "校验 / 修复", "stop": "停止",
        "exit": "退出", "exitMsg": "任务正在进行，确定要取消并退出吗？",
        "errTitle": "输入错误", "errUrl": "请输入以 http:// 或 https:// 开头的 URL",
        "errPath": "请填写保存路径（本地文件）", "cancelling": "正在取消...",
        "done": "完成", "cancelled": "已取消", "failed": "失败", "partial": "部分失败",
        "err": "错误", "saveAs": "保存为",
    },
    "en": {
        "title": "proxy-dl - Reliable Downloader", "source": "Source", "options": "Options",
        "url": "URL:", "save": "Save as:", "proxy": "Proxy:", "browse": "Browse...",
        "proxyPh": "Blank = use HTTP_PROXY / HTTPS_PROXY environment variables",
        "workers": "Workers:", "chunk": "Segment:", "timeout": "Timeout (s):", "retries": "Retries:",
        "resume": "Resume", "repair": "Repair bad blocks", "insecure": "Skip TLS verification",
        "sha": "SHA-256:", "progress": "Progress", "logs": "Logs",
        "ready": "Ready - enter a URL and click Download",
        "download": "Download", "info": "File info", "verify": "Verify / Repair", "stop": "Stop",
        "exit": "Exit", "exitMsg": "A task is running. Cancel it and exit?",
        "errTitle": "Input error", "errUrl": "Please enter a URL starting with http:// or https://",
        "errPath": "Please specify a local output path", "cancelling": "Cancelling...",
        "done": "Done", "cancelled": "Cancelled", "failed": "Failed", "partial": "Partial failure",
        "err": "Error", "saveAs": "Save as",
    },
}


class App:
    def __init__(self, root: tk.Tk):
        self.root = root
        self.lang = "zh"
        self.root.title(I18N[self.lang]["title"])
        self.root.geometry("760x640")
        self.root.minsize(680, 560)

        self.q: queue.Queue = queue.Queue()
        self.cancel_event: Optional[threading.Event] = None
        self.worker: Optional[threading.Thread] = None
        self.busy = False
        self.labels: dict = {}

        self._build_ui()
        self._apply_lang()
        self.root.after(80, self._drain_queue)
        self.root.protocol("WM_DELETE_WINDOW", self._on_close)

    def t(self, key: str) -> str:
        return I18N[self.lang].get(key, key)

    def _apply_lang(self) -> None:
        """Refresh every text widget from the active language dictionary."""
        t = self.t
        self.root.title(t("title"))
        self.btn_lang.configure(text="EN" if self.lang == "zh" else "中")
        for key, widget in self.labels.items():
            try:
                if isinstance(widget, tk.StringVar):
                    widget.set(t(key))
                else:
                    widget.configure(text=t(key))
            except Exception:
                pass
        if not self.busy:
            self.status.set(t("ready"))

    def _toggle_lang(self) -> None:
        self.lang = "en" if self.lang == "zh" else "zh"
        self._apply_lang()

    # ---------------------------------------------------------------- UI
    def _build_ui(self) -> None:
        f = suitable_font(10)
        self.root.option_add("*Font", f)

        style = ttk.Style()
        if IS_MAC:
            style.theme_use("aqua")
        elif IS_WIN:
            style.theme_use("vista")
        else:
            themes = style.theme_names()
            style.theme_use("clam" if "clam" in themes else themes[0])
        style.configure("TButton", padding=6)
        style.configure("Accent.TButton", padding=6)

        # language switch at top-right
        top = ttk.Frame(self.root)
        top.pack(fill=tk.X)
        self.btn_lang = ttk.Button(top, text="EN", width=5, command=self._toggle_lang)
        self.btn_lang.pack(side=tk.RIGHT, padx=12, pady=(8, 0))

        main = ttk.Frame(self.root, padding=12)
        main.pack(fill=tk.BOTH, expand=True)

        def reg(key, widget):
            self.labels[key] = widget
            return widget

        # --- connection frame
        conn = ttk.LabelFrame(main, text=self.t("source"), padding=10)
        reg("source", conn)
        conn.pack(fill=tk.X, pady=(0, 8))
        self.url = tk.StringVar()
        self.out = tk.StringVar()
        self.proxy = tk.StringVar()

        self._row(conn, "url", self.url, 0, browse=False)
        self._row(conn, "save", self.out, 1, browse=True)
        self._row(conn, "proxy", self.proxy, 2, placeholder_key="proxyPh")

        # --- options frame
        opt = ttk.LabelFrame(main, text=self.t("options"), padding=10)
        reg("options", opt)
        opt.pack(fill=tk.X, pady=(0, 8))
        self.workers = tk.IntVar(value=default_workers())
        self.chunk = tk.StringVar(value="8m")
        self.timeout = tk.StringVar(value="60")
        self.retries = tk.IntVar(value=5)
        self.resume = tk.BooleanVar(value=True)
        self.sha256 = tk.StringVar()
        self.insecure = tk.BooleanVar(value=False)
        self.repair = tk.BooleanVar(value=False)

        reg("workers", ttk.Label(opt, text=self.t("workers"))).grid(row=0, column=0, sticky="w", padx=(0, 4))
        ttk.Spinbox(opt, from_=1, to=64, width=5, textvariable=self.workers).grid(row=0, column=1, sticky="w")
        reg("chunk", ttk.Label(opt, text=self.t("chunk"))).grid(row=0, column=2, sticky="w", padx=(12, 4))
        ttk.Combobox(opt, values=["1m", "4m", "8m", "16m", "32m"], width=6,
                     textvariable=self.chunk).grid(row=0, column=3, sticky="w")
        reg("timeout", ttk.Label(opt, text=self.t("timeout"))).grid(row=0, column=4, sticky="w", padx=(12, 4))
        ttk.Spinbox(opt, from_=5, to=600, width=6, textvariable=self.timeout).grid(row=0, column=5, sticky="w")
        reg("retries", ttk.Label(opt, text=self.t("retries"))).grid(row=0, column=6, sticky="w", padx=(12, 4))
        ttk.Spinbox(opt, from_=0, to=20, width=5, textvariable=self.retries).grid(row=0, column=7, sticky="w")

        reg("resume", ttk.Checkbutton(opt, text=self.t("resume"), variable=self.resume)).grid(
            row=1, column=0, columnspan=2, sticky="w", pady=(8, 0))
        reg("repair", ttk.Checkbutton(opt, text=self.t("repair"), variable=self.repair)).grid(
            row=1, column=2, columnspan=2, sticky="w", pady=(8, 0))
        reg("insecure", ttk.Checkbutton(opt, text=self.t("insecure"), variable=self.insecure)).grid(
            row=1, column=4, columnspan=2, sticky="w", pady=(8, 0))
        reg("sha", ttk.Label(opt, text=self.t("sha"))).grid(row=2, column=0, sticky="w", pady=(8, 0))
        ttk.Entry(opt, textvariable=self.sha256, width=70).grid(row=2, column=1, columnspan=7,
                                                                sticky="ew", pady=(8, 0))
        opt.columnconfigure(7, weight=1)

        # --- progress
        prog = ttk.LabelFrame(main, text=self.t("progress"), padding=10)
        reg("progress", prog)
        prog.pack(fill=tk.X, pady=(0, 8))
        self.pb = ttk.Progressbar(prog, mode="determinate", maximum=100)
        self.pb.pack(fill=tk.X)
        self.status = tk.StringVar(value=self.t("ready"))
        self.labels["ready"] = self.status
        ttk.Label(prog, textvariable=self.status, anchor="w").pack(fill=tk.X, pady=(6, 0))
        self.detail = tk.StringVar(value="")
        ttk.Label(prog, textvariable=self.detail, anchor="w", foreground="#666").pack(fill=tk.X)

        # --- buttons
        btns = ttk.Frame(main)
        btns.pack(fill=tk.X, pady=(0, 8))
        self.btn_dl = ttk.Button(btns, text=self.t("download"),
                                 command=self.start_download, style="Accent.TButton")
        reg("download", self.btn_dl)
        self.btn_dl.pack(side=tk.LEFT, padx=(0, 6))
        self.btn_info = ttk.Button(btns, text=self.t("info"), command=self.start_info)
        reg("info", self.btn_info)
        self.btn_info.pack(side=tk.LEFT, padx=(0, 6))
        self.btn_verify = ttk.Button(btns, text=self.t("verify"), command=self.start_verify)
        reg("verify", self.btn_verify)
        self.btn_verify.pack(side=tk.LEFT, padx=(0, 6))
        self.btn_cancel = ttk.Button(btns, text=self.t("stop"),
                                     command=self.cancel, state=tk.DISABLED)
        reg("stop", self.btn_cancel)
        self.btn_cancel.pack(side=tk.LEFT)

        # --- log
        logf = ttk.LabelFrame(main, text=self.t("logs"), padding=6)
        reg("logs", logf)
        logf.pack(fill=tk.BOTH, expand=True)
        self.log = tk.Text(logf, height=10, wrap=tk.WORD, state=tk.DISABLED)
        sb = ttk.Scrollbar(logf, command=self.log.yview)
        self.log.configure(yscrollcommand=sb.set)
        self.log.pack(side=tk.LEFT, fill=tk.BOTH, expand=True)
        sb.pack(side=tk.RIGHT, fill=tk.Y)

    def _row(self, parent, key, var, row, browse=False, placeholder_key=""):
        reg = lambda k, w: (self.labels.__setitem__(k, w), w)[1]
        reg(key, ttk.Label(parent, text=self.t(key), width=10, anchor="w")).grid(
            row=row, column=0, sticky="w")
        entry = ttk.Entry(parent, textvariable=var, width=64)
        entry.grid(row=row, column=1, columnspan=2 if not browse else 1, sticky="ew")
        if placeholder_key:
            self._placeholders = getattr(self, "_placeholders", {})
            self._placeholders[placeholder_key] = entry
            entry.insert(0, self.t(placeholder_key))
            entry.configure(foreground="#999")
        if browse:
            reg("browse", ttk.Button(parent, text=self.t("browse"),
                                     command=self._pick_file, width=9)).grid(
                row=row, column=2, sticky="e", padx=(6, 0))
        parent.columnconfigure(1, weight=1)

    def _pick_file(self) -> None:
        path = filedialog.asksaveasfilename(title=self.t("saveAs"), initialfile="download.bin")
        if path:
            self.out.set(path)

    # ------------------------------------------------------------- events
    def _on_close(self) -> None:
        if self.busy:
            if not messagebox.askokcancel(self.t("exit"), self.t("exitMsg")):
                return
            self.cancel()
        self.root.destroy()

    def _set_busy(self, busy: bool) -> None:
        self.busy = busy
        state = tk.DISABLED if busy else tk.NORMAL
        for b in (self.btn_dl, self.btn_info, self.btn_verify):
            b.configure(state=state)
        self.btn_cancel.configure(state=tk.NORMAL if busy else tk.DISABLED)

    def cancel(self) -> None:
        if self.cancel_event is not None:
            self.cancel_event.set()
            self.status.set(self.t("cancelling"))

    def _log(self, msg: str) -> None:
        self.log.configure(state=tk.NORMAL)
        self.log.insert(tk.END, msg)
        self.log.see(tk.END)
        self.log.configure(state=tk.DISABLED)

    def _drain_queue(self) -> None:
        try:
            while True:
                kind, payload = self.q.get_nowait()
                if kind == "progress":
                    done, total, speed = payload
                    pct = (done / total * 100) if total else 0.0
                    self.pb["value"] = pct
                    self.detail.set("%s / %s   %s/s" % (
                        proxydl.human(done), proxydl.human(total), proxydl.human(speed)))
                elif kind == "status":
                    self.status.set(payload)
                elif kind == "log":
                    self._log(payload)
                elif kind == "done":
                    rc, msg = payload
                    self._set_busy(False)
                    self.pb["value"] = 100 if rc == 0 else self.pb["value"]
                    self.status.set(msg)
                    self._log("\n" + msg + "\n")
        except queue.Empty:
            pass
        self.root.after(80, self._drain_queue)

    # -------------------------------------------------------------- tasks
    def _args(self, mode: str) -> Optional[argparse.Namespace]:
        url = self.url.get().strip()
        if not url.startswith(("http://", "https://")):
            messagebox.showerror(self.t("errTitle"), self.t("errUrl"))
            return None
        out = self.out.get().strip()
        if mode in ("download", "verify") and not out:
            messagebox.showerror(self.t("errTitle"), self.t("errPath"))
            return None
        if mode == "download" and not out:
            out = os.path.basename(url.split("?", 1)[0]) or "download.bin"

        kwargs = dict(
            url=url, proxy=self.proxy.get().strip() or None,
            insecure=self.insecure.get(), timeout=float(self.timeout.get() or 60),
            retries=self.retries.get(),
        )
        if mode == "download":
            kwargs.update(
                output=out, workers=self.workers.get(), chunk=self.chunk.get(),
                no_resume=not self.resume.get(), no_parallel=False,
                sha256=self.sha256.get().strip() or None,
            )
        else:
            kwargs.update(
                file=out, workers=self.workers.get(), segment="4m",
                repair=self.repair.get(), sha256=self.sha256.get().strip() or None,
            )
        return argparse.Namespace(**kwargs)

    def _run(self, mode: str) -> None:
        args = self._args(mode)
        if args is None:
            return
        self._set_busy(True)
        self.pb["value"] = 0
        self.cancel_event = threading.Event()
        self._log("\n>>> %s %s\n" % (mode, args.url))
        ev = self.cancel_event
        q = self.q

        def on_update(done, total, speed):
            q.put(("progress", (done, total, speed)))

        class Tee:
            def __init__(self, q): self.q = q
            def write(self, s):
                if s and s.strip():
                    self.q.put(("log", s if s.endswith("\n") else s + "\n"))
            def flush(self): pass

        def work():
            old_out, old_err = sys.stdout, sys.stderr
            sys.stdout = sys.stderr = Tee(q)  # type: ignore[assignment]
            try:
                if mode == "download":
                    rc = proxydl.cmd_download(args, on_update=on_update, cancel_event=ev)
                elif mode == "verify":
                    rc = proxydl.cmd_verify(args, on_update=on_update, cancel_event=ev)
                else:
                    rc = proxydl.cmd_info(args)
            except Exception as exc:
                rc = 1
                q.put(("log", "错误: %s\n" % exc))
            finally:
                sys.stdout, sys.stderr = old_out, old_err
                label = {0: self.t("done"), 130: self.t("cancelled"),
                         1: self.t("failed"), 2: self.t("partial")}.get(rc, "exit %d" % rc)
                q.put(("done", (rc, label)))

        self.worker = threading.Thread(target=work, daemon=True)
        self.worker.start()

    def start_download(self) -> None:
        self._run("download")

    def start_verify(self) -> None:
        self._run("verify")

    def start_info(self) -> None:
        # info only needs URL; bypass the output-path check
        url = self.url.get().strip()
        if not url.startswith(("http://", "https://")):
            messagebox.showerror(self.t("errTitle"), self.t("errUrl"))
            return
        self._set_busy(True)
        self.cancel_event = threading.Event()
        q = self.q
        args = argparse.Namespace(
            url=url, proxy=self.proxy.get().strip() or None,
            insecure=self.insecure.get(), timeout=float(self.timeout.get() or 60),
            retries=self.retries.get(),
        )
        ev = self.cancel_event

        def work():
            old_out, old_err = sys.stdout, sys.stderr
            class Tee:
                def write(self, s):
                    if s and s.strip():
                        q.put(("log", s if s.endswith("\n") else s + "\n"))
                def flush(self): pass
            sys.stdout = sys.stderr = Tee()  # type: ignore[assignment]
            try:
                rc = proxydl.cmd_info(args)
            except Exception as exc:
                rc = 1
                q.put(("log", "错误: %s\n" % exc))
            finally:
                sys.stdout, sys.stderr = old_out, old_err
                q.put(("done", (rc, self.t("done") if rc == 0 else self.t("failed"))))
        threading.Thread(target=work, daemon=True).start()


def main() -> int:
    enable_dpi_awareness()
    root = tk.Tk()
    App(root)
    root.mainloop()
    return 0


if __name__ == "__main__":
    sys.exit(main())
