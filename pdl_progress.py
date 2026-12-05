"""Progress reporting with EMA speed and optional UI callback."""
from __future__ import annotations

import sys
import threading
import time
from dataclasses import dataclass, field
from typing import Optional

from pdl_core import human

@dataclass
class Progress:
    total: int
    done: int = 0
    start: float = field(default_factory=time.time)
    _lock: threading.Lock = field(default_factory=threading.Lock, repr=False)
    _last_render: float = 0.0
    _speed: float = 0.0
    _last_t: float = field(default_factory=time.time, repr=False)
    _last_done: int = 0
    listener: object = field(default=None, repr=False)  # optional on_update(done,total,speed)
    quiet: bool = False  # True = no stderr progress rendering (UI owns progress)

    def add(self, n: int) -> None:
        with self._lock:
            self.done += n

    def reset(self, done: int) -> None:
        """Reset clock/counters after initialising resumed bytes."""
        with self._lock:
            self.done = done
            self._last_done = done
            self._last_t = time.time()
            self.start = self._last_t
            self._speed = 0.0

    def render(self, force: bool = False) -> None:
        now = time.time()
        with self._lock:
            if not force and now - self._last_render < 0.15:
                return
            self._last_render = now
            done = self.done
            dt = now - self._last_t
            if dt >= 0.1:
                instant = (done - self._last_done) / dt
                alpha = min(1.0, dt / (dt + 2.0))  # ~2s EMA time constant
                self._speed = (
                    self._speed + alpha * (instant - self._speed)
                    if self._speed else instant
                )
                self._last_done = done
                self._last_t = now
            speed = self._speed
            elapsed = now - self.start
        if self.listener is not None:
            try:
                self.listener(done, self.total, speed)
            except Exception:
                pass  # a broken UI listener must never kill the download
        if self.quiet:
            return  # UI has the progress bar; avoid flooding stderr / job logs
        pct = (done / self.total * 100) if self.total else 0.0
        filled = max(0, min(40, int(pct * 0.4)))
        bar = "[" + "#" * filled + "-" * (40 - filled) + "]"
        eta = ""
        if speed > 0 and self.total > done:
            secs = int((self.total - done) / speed)
            eta = " eta %02d:%02d" % (secs // 60, secs % 60)
        sys.stderr.write(
            "\r  %5.1f%% %s %s/%s  %s/s%s   "
            % (pct, bar, human(done), human(self.total), human(speed), eta)
        )
        sys.stderr.flush()

    def finish(self) -> None:
        if self.quiet:
            return
        self.render(force=True)
        sys.stderr.write("\n")
        sys.stderr.flush()


def _reporter(progress: "Progress", stop: threading.Event) -> None:
    while not stop.is_set():
        progress.render()
        stop.wait(0.2)

