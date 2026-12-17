# SPDX-License-Identifier: GPL-3.0-or-later
"""按轮次准备日程刷新，原子发布内存并维护各来源的最后可用数据。"""

from __future__ import annotations

import asyncio
import logging
from copy import deepcopy
from dataclasses import dataclass, field, replace
from datetime import datetime, timezone
from typing import Any

from ...core.privacy import safe_exception_message
from .canonical_models import CanonicalEvent, FetchOutcome, ResponseMode, SourceHealth
from .merge import _ActivitiesDict
from .models import CalendarActivity
from .schedule_adapters import BaseScheduleAdapter, FetchResult

logger = logging.getLogger("nikke.schedule.refresh")


@dataclass
class _RefreshBatch:
    """未发布的一批来源数据；等待或取消时读方始终看上一轮。"""

    attempted_at: datetime
    datasets: dict[str, list[CanonicalEvent]]
    health: dict[str, SourceHealth]
    warnings: list[str] = field(default_factory=list)
    has_fresh_data: bool = False

    @classmethod
    def start(cls, service: Any) -> _RefreshBatch:
        return cls(
            datetime.now(timezone.utc),
            dict(service._source_datasets),
            {source: replace(health) for source, health in service._source_health.items()},
        )

    def apply(self, adapter: BaseScheduleAdapter, result: FetchResult) -> None:
        source = adapter.source_name
        mode = getattr(adapter, "response_mode", ResponseMode.COMPLETE_SNAPSHOT)
        contributes = getattr(adapter, "contributes_to_freshness", True)
        health = self.health.setdefault(source, SourceHealth(source=source))
        health.last_attempt_at = self.attempted_at
        health.last_outcome = result.outcome.value

        complete = result.completeness == "COMPLETE"
        replace_snapshot = complete and (mode == ResponseMode.COMPLETE_SNAPSHOT or source == "manual")

        if result.outcome == FetchOutcome.NOT_MODIFIED:
            if source not in self.datasets:
                self._fail(health, "来源未返回新数据，本地没有可用快照")
                return
        elif result.outcome in (FetchOutcome.SUCCESS_DATA, FetchOutcome.SUCCESS_EMPTY):
            health.completeness = result.completeness
            if not complete:
                self.warnings.append(f"{source}: 数据范围不完整，保留未验证的旧记录")
            rows = result.events if result.outcome == FetchOutcome.SUCCESS_DATA else []
            if replace_snapshot:
                self.datasets[source] = deepcopy(rows)
            elif rows or (not complete and source in self.datasets):
                # 旧记录只在事先复制后标记；不能写回仍在线的上一版。
                retained = {event.id: deepcopy(event) for event in self.datasets.get(source, [])}
                if not complete:
                    for event in retained.values():
                        event.metadata["source_stale"] = True
                retained.update((event.id, deepcopy(event)) for event in rows)
                self.datasets[source] = list(retained.values())
            if not complete and not rows:
                return
        else:
            self._fail(health, result.error_message or result.outcome.value)
            return

        # 无基线的增量空响应或范围未知的空响应不能把未就绪标为成功。
        if source not in self.datasets:
            if complete:
                self.warnings.append(f"{source}: 本地没有可用于增量更新的日程")
            return

        health.last_success_at = result.observed_at
        health.consecutive_failures = 0
        health.last_error_type = ""
        self.has_fresh_data = self.has_fresh_data or contributes

    def _fail(self, health: SourceHealth, reason: str) -> None:
        health.consecutive_failures += 1
        health.last_error_type = reason
        self.warnings.append(f"{health.source}: {reason}")
        logger.warning("[NIKKE] 数据源 %s 同步失败，保留历史快照: %s", health.source, reason)


async def _fetch(adapter: BaseScheduleAdapter) -> FetchResult:
    source = adapter.source_name
    mode = getattr(adapter, "response_mode", ResponseMode.COMPLETE_SNAPSHOT)
    try:
        read_result = getattr(adapter, "fetch_result", None)
        result = await read_result() if callable(read_result) else None
        if not isinstance(result, FetchResult):
            rows = await adapter.fetch()
            result = FetchResult(
                FetchOutcome.SUCCESS_DATA if rows else FetchOutcome.SUCCESS_EMPTY,
                events=rows, source=source, response_mode=mode,
            )
        if result.outcome == FetchOutcome.SUCCESS_DATA and (
            not isinstance(result.events, list)
            or any(not isinstance(event, CanonicalEvent) for event in result.events)
        ):
            raise ValueError("数据源返回了无法识别的活动")
        return result
    except Exception as exc:
        return FetchResult(
            FetchOutcome.REQUEST_FAILED, source=source,
            error_message=safe_exception_message(exc), response_mode=mode,
        )


