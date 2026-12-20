# SPDX-License-Identifier: GPL-3.0-or-later
"""两个素材源共用一个异步复查预算；不下载立绘、也不为每条消息启动线程。"""

from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from email.utils import parsedate_to_datetime
import re
from threading import Lock

import httpx


@dataclass(slots=True)
class _Pending:
    # None 表示被上游暂停，保留到下一次实际获准的复查；新查询不重置轮数。
    expires_at: float | None
    rounds: int = 0


class MetadataRefresh:
    INTERVAL = 120.0
    WINDOW = 300.0
    LIMIT = 32
    MAX_ROUNDS = 3

    def __init__(self, clock, wall):
        self.clock, self.wall = clock, wall
        self.lock = Lock()
        self.closed = False
        self.executor = self.future = None
        self.after = self.server_after = 0.0
        self.pending: dict[str, _Pending] = {}
        self.directory = None
        self.last = {}
        self.sources = {
            k: dict(
                attempt_at=None,
                fetched_at=None,
                result="not_attempted",
                last_read="none",
                attempts=0,
            )
            for k in ("index", "tree")
        }

    @staticmethod
    def valid(key):
        return (
            isinstance(key, str)
            and re.fullmatch(r"c[0-9]{1,12}(?:_[0-9]{1,12})?", key) is not None
        )

    def note_directory(self, ids, callback):
        ids = frozenset(k for k in ids if self.valid(k))
        if not ids:
            return None
        with self.lock:
            previous, self.directory = self.directory, ids
        return (
            self.submit(sorted(ids - previous)[: self.LIMIT], callback)
            if previous is not None and ids - previous
            else None
        )

    def submit(self, ids, callback):
        """最多 32 个待查身份；限流等待不消耗时间窗口，实际复查仍有轮数上限。"""
        with self.lock:
            if self.closed:
                return None
            now = self.clock()
            busy = self.future is not None and not self.future.done()
            if not busy:
                self.pending = {
                    k: item for k, item in self.pending.items()
                    if item.rounds < self.MAX_ROUNDS
                    and (item.expires_at is None or now < item.expires_at)
                }
            for key in ids:
                if len(self.pending) >= self.LIMIT:
                    break
                if self.valid(key):
                    expiry = None if now < self.server_after else now + self.WINDOW
                    self.pending.setdefault(key, _Pending(expiry))
            if not self.pending:
                return None
            if busy:
                return self.future
            if now < max(self.after, self.server_after):
                return None
            self.after = now + self.INTERVAL
            for item in self.pending.values():
                if item.expires_at is None:
                    item.expires_at = now + self.WINDOW
                item.rounds += 1
            if self.executor is None:
                self.executor = ThreadPoolExecutor(
                    1, thread_name_prefix="nikke-metadata"
                )
            self.future = self.executor.submit(callback)
            return self.future

    def targets(self):
        with self.lock:
            return tuple(self.pending)

    def ready(self, keys):
        with self.lock:
            for key in keys:
                self.pending.pop(key, None)

    def begin(self, source, force):
        with self.lock:
            now = self.clock()
            if (
                self.closed
                or now < self.server_after
                or (
                    force
                    and source in self.last
                    and now - self.last[source] < self.INTERVAL
                )
            ):
                return False
            self.last[source] = now
            row = self.sources[source]
            row.update(
                attempt_at=self.wall(), result="fetching", attempts=row["attempts"] + 1
            )
            return True

    def read(self, source, origin, stamp=None):
        with self.lock:
            row = self.sources[source]
            row["last_read"] = origin
            if row["fetched_at"] is None and stamp:
                row["fetched_at"] = stamp

    def done(self, source, exc=None):
        with self.lock:
            row = self.sources[source]
            if exc is None:
                row.update(
                    fetched_at=self.wall(), result="fetched", last_read="network"
                )
            elif (
                isinstance(exc, httpx.HTTPStatusError)
                and exc.response.status_code == 429
            ):
                raw = exc.response.headers.get("Retry-After", "").strip()
                delay = 300
                try:
                    value = (
                        int(raw)
                        if raw.isascii() and raw.isdigit() and len(raw) <= 12
                        else parsedate_to_datetime(raw).timestamp() - self.wall()
                    )
                    delay = max(delay, value)
                except (ValueError, TypeError, OverflowError, OSError):
                    pass
                now = self.clock()
                self.server_after = max(self.server_after, now + delay)
                # 下次调度即使略晚于 Retry-After 也不能丢这批；以前已过期的闲置项不复活。
                busy = self.future is not None and not self.future.done()
                for item in self.pending.values():
                    if busy or item.expires_at is None or now < item.expires_at:
                        item.expires_at = None
                row["result"] = "rate_limited"
            else:
                row["result"] = type(exc).__name__

    def status(self):
        with self.lock:
            return {
                "sources": {k: dict(v) for k, v in self.sources.items()},
                "retry_in": max(0, max(self.after, self.server_after) - self.clock()),
                "pending": len(self.pending),
                "in_flight": self.future is not None and not self.future.done(),
            }

    def close(self):
        with self.lock:
            self.closed = True
            self.pending.clear()
            executor = self.executor
        if executor is not None:
            executor.shutdown(wait=True, cancel_futures=True)
