"""Resume state persistence: atomic JSON writes with throttling."""
from __future__ import annotations

import json
import os
import sys
import threading
import time

from pdl_core import STATE_SUFFIX, STATE_INTERVAL

def state_path(path: str) -> str:
    return path + STATE_SUFFIX


def load_state(path: str) -> Optional[dict]:
    try:
        with open(state_path(path), "r", encoding="utf-8") as fh:
            return json.load(fh)
    except (OSError, ValueError):
        return None


def save_state(path: str, state: dict) -> None:
    tmp = state_path(path) + ".tmp"
    with open(tmp, "w", encoding="utf-8") as fh:
        json.dump(state, fh, separators=(",", ":"))
    os.replace(tmp, state_path(path))


def clear_state(path: str) -> None:
    try:
        os.remove(state_path(path))
    except OSError:
        pass


class StateWriter:
    """Throttled, thread-safe progress journal. At most 1 write/sec."""

    def __init__(self, path: str, meta: dict, interval: float = STATE_INTERVAL):
        self.path = path
        self.meta = dict(meta)
        self.interval = interval
        self.done: set = set(meta.get("done", []))
        self._lock = threading.Lock()
        self._last = 0.0

    def mark(self, index: int) -> None:
        with self._lock:
            self.done.add(index)
            now = time.time()
            if now - self._last >= self.interval:
                self._flush()

    def _flush(self) -> None:
        payload = dict(self.meta)
        payload["done"] = sorted(self.done)
        try:
            save_state(self.path, payload)
            self._last = time.time()
        except OSError as exc:
            sys.stderr.write("\n  warning: could not save progress state: %s\n" % exc)

    def flush(self) -> None:
        with self._lock:
            self._flush()

