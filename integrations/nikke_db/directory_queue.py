# SPDX-License-Identifier: GPL-3.0-or-later
"""官方目录水位与本地核验账本。调用方持 MetadataRefresh.lock，只有一个写者。"""

from __future__ import annotations

from itertools import islice
import json
import logging
from math import isfinite
from pathlib import Path
import re

from .index_view import write_index

logger = logging.getLogger("nikke.nikke_db")


class DirectoryRefreshQueue:
    """每个网络轮次可供整批身份共用；保存未读快照，重启后只做本地续查。"""

    # 与上游目录解析器的单份有效索引上限一致，拒绝整份超限目录，不推进水位。
    MAX_IDS = 20_000
    MAX_BYTES = 4 * 1024 * 1024

    def __init__(self, path: Path | None, valid, max_rounds: int):
        self.path = path
        self.baseline: frozenset[str] | None = None
        self.rounds: dict[str, int] = {}
        self.unchecked: dict[str, None] = {}
        self.next_at = self.server_at = 0.0  # 持久化用 UTC 秒，不保存单调时钟读数。
        self.revision = None
        self.unverified = self.unpublished = 0
        self.over_capacity = False
        self.durable = True
        if path is None:
            return
        try:
            with path.open("rb") as stream:
                data = stream.read(self.MAX_BYTES + 1)
            if len(data) > self.MAX_BYTES:
                raise ValueError("目录复查账本超限")
            value = json.loads(data.decode("utf-8"))
            if not isinstance(value, dict) or value.get("schema") != 1:
                raise ValueError("未知的元数据复查账本格式")
            baseline = value["baseline"]
            rows = value["pending"]
            if not isinstance(baseline, list) or len(baseline) > self.MAX_IDS or not all(valid(k) for k in baseline):
                raise ValueError("无效的目录水位")
            if not isinstance(rows, list) or len(rows) > self.MAX_IDS:
                raise ValueError("无效的目录待查项")
            rounds, unchecked = {}, {}
            for key, count, check in rows:
                if (not valid(key) or key in rounds or type(count) is not int or not 0 <= count <= max_rounds
                        or type(check) is not bool or (count == max_rounds and not check)
                        or (not count and check)):
                    raise ValueError("无效的复查轮数")
                rounds[key] = count
                if check:
                    unchecked[key] = None
            next_at, server_at = value["next_at"], value["server_at"]
            if not all(type(v) in (int, float) and isfinite(v) and v >= 0 for v in (next_at, server_at)):
                raise ValueError("无效的复查时间戳")
            revision = value["revision"]
            if revision is not None and (not isinstance(revision, str) or not re.fullmatch(r"[a-f0-9]{40}", revision)):
                raise ValueError("无效的文件树快照标记")
            unverified = value["unverified"]
            unpublished = value.get("unpublished", 0)
            if not all(type(n) is int and n >= 0 for n in (unverified, unpublished)):
                raise ValueError("无效的复查计数")
            self.revision, self.unverified, self.unpublished = revision, unverified, unpublished
            self.baseline = frozenset(baseline) if baseline else None
            self.rounds, self.unchecked = rounds, unchecked
            self.next_at, self.server_at = next_at, server_at
        except FileNotFoundError:
            pass
        except (OSError, UnicodeError, ValueError, TypeError, KeyError, OverflowError):
            self.durable = False
            logger.warning("目录复查账本不可用，将从下一份有效目录建立基线")

    def save(self):
        if self.path is None:
            return True
        try:
            write_index(self.path, {
                "schema": 1,
                "baseline": sorted(self.baseline or ()),
                "pending": [(k, count, k in self.unchecked) for k, count in self.rounds.items()],
                "next_at": self.next_at, "server_at": self.server_at,
                "revision": self.revision, "unverified": self.unverified, "unpublished": self.unpublished,
            }, None)
            self.durable = True
            return True
        except OSError:
            # 本次不能持久化时保留内存工作；后续目录/调度变化会再试，不妨碍已有角色读取。
            self.durable = False
            logger.warning("目录复查进度暂未写入缓存")
            return False

    def observe(self, ids):
        if len(ids) > self.MAX_IDS:
            self.over_capacity = True
            return False
        if self.baseline == ids:
            self.over_capacity = False
            return False
        added = sorted(ids - self.baseline) if self.baseline is not None else []
        if len(self.rounds.keys() | set(added)) > self.MAX_IDS:
            self.over_capacity = True
            return False
        self.over_capacity = False
        for key in added:
            self.rounds.setdefault(key, 0)
        self.baseline = ids
        self.save()  # 目录水位和全部新增身份一起原子发布，不留“先更新水位”的空隙。
        return bool(added)

    def begin_round(self, next_at):
        previous = self.next_at, self.revision
        self.next_at, self.revision = next_at, None
        for key in self.rounds:
            self.rounds[key] += 1
            self.unchecked[key] = None
        if self.save() or not self.rounds:
            return True
        # 自动目录刷新必须先记账。若磁盘不可写，保留上次水位，不花费本轮请求或轮数。
        self.next_at, self.revision = previous
        self.unchecked.clear()
        for key in self.rounds:
            self.rounds[key] -= 1
        return False

    def batch(self, limit):
        return tuple(islice(self.unchecked, limit))

    def checked(self, results, max_rounds):
        for key, found in results:
            if key in self.unchecked:
                del self.unchecked[key]
                if found or self.rounds[key] >= max_rounds:
                    if found is None:
                        self.unverified += 1
                    elif not found:
                        self.unpublished += 1
                    del self.rounds[key]
