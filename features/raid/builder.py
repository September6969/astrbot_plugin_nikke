# SPDX-License-Identifier: GPL-3.0-or-later
"""将联盟突袭接口响应转换为总览数据。"""

import json
import time
from dataclasses import replace
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from .level_progress import LevelProgress, response_identifier
# 保留历史的模型导入路径；调用方不必跟随进度解析代码迁移。
from .models import (
    BossStatus as BossStatus,
    PreviousSeasonSummary,
    RaidBossData as RaidBossData,
    RaidResponseCoverage as RaidResponseCoverage,
    RaidState,
    UnionRaidOverviewData,
)


def utc_timestamp(text: str) -> float:
    """官方赛季时间按 UTC 解析；无时区后缀时不得按服务器本地时区解释。"""
    parsed = datetime.fromisoformat(text)
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=timezone.utc)
    return parsed.timestamp()


def previous_season_with_stats(previous: Any, attacks: Any) -> Any:
    """用上一赛季出刀记录回填统计；记录格式异常时保持原摘要不变。"""
    if previous is None or not isinstance(attacks, list):
        return previous
    rows = [item for item in attacks if isinstance(item, dict)]
    total_damage = sum(int(item.get("total_damage", 0) or item.get("damage", 0) or 0) for item in rows)
    return replace(previous, total_attacks=len(rows), total_damage=total_damage)


