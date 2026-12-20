# SPDX-License-Identifier: GPL-3.0-or-later
"""两个素材源共用一个异步复查预算；不下载立绘、也不为每条消息启动线程。"""

from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from email.utils import parsedate_to_datetime
import re
from threading import Lock

import httpx

from .directory_queue import DirectoryRefreshQueue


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

    def __init__(self, clock, wall, *, journal=None):
        self.clock, self.wall = clock, wall
        self.lock = Lock()
        self.closed = False
        self.executor = self.future = None
        self.directory = DirectoryRefreshQueue(journal, self.valid, self.MAX_ROUNDS)
        self.after = self.clock() + max(0, self.directory.next_at - self.wall())
        self.server_after = self.clock() + max(0, self.directory.server_at - self.wall())
        self.pending: dict[str, _Pending] = {}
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
        snapshot = set()
        for key in ids:
            if self.valid(key):
                snapshot.add(key)
                if len(snapshot) > self.directory.MAX_IDS:
                    break
        with self.lock:
            if self.closed or not snapshot or not self.directory.observe(frozenset(snapshot)):
                return None
        return self.submit((), callback)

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
            if not self.pending and not self.directory.rounds:
                return None
            if busy:
                return self.future
            # 断点恢复只读上次已取回的树，不因待查身份多而把一次请求拆成多次请求。
            local_only = bool(self.directory.unchecked)
            if not local_only:
                if now < max(self.after, self.server_after):
                    return None
                self.after = now + self.INTERVAL
                if not self.directory.begin_round(self.wall() + self.INTERVAL):
                    return None
                for item in self.pending.values():
                    if item.expires_at is None:
                        item.expires_at = now + self.WINDOW
                    item.rounds += 1
            if self.executor is None:
                self.executor = ThreadPoolExecutor(
                    1, thread_name_prefix="nikke-metadata"
                )
            self.future = self.executor.submit(callback, local_only)
            return self.future

    def targets(self):
        with self.lock:
            return tuple(self.pending)

    def ready(self, keys):
        with self.lock:
            for key in keys:
                self.pending.pop(key, None)

    def directory_batch(self):
        with self.lock:
            return self.directory.revision, self.directory.batch(self.LIMIT)

    def directory_checked(self, results):
        with self.lock:
            self.directory.checked(results, self.MAX_ROUNDS)

    def checkpoint_directory(self):
        with self.lock:
            self.directory.save()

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

    def done(self, source, exc=None, *, revision=None):
        with self.lock:
            row = self.sources[source]
            if exc is None:
                row.update(
                    fetched_at=self.wall(), result="fetched", last_read="network"
                )
                if source == "tree" and revision and self.directory.unchecked and self.directory.revision is None:
                    # 只有完整校验、成功发布到磁盘的树才可作为本轮“缺失”的证据。
                    self.directory.revision = revision
                    self.directory.save()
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
                self.directory.server_at = self.wall() + self.server_after - now
                self.directory.save()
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
            total = len(self.directory.rounds) + sum(k not in self.directory.rounds for k in self.pending)
            return {
                "sources": {k: dict(v) for k, v in self.sources.items()},
                "retry_in": max(0, max(self.after, self.server_after) - self.clock()),
                "pending": min(self.LIMIT, total),
                "backlog": max(0, total - self.LIMIT),
                "directory_unverified": self.directory.unverified,
                "directory_unpublished": self.directory.unpublished,
                "directory_over_capacity": self.directory.over_capacity,
                "directory_durable": self.directory.durable,
                "in_flight": self.future is not None and not self.future.done(),
            }

    def close(self):
        with self.lock:
            self.closed = True
            self.pending.clear()
            executor = self.executor
        if executor is not None:
            executor.shutdown(wait=True, cancel_futures=True)
