# SPDX-License-Identifier: GPL-3.0-or-later
"""联盟突袭总览在赛季切换和不完整响应下的对外约定。"""

import json
import tempfile
import unittest
from datetime import datetime, timezone
from pathlib import Path

from astrbot_plugin_nikke.features.raid.builder import UnionRaidBuilder
from astrbot_plugin_nikke.features.raid.models import PreviousSeasonSummary, RaidResponseCoverage, RaidState


class OverviewBuilderContractTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        manifest = Path(tmp.name) / "seasons.json"
        manifest.write_text(json.dumps([
            {"id": 1000007, "start_ts": 10, "end_ts": 100},
            {"id": 1000009, "start_ts": 500, "end_ts": 900},
        ]), encoding="utf-8")
        self.builder = UnionRaidBuilder(manifest)

    def overview(self, payload, *, now=200, previous=None):
        return self.builder.build(
            guild_name="测试联盟", level_info_payload=payload,
            fetched_at="查询时刻", plugin_version="test", now=now, previous_season=previous,
        )

    def test_inactive_states_ignore_stale_bosses_but_handle_history_differently(self):
        payload = {
            "manager_info": {
                "id": 1000008,
                "season_end_date": "1970-01-01T00:01:40+00:00",
                "season_rank_calculate_date": "1970-01-01T00:03:20+00:00",
            },
            "level_info": [{"difficulty": 8, "level": 9, "boss_info": [
                {"boss_id": "old", "current_hp": 1, "max_hp": 2},
            ]}],
        }
        supplied = PreviousSeasonSummary("explicit", None, "start", "end", total_attacks=6)
        for now, state in ((200, RaidState.SETTLEMENT), (201, RaidState.OFFSEASON)):
            with self.subTest(now=now):
                data = self.overview(payload, now=now)
                self.assertEqual(data.raid_state, state)
                self.assertEqual(data.season_id, "1000008")
                self.assertEqual(data.current_season_name, "第 8 季")
                self.assertEqual(data.response_coverage, RaidResponseCoverage.CURRENT_RESPONSE)
                self.assertFalse(data.partial_boss_records)
                self.assertEqual(data.bosses, [])
                self.assertEqual((data.level, data.difficulty, data.total_progress), (None, None, None))
                if state == RaidState.SETTLEMENT:
                    self.assertIsNone(data.previous_season)
                else:
                    self.assertEqual(data.previous_season.season_id, "1000007")
                self.assertIs(self.overview(payload, now=now, previous=supplied).previous_season, supplied)
        date = datetime.fromtimestamp(201, tz=timezone.utc)
        self.assertEqual(self.builder.latest_completed_season_id(now=date), "1000007")

    def test_absent_level_empty_level_and_missing_boss_list_remain_distinct(self):
        known = RaidResponseCoverage.CURRENT_RESPONSE
        unknown = RaidResponseCoverage.UNKNOWN_COVERAGE
        for levels, expected, partial in (
            ([], unknown, False),
            ([{}], known, False),
            ([{"level": 2}], unknown, True),
            ([{"level": 2, "boss_info": []}], known, False),
            ([{"level": 2, "boss_info": [None]}], unknown, True),
            ([{}, {}], unknown, False),
        ):
            with self.subTest(levels=levels):
                data = self.overview({"level_info": levels})
                self.assertEqual(data.response_coverage, expected)
                self.assertEqual(data.partial_boss_records, partial)
                self.assertIsNone(data.total_progress)
                self.assertEqual(data.bosses, [])