class UnionRaidBuilder:
    def __init__(self, manifest_path: Path | str | None = None):
        self._seasons: list[dict[str, Any]] = []
        paths = [
            Path(manifest_path) if manifest_path else None,
            Path(__file__).resolve().parents[2] / "assets" / "data" / "raid_raid_list.json",
            Path(__file__).resolve().parents[2] / "assets" / "raid_raid_list.json",
            Path(__file__).resolve().parents[2] / "assets" / "manifests" / "blablalink" / "raid_raid_list.json",
        ]
        for p in paths:
            if p and p.is_file():
                try:
                    data = json.loads(p.read_text(encoding="utf-8"))
                    if isinstance(data, list):
                        self._seasons = data
                        break
                except Exception:
                    pass

    def resolve_response_state(self, payload: Any, *, now: datetime) -> RaidState:
        """根据同一查询时钟解析当前 API 响应状态。"""
        response = payload if isinstance(payload, dict) else {}
        manager = response.get("manager_info")
        levels = response.get("level_info")
        return self.resolve_raid_state(
            manager,
            levels,
            now.timestamp(),
            self._seasons,
        )

    def latest_completed_season_id(self, *, now: datetime) -> str | None:
        """返回时钟时刻前最近已结束且有明确 ID 的赛季。"""
        latest = self._latest_completed_season(now.timestamp())
        if latest is None:
            return None
        return response_identifier(latest.get("id")) or None

    def _latest_completed_season(self, now_ts: float) -> dict[str, Any] | None:
        return max(
            (season for season in self._seasons if season.get("end_ts", 0) <= now_ts),
            key=lambda season: season.get("id", 0),
            default=None,
        )

    def _previous_season_summary(self, now_ts: float) -> PreviousSeasonSummary | None:
        latest = self._latest_completed_season(now_ts)
        if not latest:
            return None
        season_id = str(latest.get("id"))
        return PreviousSeasonSummary(
            season_id=season_id,
            season_number=int(season_id) % 1000000 if season_id.isdigit() else None,
            start_at=str(latest.get("season_start_date") or ""),
            end_at=str(latest.get("season_end_date") or ""),
            settled_at=str(latest.get("caculate_date") or ""),
        )

    @classmethod
    def resolve_raid_state(
        cls,
        manager_info: Any,
        raw_levels: Any,
        now_ts: float | None = None,
        seasons: list[dict[str, Any]] | None = None,
    ) -> RaidState:
        if not isinstance(manager_info, dict):
            return RaidState.UNKNOWN

        now_ts = now_ts if now_ts is not None else time.time()
        manager_id = str(manager_info.get("id", "")).strip()

        # 有赛季 ID 时，优先使用官方赛程时间。
        if manager_id and manager_id != "0":
            end_date_str = str(manager_info.get("season_end_date") or "").strip()
            calc_date_str = str(
                manager_info.get("season_rank_calculate_date")
                or manager_info.get("caculate_date")
                or ""
            ).strip()

            end_ts = None
            if end_date_str:
                try:
                    end_ts = utc_timestamp(end_date_str)
                except ValueError:
                    pass

            calc_ts = None
            if calc_date_str:
                try:
                    calc_ts = utc_timestamp(calc_date_str)
                except ValueError:
                    pass

            if end_ts is not None:
                if now_ts < end_ts:
                    return RaidState.ACTIVE
                if calc_ts is not None and now_ts <= calc_ts:
                    return RaidState.SETTLEMENT
                return RaidState.OFFSEASON

            if isinstance(raw_levels, list) and len(raw_levels) > 0:
                return RaidState.ACTIVE
            return RaidState.UNKNOWN

        # 即使没有赛季 ID，只要响应含首领仍视为活动中。
        if isinstance(raw_levels, list) and len(raw_levels) > 0:
            for lvl in raw_levels:
                if isinstance(lvl, dict) and isinstance(lvl.get("boss_info"), list) and len(lvl["boss_info"]) > 0:
                    return RaidState.ACTIVE

        # 官方用 "0" 表示休赛响应；本地赛程可能表明正在进行或结算。
        if manager_id == "0":
            if seasons:
                for s in sorted(seasons, key=lambda x: x.get("start_ts", 0), reverse=True):
                    start = s.get("start_ts", 0)
                    end = s.get("end_ts", 0)
                    calc = s.get("caculate_ts", end)
                    if start <= now_ts < end:
                        return RaidState.ACTIVE
                    if end <= now_ts <= calc:
                        return RaidState.SETTLEMENT
                    if now_ts > calc:
                        return RaidState.OFFSEASON
            return RaidState.OFFSEASON

        return RaidState.UNKNOWN

    def build(
        self,
        *,
        guild_name: str,
        level_info_payload: dict[str, Any],
        fetched_at: str,
        plugin_version: str,
        now: datetime | float | None = None,
        previous_season: PreviousSeasonSummary | None = None,
    ) -> UnionRaidOverviewData:
        """解析当前阶段、Boss 记录与赛季信息；结算及休赛期不展示旧进度。"""
        payload = level_info_payload if isinstance(level_info_payload, dict) else {}
        raw_levels = payload.get("level_info")
        manager = payload.get("manager_info")
        manager = manager if isinstance(manager, dict) else {}
        now_ts = (
            now.timestamp()
            if isinstance(now, datetime)
            else (float(now) if isinstance(now, (int, float)) else time.time())
        )
        raid_state = self.resolve_raid_state(manager, raw_levels, now_ts, self._seasons)
        manager_id = str(manager.get("id") or "").strip()
        season_id = manager_id if manager_id and manager_id != "0" else None
        season_name = f"第 {int(season_id) % 1000000} 季" if season_id and season_id.isdigit() else None

        if raid_state == RaidState.OFFSEASON and previous_season is None:
            previous_season = self._previous_season_summary(now_ts)
        if raid_state in (RaidState.OFFSEASON, RaidState.SETTLEMENT):
            stage = LevelProgress()
        else:
            stage = LevelProgress.from_response(raw_levels)
        current, maximum, progress = stage.weighted_hp()
        season_end = manager.get("season_end_date")
        season_start = manager.get("season_start_date")
        return UnionRaidOverviewData(
            guild_name=guild_name,
            difficulty=stage.difficulty,
            level=stage.level,
            total_progress=progress,
            total_current_hp=current,
            total_max_hp=maximum,
            bosses=stage.bosses,
            season_end=str(season_end) if season_end else None,
            season_start=str(season_start) if season_start else None,
            fetched_at=fetched_at,
            plugin_version=plugin_version,
            response_coverage=stage.coverage,
            partial_boss_records=stage.partial,
            raid_state=raid_state,
            previous_season=previous_season,
            current_season_name=season_name,
            season_id=season_id,
        )
