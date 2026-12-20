# SPDX-License-Identifier: GPL-3.0-or-later
"""Offline contract for the public hall's calendar, with and without a card renderer."""
import json
import unittest
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace
from unittest.mock import Mock

from astrbot_plugin_nikke.features.calendar.application import CalendarScheduleSnapshot
from astrbot_plugin_nikke.features.calendar.canonical_models import CanonicalEvent, QueryContext
from astrbot_plugin_nikke.integrations.web.hall_service import HallWebService
from astrbot_plugin_nikke.integrations.web.portal_bridge import PortalHostBridge


NOW = datetime(2026, 4, 5, tzinfo=timezone.utc)


def event(key, start, end):
    return CanonicalEvent(id=key, title=key, event_type="recruit", start_at=start, end_at=end)


def snap(events=(), *, has=True, available=True, coverage="COMPLETE"):
    return CalendarScheduleSnapshot(
        context=QueryContext(NOW, "local-test", tuple(events), {}, coverage=coverage),
        horizon_days=7, has_snapshot=has, service_available=available, activity_count=len(events),
        data_quality="FRESH", last_updated_at=None, sync_warning="", fallback_text="快照说明",
    )


async def calendar(snapshot=None, build=None):
    source = None if snapshot is None else SimpleNamespace(query_schedule=lambda _: snapshot)
    hall = HallWebService(site_origin="https://hall.invalid", sessions=None,
                          bridge=PortalHostBridge(build_calendar_payload=build), calendar=source)
    return json.loads((await hall.api_calendar(SimpleNamespace(query={"horizon": "7"}))).body)


class HallCalendarTest(unittest.IsolatedAsyncioTestCase):
    async def test_unavailable_and_missing_snapshot_are_not_empty_successes(self):
        build = Mock(side_effect=AssertionError("unusable snapshot must not be rendered"))
        for snapshot, state in [(None, "service_unavailable"), (snap(has=False), "no_snapshot"),
                                (snap(available=False), "service_unavailable")]:
            result = await calendar(snapshot, build)
            self.assertFalse(result["available"])
            self.assertEqual(state, result["snapshot_state"])
        build.assert_not_called()

    async def test_empty_snapshot_reports_coverage_and_distinct_ready_state(self):
        for coverage in ("COMPLETE", "PARTIAL", "UNAVAILABLE"):
            result = await calendar(snap(coverage=coverage))
            self.assertTrue(result["available"])
            self.assertEqual((coverage, "ready", [], 0), (result["coverage"], result["snapshot_state"],
                             result["items"], result["total_in_range"]))

    async def test_no_card_builder_filters_horizon_and_separates_category_from_date(self):
        day = timedelta(days=1)
        events = [event("进行中项", NOW-day, NOW+2*day), event("近期项", NOW+day, NOW+3*day),
                  event("已结束项", NOW-3*day, NOW-day), event("远期项", NOW+20*day, NOW+21*day)]
        result = await calendar(snap(events))
        items = result["items"]
        self.assertEqual(["进行中项", "近期项"], [row["title"] for row in items])
        self.assertEqual(["进行中", "即将开启"], [row["bucket"] for row in items])
        self.assertTrue(all(row["category"] == "招募" and "04." in row["time_range"] for row in items))

    async def test_renderer_uses_dates_not_categories_and_exposes_display_limit(self):
        def build(_):
            return {"pages": [{"active_items": [
                {"title": str(i), "category": "招募", "remaining": "待公布"} for i in range(25)
            ]}]}
        result = await calendar(snap(), build)
        self.assertEqual((25, 24), (result["total_in_range"], len(result["items"])))
        self.assertEqual(("时间待确认", "招募"), (result["items"][0]["time_range"], result["items"][0]["category"]))


    async def test_only_unknown_time_rows_count_as_undated_not_all_out_of_range(self):
        day = timedelta(days=1)
        undated = event("无日期", None, None)
        expired = event("旧项", NOW-3*day, NOW-day)
        for build in (None, lambda _: {"pages": []}):
            result = await calendar(snap((undated, expired)), build)
            self.assertEqual(([], 1), (result["items"], result["unconfirmed_time_count"]))