class CalendarRefreshCoordinator:

    @staticmethod
    async def refresh_schedule_data(service: Any) -> tuple[bool, str]:
        """共享后台刷新；单个查询者取消不会中断其他查询者。"""
        async def run():
            async with service._sync_lock:
                return await service._refresh_schedule_data()

        if service._task_factory is None:
            return await run()

        task = service._refresh_task
        if task is None or task.done():
            task = service._task_factory(run())
            if task is None:
                return False, "服务正在关闭"
            service._refresh_task = task
            # 即使所有等待者离开，也消费后台异常，任务由运行时统一回收。
            task.add_done_callback(lambda done: None if done.cancelled() else done.exception())
        return await asyncio.shield(task)

    @classmethod
    async def _refresh_schedule_data(cls, service: Any) -> tuple[bool, str]:
        batch = _RefreshBatch.start(service)
        try:
            for adapter in tuple(service.adapters):
                batch.apply(adapter, await _fetch(adapter))
            changed = cls._activate(service, batch)
        except Exception as exc:
            return cls._report_preparation_error(service, exc)
        return await cls._persist(service, changed=changed, usable=batch.has_fresh_data)

    @classmethod
    async def sync_from_source(cls, service: Any, fetcher: Any = None) -> tuple[bool, str]:
        """兼容入口没有显式来源时共享同一轮刷新，不重复排队请求。"""
        if fetcher is None:
            return await service.refresh_schedule_data()
        async with service._sync_lock:
            return await service._sync_from_source(fetcher)

    @classmethod
    async def _sync_from_source(cls, service: Any, fetcher: Any = None) -> tuple[bool, str]:
        if fetcher is None:
            return await service._refresh_schedule_data()

        try:
            res = fetcher.fetch() if hasattr(fetcher, "fetch") else fetcher()
            incoming = await res if asyncio.iscoroutine(res) else res
            if not isinstance(incoming, list):
                raise ValueError(f"数据源返回必须是列表: {type(incoming)}")

            canonical: list[CanonicalEvent] = []
            for item in incoming:
                if isinstance(item, CanonicalEvent):
                    canonical.append(deepcopy(item))
                elif isinstance(item, CalendarActivity):
                    canonical.append(CanonicalEvent.from_calendar_activity(item))
                else:
                    raise ValueError(f"未知活动类型: {type(item)}")

            batch = _RefreshBatch.start(service)
            batch.datasets["custom"] = canonical
            batch.health["custom"] = SourceHealth(
                source="custom", last_attempt_at=batch.attempted_at, last_success_at=batch.attempted_at,
                last_outcome=(FetchOutcome.SUCCESS_DATA if canonical else FetchOutcome.SUCCESS_EMPTY).value,
                completeness="COMPLETE",
            )
            batch.has_fresh_data = True
            report = getattr(fetcher, "last_scan", None)
            cls._activate(service, batch)
            service.last_sync_report = report
        except Exception as exc:
            return cls._report_preparation_error(service, exc)
        return await cls._persist(service, changed=True, usable=True)

    @staticmethod
    def _activate(service: Any, batch: _RefreshBatch) -> bool:
        """先准备全部投影、指纹、健康状态，再无等待地一并安装。"""
        # 最后读覆盖层，避免长耗时抓取先于管理员本地覆盖更新。
        overrides = service.manual_adapter.load_overrides()
        prepared = service.merge_policy.prepare_projection(batch.datasets, service._events, overrides)
        batch_hash = service._compute_batch_hash(list(prepared.events.values()))
        has_snapshot = bool(prepared.events) or batch.has_fresh_data or service.has_snapshot()
        changed = batch_hash != service._last_batch_hash or (has_snapshot and not service.has_snapshot())
        last_success_at = batch.attempted_at if batch.has_fresh_data else service.last_success_at
        freshness, coverage = service.merge_policy.evaluate_health(
            service.adapters, prepared.events, batch.datasets, batch.health, last_success_at, service.ttl_seconds,
        )
        state = replace(service.snapshot_state)
        state.activate_revisions(batch_hash, batch.datasets, batch.health)

        service._source_datasets = batch.datasets
        service._source_health = batch.health
        service._manual_overrides = overrides
        service._base_events = prepared.base_events
        service._events = prepared.events
        service._activities = _ActivitiesDict(service, prepared.activities)
        service._has_snapshot = has_snapshot
        service.freshness, service.coverage = freshness, coverage
        service.last_attempt_at = batch.attempted_at
        service.last_success_at = last_success_at
        service.last_sync_error = "; ".join(batch.warnings)
        service.snapshot_state = state
        service._snapshot_version = state.display_version
        service._last_batch_hash = batch_hash
        service.quality_diagnostics.update(prepared.quality)
        if changed:
            service.content_updated_at = batch.attempted_at
            service.last_updated_at = batch.attempted_at.isoformat()
        logger.info("[NIKKE] 日程内容质量摘要: %s", prepared.quality)
        return changed

    @staticmethod
    def _report_preparation_error(service: Any, exc: Exception) -> tuple[bool, str]:
        error = safe_exception_message(exc)
        service.last_sync_error = error
        logger.warning("[NIKKE] 日程准备失败，保留上一次快照: %s", error)
        return False, error

    @staticmethod
    async def _persist(service: Any, *, changed: bool, usable: bool) -> tuple[bool, str]:
        try:
            service._save_cache(force_events=changed)
        except Exception as exc:
            # 结构化数据已可读；落盘失败标记 dirty，下次同内容刷新也会重试。
            error = safe_exception_message(exc)
            service.snapshot_state.dirty = True
            service.snapshot_state.durability_error = error
            service.last_sync_error = f"persistence failed: {error}"
            logger.error("[NIKKE] 日程持久化失败: %s", error)
            return False, service.last_sync_error

        if not usable:
            if not service.last_sync_error:
                service.last_sync_error = "全部数据源抓取失败"
            return False, service.last_sync_error

        if service.visual_cache is not None:
            try:
                service.last_visual_sync = await service.visual_cache.sync(list(service._activities.values()))
            except asyncio.CancelledError:
                raise
            except Exception as exc:
                logger.warning("[NIKKE] 活动宣传图缓存失败，保留结构化日程: %s", safe_exception_message(exc))

        return True, f"partial: {service.last_sync_error}" if service.last_sync_error else "ok"
