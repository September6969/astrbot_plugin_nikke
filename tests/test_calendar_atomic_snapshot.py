# SPDX-License-Identifier: GPL-3.0-or-later
"""日程源刷新、冻结查询与断电恢复之间的可观察合同。"""

import asyncio
import json
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

import pytest

from astrbot_plugin_nikke.application.commands.calendar import CalendarCommandHandler
from astrbot_plugin_nikke.application.commands.contracts import CommandContext
from astrbot_plugin_nikke.features.calendar.application import CalendarApplication
from astrbot_plugin_nikke.features.calendar.canonical_models import (
    CanonicalEvent,
    FetchOutcome,
    ResponseMode,
    SourceRole,
)
from astrbot_plugin_nikke.features.calendar.schedule_adapters import BaseScheduleAdapter, FetchResult
from astrbot_plugin_nikke.features.calendar.schedule_service import ScheduleService
from astrbot_plugin_nikke.features.web_portal import PortalSessionStore
from astrbot_plugin_nikke.integrations.web.hall_service import HallWebService
from astrbot_plugin_nikke.integrations.web.portal_bridge import PortalHostBridge
from astrbot_plugin_nikke.ui.payloads.calendar import CalendarT2IPayloadBuilder

NOW = datetime.now(timezone.utc).replace(microsecond=0)


class Source(BaseScheduleAdapter):
    source_name = "primary"
    response_mode = ResponseMode.COMPLETE_SNAPSHOT
    source_role = SourceRole.PRIMARY

    def __init__(self, name="primary"):
        self.source_name = name
        self.started = asyncio.Event()
        self.release = asyncio.Event()
        self.release.set()
        self.calls = 0
        self.result = self.complete("旧签到")

    def complete(self, title):
        return FetchResult(FetchOutcome.SUCCESS_DATA, [CanonicalEvent(
            id=self.source_name,
            title=title,
            event_type="login",
            start_at=NOW - timedelta(days=1),
            end_at=NOW + timedelta(hours=6),
            sources=[self.source_name],
            primary_source=self.source_name,
            metadata={"probe": {"entries": ["old"]}},
        )])

    async def fetch_result(self):
        self.calls += 1
        self.started.set()
        await self.release.wait()
        return self.result


@pytest.mark.asyncio
async def test_cancelled_multi_source_round_never_publishes_partial_data(tmp_path):
    first, second = Source("first"), Source("second")
    service = ScheduleService(tmp_path, adapters=[first, second])
    application = CalendarApplication(service, clock=lambda: NOW)
    payload = CalendarT2IPayloadBuilder()
    qq = CalendarCommandHandler(
        application=application, payload_builder=payload,
        render=AsyncMock(return_value=None), start_background_refresh=Mock(),
    )
    hall = HallWebService(
        site_origin="https://example.invalid", sessions=PortalSessionStore(),
        bridge=PortalHostBridge(build_calendar_payload=payload.build), calendar=application,
    )

    async def visible():
        command = await qq.handle(CommandContext(parameters={"horizon": "14"}))
        web = await hall.api_calendar(SimpleNamespace(query={"horizon": "14"}))
        return (
            command.messages[0].text, json.loads(web.text),
            [activity.title for activity in application.reminder_deadlines([])],
        )

    assert (await service.refresh_schedule_data())[0]
    before = application.query_schedule()
    before_ui = await visible()
    before_disk = service.events_path.read_bytes()
    assert "旧签到" in before_ui[0] and len(before_ui[2]) == 2

    first.result = first.complete("半轮数据不应发布")
    second.started.clear()
    second.release.clear()
    task = asyncio.create_task(service.refresh_schedule_data())
    try:
        await asyncio.wait_for(second.started.wait(), timeout=2)
        in_progress = application.query_schedule()
        assert in_progress.context.source_health == before.context.source_health
        assert in_progress.context.snapshot_version == before.context.snapshot_version
        assert await visible() == before_ui
    finally:
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task

    assert service.events_path.read_bytes() == before_disk
    assert await visible() == before_ui
    # 下一轮若双源都失败，也不能把已取消那轮的第一源写入 LKG。
    first.result = second.result = FetchResult(FetchOutcome.REQUEST_FAILED, error_message="离线")
    second.release.set()
    assert not (await service.refresh_schedule_data())[0]
    assert {event.title for event in service.list_canonical()} == {"旧签到"}
    assert service.events_path.read_bytes() == before_disk
    assert {event.title for event in ScheduleService(tmp_path).list_canonical()} == {"旧签到"}


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("outcome", "mode", "completeness"),
    [
        (FetchOutcome.NOT_MODIFIED, ResponseMode.COMPLETE_SNAPSHOT, "COMPLETE"),
        (FetchOutcome.SUCCESS_EMPTY, ResponseMode.COMPLETE_SNAPSHOT, "UNKNOWN"),
        (FetchOutcome.SUCCESS_EMPTY, ResponseMode.INCREMENTAL, "COMPLETE"),
    ],
)
async def test_cold_unverified_zero_cannot_create_authoritative_snapshot(
    tmp_path, outcome, mode, completeness,
):
    source = Source()
    source.response_mode = mode
    source.result = FetchResult(outcome, completeness=completeness)
    service = ScheduleService(tmp_path, adapters=[source])
    result = await CalendarApplication(service).refresh_schedule()
    assert not result.success
    assert not result.has_snapshot
    assert service.last_success_at is None
    assert not ScheduleService(tmp_path, adapters=[source]).has_snapshot()


