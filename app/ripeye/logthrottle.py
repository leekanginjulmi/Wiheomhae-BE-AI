"""같은 종류의 로그를 시간 창당 처음 N건만 남기고 나머지는 요약한다.

401처럼 인증 없는 요청이 몰리면 요청마다 한 줄씩 늘어나는 로그를 억제하기 위한 것이다.
409·번들 검증 실패처럼 증거로 쓰이는 로그에는 쓰지 않는다.
"""

import logging
import threading
import time
from collections.abc import Callable
from dataclasses import dataclass


@dataclass
class _Window:
    start: float
    emitted: int = 0
    suppressed: int = 0


class WindowThrottle:
    def __init__(
        self,
        limit: int = 5,
        window_s: float = 60.0,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        self.limit = limit
        self.window_s = window_s
        self._clock = clock
        self._lock = threading.Lock()
        self._windows: dict[str, _Window] = {}

    def warning(self, logger: logging.Logger, key: str, msg: str, *args: object) -> None:
        """key별로 창당 limit건까지 기록하고, 창이 바뀌면 suppressed 요약을 한 줄 남긴다."""
        now = self._clock()
        summary = 0
        emit = False
        with self._lock:
            w = self._windows.get(key)
            if w is None or now - w.start >= self.window_s:
                summary = w.suppressed if w else 0
                w = self._windows[key] = _Window(start=now)
            if w.emitted < self.limit:
                w.emitted += 1
                emit = True
            else:
                w.suppressed += 1
        if summary:
            logger.warning("%s: suppressed %d", key, summary)
        if emit:
            logger.warning(msg, *args)

    def flush(self, logger: logging.Logger) -> None:
        """종료 시 아직 남은 suppressed 요약을 기록한다."""
        with self._lock:
            pending = {k: w.suppressed for k, w in self._windows.items() if w.suppressed}
            self._windows.clear()
        for key, n in pending.items():
            logger.warning("%s: suppressed %d", key, n)

    def reset(self) -> None:
        with self._lock:
            self._windows.clear()
