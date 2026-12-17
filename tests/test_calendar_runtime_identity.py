# SPDX-License-Identifier: GPL-3.0-or-later
"""AstrBot 以宿主包名加载时，日程服务与各数据源必须使用同一套模型。"""

import importlib
import importlib.util
import json
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path

import httpx
import pytest


@pytest.mark.asyncio
async def test_calendar_sources_share_types_under_host_namespace(tmp_path):
    root = Path(__file__).resolve().parents[1]
    host = "nikke_calendar_host_identity"
    spec = importlib.util.spec_from_file_location(
        host, root / "__init__.py", submodule_search_locations=[str(root)],
    )
    module = importlib.util.module_from_spec(spec)
    sys.modules[host] = module

    def load(path):
        return importlib.import_module(f"{host}.{path}")

    try:
        spec.loader.exec_module(module)
        models = load("features.calendar.canonical_models")
        adapters = load("features.calendar.schedule_adapters")
        service = load("features.calendar.service")
        engine = load("features.calendar.schedule_service")
        source = load("integrations.calendar.blabla_source")
        now = datetime.now(timezone.utc)
        start, end = now - timedelta(hours=1), now + timedelta(hours=2)

        assert issubclass(service.CalendarService, engine.ScheduleService)
        assert adapters.CanonicalEvent is source.CanonicalEvent is models.CanonicalEvent
        assert source.FetchResult is adapters.FetchResult

        response = {
            "code": 0,
            "data": {kind: {"items": []} for kind in (
                "arena", "character_gacha", "raid", "simulation_room", "skin_gacha", "version_event",
            )},
        }
        response["data"]["version_event"]["items"].append({
            "type": "StoryEvent", "name": "合成官方活动",
            "start_time": int(start.timestamp()), "end_time": int(end.timestamp()),
        })
        requested = []

        def fetch(request):
            requested.append(str(request.url))
            return httpx.Response(200, json=response)

        official = source.BlablaCalendarAdapter(transport=httpx.MockTransport(fetch))
        daily = service.CalendarService(tmp_path / "daily", adapters=(official,))
        daily.overrides_path.write_text(json.dumps([
            {"id": "manual-id", "title": "合成本地活动", "event_type": "login",
             "start_at": start.isoformat(), "end_at": end.isoformat()},
        ], ensure_ascii=False), encoding="utf-8")
        assert isinstance(daily.manual_adapter, adapters.ManualOverrideScheduleAdapter)
        manual_response = await daily.manual_adapter.fetch_result()
        assert isinstance(manual_response, adapters.FetchResult)
        assert len(manual_response.events) == 1
        assert isinstance(manual_response.events[0], models.CanonicalEvent)

        success, message = await daily.refresh_schedule_data()
        assert success, message
        assert requested == [source.ENDPOINT]
        snapshot = daily.application.query_schedule(now=now)
        assert snapshot.has_snapshot
        assert snapshot.activity_count == 1
        assert "合成官方活动" in snapshot.fallback_text
        assert isinstance(snapshot.context.events[0], models.CanonicalEvent)

        custom = models.CanonicalEvent(
            id="custom-id", title="合成自定义活动", event_type="login",
            start_at=start, end_at=end, sources=["custom"], primary_source="custom",
        )
        ok, detail = await daily.sync_from_source(lambda: [custom])
        assert ok, detail
        assert {event.id for event in daily.list_canonical()} >= {"custom-id"}
    finally:
        for key in tuple(sys.modules):
            if key == host or key.startswith(host + "."):
                del sys.modules[key]