@pytest.mark.asyncio
async def test_complete_empty_snapshot_prevents_reminder_fallback_even_after_restart(tmp_path):
    source = Source()
    source.result = FetchResult(FetchOutcome.SUCCESS_EMPTY)
    service = ScheduleService(tmp_path, adapters=[source])
    fallback = [object()]
    assert CalendarApplication(service).reminder_deadlines(fallback) == fallback
    assert (await service.refresh_schedule_data())[0]
    assert service.has_snapshot() and service.activity_count() == 0
    assert CalendarApplication(service).reminder_deadlines(fallback) == []

    restarted = ScheduleService(tmp_path, adapters=[source])
    assert restarted.has_snapshot()
    source.result = FetchResult(FetchOutcome.NOT_MODIFIED)
    assert (await restarted.refresh_schedule_data())[0]
    assert CalendarApplication(restarted).reminder_deadlines(fallback) == []


@pytest.mark.asyncio
async def test_changed_display_versions_differ_within_same_second_and_survive_restart(tmp_path, monkeypatch):
    monkeypatch.setattr("time.time", lambda: NOW.timestamp())
    source = Source()
    service = ScheduleService(tmp_path, adapters=[source])
    assert (await service.refresh_schedule_data())[0]
    v1 = service.freeze_query_context(NOW).snapshot_version
    source.result = source.complete("换了一期签到")
    assert (await service.refresh_schedule_data())[0]
    v2 = service.freeze_query_context(NOW).snapshot_version
    assert v2 != v1
    assert (await service.refresh_schedule_data())[0]
    assert service.freeze_query_context(NOW).snapshot_version == v2
    assert ScheduleService(tmp_path, adapters=[source]).freeze_query_context(NOW).snapshot_version == v2


@pytest.mark.asyncio
async def test_frozen_query_text_is_not_rewritten_by_later_refresh_failure(tmp_path):
    source = Source()
    service = ScheduleService(tmp_path, adapters=[source])
    assert (await service.refresh_schedule_data())[0]
    old = CalendarApplication(service, clock=lambda: NOW).query_schedule()
    source.result = FetchResult(FetchOutcome.REQUEST_FAILED, error_message="稍后失败")
    assert not (await service.refresh_schedule_data())[0]
    assert "稍后失败" in service.format_schedule_text(now=NOW)
    assert service.format_schedule_text(now=NOW, context=old.context) == old.fallback_text


@pytest.mark.asyncio
async def test_query_consumer_cannot_mutate_nested_live_event_metadata(tmp_path):
    source = Source()
    service = ScheduleService(tmp_path, adapters=[source])
    assert (await service.refresh_schedule_data())[0]
    old = service.freeze_query_context(NOW)
    old.events[0].metadata["probe"]["entries"].append("caller")
    assert service.freeze_query_context(NOW).events[0].metadata["probe"]["entries"] == ["old"]
    source.result.events[0].metadata["probe"]["entries"].append("adapter")
    assert service.freeze_query_context(NOW).events[0].metadata["probe"]["entries"] == ["old"]


@pytest.mark.asyncio
async def test_existing_and_compatibility_refresh_entries_join_same_round(tmp_path):
    source = Source()
    source.release.clear()
    service = ScheduleService(tmp_path, adapters=[source], task_factory=asyncio.create_task)
    first = asyncio.create_task(service.refresh_schedule_data())
    await asyncio.wait_for(source.started.wait(), timeout=2)
    second = asyncio.create_task(service.sync_from_source())
    await asyncio.sleep(0)
    source.release.set()
    assert await asyncio.wait_for(asyncio.gather(first, second), timeout=2) == [(True, "ok"), (True, "ok")]
    assert source.calls == 1


@pytest.mark.asyncio
async def test_invalid_override_does_not_commit_fetched_source(tmp_path):
    source = Source()
    service = ScheduleService(tmp_path, adapters=[source])
    assert (await service.refresh_schedule_data())[0]
    old = service.events_path.read_bytes()
    service.overrides_path.write_text(json.dumps([
        {"event_id": source.source_name, "field": "end_at", "value": "broken date"},
    ]), encoding="utf-8")
    source.result = source.complete("新数据不应半发布")
    assert not (await service.refresh_schedule_data())[0]
    assert service.list_canonical()[0].title == "旧签到"

    service.overrides_path.unlink()
    source.result = FetchResult(FetchOutcome.REQUEST_FAILED, error_message="离线")
    assert not (await service.refresh_schedule_data())[0]
    assert service.list_canonical()[0].title == "旧签到"
    assert service.events_path.read_bytes() == old


@pytest.mark.asyncio
@pytest.mark.parametrize("health", ["[]", '{"source_health":[]}', '{"last_success_at":"错误时间"}'])
async def test_malformed_disk_health_preserves_events_without_false_freshness(tmp_path, health):
    source = Source()
    service = ScheduleService(tmp_path, adapters=[source])
    assert (await service.refresh_schedule_data())[0]
    service.health_path.write_text(health, encoding="utf-8")
    restored = ScheduleService(tmp_path, adapters=[source])
    assert restored.list_canonical()[0].title == "旧签到"
    assert restored.last_success_at is None
    assert restored.snapshot_diagnostics["dirty"]
    assert (await restored.refresh_schedule_data())[0]
    assert not ScheduleService(tmp_path, adapters=[source]).snapshot_diagnostics["dirty"]
