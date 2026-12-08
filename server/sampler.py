"""Background sampler: keeps a short metrics history per app.

Every `interval` seconds it records one metrics sample for every app.
Only the last `maxlen` samples are kept (30 x 10 s = about 5 minutes),
so "normal" keeps rolling forward. History lives in memory only.
"""

import logging
import threading
from collections import deque
from typing import Callable

log = logging.getLogger("mcp-ops-agent.sampler")

INTERVAL_S = 10
MAXLEN = 30


class Sampler:
    def __init__(self, collect: Callable[[], dict[str, dict]],
                 interval: float = INTERVAL_S, maxlen: int = MAXLEN):
        self._collect = collect  # returns {app_name: metrics_dict}
        self._interval = interval
        self._maxlen = maxlen
        self._history: dict[str, deque] = {}
        self._lock = threading.Lock()
        self._stop = threading.Event()
        self._thread: threading.Thread | None = None

    def tick(self) -> None:
        """Take one sample of every app. Errors are logged, never raised."""
        try:
            samples = self._collect()
        except Exception as e:  # Docker down, container gone, ...
            log.warning("sampling failed: %s", e)
            return
        with self._lock:
            for app, metrics in samples.items():
                self._history.setdefault(app, deque(maxlen=self._maxlen)).append(metrics)

    def history(self, app: str) -> list[dict]:
        """Copy of the samples recorded so far for `app` (oldest first)."""
        with self._lock:
            return list(self._history.get(app, ()))

    def start(self) -> None:
        self._thread = threading.Thread(target=self._run, name="sampler", daemon=True)
        self._thread.start()

    def stop(self) -> None:
        self._stop.set()
        if self._thread:
            self._thread.join(timeout=self._interval + 5)

    def _run(self) -> None:
        while not self._stop.is_set():
            self.tick()
            self._stop.wait(self._interval)  # sleeps, but wakes at once on stop()
