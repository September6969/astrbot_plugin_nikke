# SPDX-License-Identifier: GPL-3.0-or-later
"""把只读新闻、视频与日程来源汇集为同一轮订阅快照。"""

from __future__ import annotations

import logging
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from typing import Any, Callable, Mapping, Protocol

from .delivery import aware

logger = logging.getLogger(f"{__package__}.feeds")

KINDS: dict[str, str] = {"news": "新闻", "video": "视频", "schedule": "日程"}


class FeedUnavailable(RuntimeError):
    """某一类上游来源当前不可用。"""


@dataclass(frozen=True, slots=True)
class FeedItem:
    """一条可投递的新闻/视频/日程记录。"""

    kind: str
    entity_id: str
    version: int
    title: str
    url: str
    published_at: str

    def __post_init__(self) -> None:
        if self.kind not in KINDS:
            raise ValueError(f"未知订阅类型：{self.kind}")
        if not str(self.entity_id).strip() or not str(self.title).strip():
            raise ValueError("订阅记录缺少身份或标题")
        if isinstance(self.version, bool) or not isinstance(self.version, int) or self.version < 1:
            raise ValueError("订阅记录版本必须是正整数")
        aware(self.published_at)

    @property
    def baseline_key(self) -> str:
        return f"{self.kind}:{self.entity_id}"


class FeedCatalogPort(Protocol):
    """从现有仓储/快照读取三类记录。"""

    def items(self, *, now: datetime) -> tuple[FeedItem, ...]: ...


class AnnouncementCatalog:
    """把公告仓储适配为“新闻”来源；不执行网络请求。"""

    def __init__(self, announcements: Any) -> None:
        self._announcements = announcements

    def items(self, *, now: datetime) -> tuple[FeedItem, ...]:
        if self._announcements is None:
            raise FeedUnavailable("公告仓储尚未就绪")
        records = self._announcements.list_announcements(limit=100)
        result: list[FeedItem] = []
        for record in records:
            content_id = getattr(record, "content_id", "")
            title = getattr(record, "title", "")
            url = getattr(record, "source_url", "") or ""
            published = getattr(record, "published_at", "")
            version = getattr(record, "content_version", 1)
            if not content_id or not title or not published:
                continue
            try:
                result.append(
                    FeedItem(
                        kind="news",
                        entity_id=str(content_id),
                        version=int(version),
                        title=str(title),
                        url=str(url),
                        published_at=str(published),
                    )
                )
            except (ValueError, TypeError):
                continue
        return tuple(result)


class ScheduleCatalog:
    """把当前日程快照适配为“日程”来源；只读取已冻结快照。"""

    def __init__(self, calendar: Any, clock: Callable[[], datetime] | None = None) -> None:
        self._calendar = calendar
        self._clock = clock or (lambda: datetime.now(timezone.utc))

    def items(self, *, now: datetime) -> tuple[FeedItem, ...]:
        if self._calendar is None:
            raise FeedUnavailable("日程服务尚未就绪")
        snapshot = self._calendar.query_schedule(now=now)
        if not snapshot.service_available:
            raise FeedUnavailable("日程服务尚未就绪")
        if not snapshot.has_snapshot:
            raise FeedUnavailable("日程快照尚未就绪")
        context = snapshot.context
        result: list[FeedItem] = []
        for event in context.events:
            event_id = str(
                getattr(event, "id", "")
                or getattr(event, "identity_key", "")
                or getattr(event, "event_id", "")
            )
            title = str(getattr(event, "title", "") or "")
            start = getattr(event, "start_at", None)
            if not event_id or not title or not isinstance(start, datetime):
                continue
            if start < now - timedelta(days=1):
                continue
            result.append(
                FeedItem(
                    kind="schedule",
                    entity_id=event_id,
                    version=int(getattr(event, "version", 1) or 1),
                    title=title,
                    url=str(getattr(event, "detail_url", "") or ""),
                    published_at=now.astimezone(timezone.utc).isoformat(),
                )
            )
        return tuple(result)


class VideoCatalog:
    """官方频道 Atom 视频来源；只读热缓存，由后台调度刷新。"""

    def __init__(self, source: Any) -> None:
        self._source = source

    def items(self, *, now: datetime) -> tuple[FeedItem, ...]:
        cached = tuple(self._source.cached_items)
        if cached:
            return cached
        reason = getattr(self._source, "last_error", "") or "尚未完成首次同步"
        raise FeedUnavailable(f"官方视频来源暂不可用（{reason}）")

    async def refresh(self, *, now: datetime) -> None:
        await self._source.refresh(now=now)


class FeedCatalog:
    """组合三类来源；单类失败不影响其他已支持类型。"""

    def __init__(self, catalogs: Mapping[str, FeedCatalogPort]) -> None:
        self._catalogs = dict(catalogs)
        self.last_unavailable: dict[str, str] = {}

    async def refresh(self, *, now: datetime) -> None:
        """在后台调度中刷新可拉取的异步来源；单类失败不影响其他类型。"""
        for kind in KINDS:
            catalog = self._catalogs.get(kind)
            refresh = getattr(catalog, "refresh", None)
            if not callable(refresh):
                continue
            try:
                await refresh(now=now)
            except Exception as exc:
                self.last_unavailable[kind] = f"来源读取失败（{type(exc).__name__}）"
                logger.warning("[NIKKE] %s 订阅来源刷新失败：%s", KINDS[kind], type(exc).__name__)

    def items(self, *, now: datetime) -> tuple[FeedItem, ...]:
        self.last_unavailable = {}
        collected: list[FeedItem] = []
        for kind in KINDS:
            catalog = self._catalogs.get(kind)
            if catalog is None:
                self.last_unavailable[kind] = "未装配来源"
                continue
            try:
                collected.extend(catalog.items(now=now))
            except FeedUnavailable as exc:
                self.last_unavailable[kind] = str(exc)
            except Exception as exc:  # 上游异常不能拖垮订阅/调度
                logger.warning("[NIKKE] %s 订阅来源读取失败：%s", KINDS[kind], type(exc).__name__)
                self.last_unavailable[kind] = "来源读取失败"
        best: dict[tuple[str, str], FeedItem] = {}
        for item in collected:
            key = (item.kind, item.entity_id)
            current = best.get(key)
            if current is None or item.version > current.version:
                best[key] = item
        return tuple(best.values())


@dataclass(frozen=True, slots=True)
class FeedSnapshot:
    """一次读取的分组条目与不可用类型；空列表不代表来源故障。"""

    items_by_kind: Mapping[str, tuple[FeedItem, ...]]
    unavailable: frozenset[str]


def read_snapshot(catalog: FeedCatalog, *, now: datetime) -> FeedSnapshot:
    """同时交付条目与对应的可用性；命令和调度按同一规则处理失败。"""
    try:
        items = catalog.items(now=now)
    except Exception:
        return FeedSnapshot({}, frozenset(KINDS))
    by_kind: dict[str, list[FeedItem]] = {}
    for item in items:
        by_kind.setdefault(item.kind, []).append(item)
    return FeedSnapshot(
        {kind: tuple(rows) for kind, rows in by_kind.items()},
        frozenset(getattr(catalog, "last_unavailable", {})),
    )
