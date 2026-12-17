# SPDX-License-Identifier: GPL-3.0-or-later
"""指挥官成长时间线：提取允许的字段、按北京时间合并、比较并保留近期快照。"""

from __future__ import annotations

import logging
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from typing import Any, Callable, Mapping

from .storage import (
    CST,
    IDENTITIES_PREFIX,
    KEY_PREFIX,
    GrowthHistoryError,
    GrowthStorePort,
    ScopedHistoryStore,
)

logger = logging.getLogger(f"{__package__}.history")

MAX_ENTRIES = 120
MAX_AGE_DAYS = 180

FIELD_LABELS: dict[str, str] = {
    "commander_level": "指挥官等级",
    "team_combat": "队伍总战力",
    "synchro_level": "同步器等级",
    "character_count": "角色数量",
    "normal_campaign": "普通主线",
    "hard_campaign": "困难主线",
    "core_dust": "芯尘",
    "credits": "信用点",
    "battle_data": "战斗数据",
    "roster_count": "名单角色数",
}
_TEXT_FIELDS = frozenset({"normal_campaign", "hard_campaign"})
_CURRENCY_TYPES = {3000: "core_dust", 2000: "credits", 1000: "battle_data"}


@dataclass(frozen=True, slots=True)
class GrowthPoint:
    captured_at: str
    day: str
    fields: Mapping[str, Any]
    samples: int = 1

    def to_dict(self) -> dict[str, Any]:
        return {
            "captured_at": self.captured_at,
            "day": self.day,
            "fields": dict(self.fields),
            "samples": self.samples,
        }


@dataclass(frozen=True, slots=True)
class GrowthChange:
    field: str
    label: str
    before: Any
    after: Any

    @property
    def delta(self) -> int | None:
        if isinstance(self.before, int) and isinstance(self.after, int):
            return self.after - self.before
        return None

    def to_dict(self) -> dict[str, Any]:
        return {
            "field": self.field,
            "label": self.label,
            "before": self.before,
            "after": self.after,
            "delta": self.delta,
        }


@dataclass(frozen=True, slots=True)
class GrowthRecordResult:
    recorded: bool
    duplicate_same_day: bool
    point: GrowthPoint | None
    previous: GrowthPoint | None
    changes: tuple[GrowthChange, ...] = ()


def _field_key(field: str) -> str:
    if field not in FIELD_LABELS:
        raise GrowthHistoryError(f"未知快照字段：{field}")
    return field


def _clean_fields(values: Mapping[str, Any]) -> dict[str, Any]:
    cleaned: dict[str, Any] = {}
    for key, value in values.items():
        _field_key(key)
        if value is None:
            continue
        if key in _TEXT_FIELDS:
            text = str(value).strip()
            if text:
                cleaned[key] = text
            continue
        if isinstance(value, bool):
            raise GrowthHistoryError(f"{FIELD_LABELS[key]} 必须是非负整数")
        if isinstance(value, str) and value.strip().isascii() and value.strip().isdigit():
            value = int(value.strip())
        if isinstance(value, float) and value.is_integer():
            value = int(value)
        if not isinstance(value, int) or value < 0:
            raise GrowthHistoryError(f"{FIELD_LABELS[key]} 必须是非负整数")
        cleaned[key] = value
    return cleaned


def snapshot_from_dashboard(dashboard: Any) -> dict[str, Any]:
    """从 Profile dashboard DTO 提取非敏感成长字段；缺失字段留空。"""
    fields: dict[str, Any] = {}
    for key in ("commander_level", "team_combat", "synchro_level", "character_count"):
        value = getattr(dashboard, key, None)
        if isinstance(value, int) and not isinstance(value, bool) and value >= 0:
            fields[key] = value
    for key in ("normal_campaign", "hard_campaign"):
        value = getattr(dashboard, key, None)
        if isinstance(value, str) and value.strip():
            fields[key] = value.strip()
    for item in getattr(dashboard, "currencies", None) or ():
        currency_type = getattr(item, "type", None)
        amount = getattr(item, "value", None)
        currency_key = _CURRENCY_TYPES.get(currency_type) if isinstance(currency_type, int) else None
        if currency_key and isinstance(amount, int) and not isinstance(amount, bool) and amount >= 0:
            fields[currency_key] = amount
    return fields


class GrowthHistory:
    """按用户隔离的成长快照仓库；读写均经过字段校验。"""

    def __init__(
        self,
        store: GrowthStorePort,
        *,
        clock: Callable[[], datetime] | None = None,
    ) -> None:
        self._scope = ScopedHistoryStore(store, KEY_PREFIX, IDENTITIES_PREFIX)
        self._clock = clock or (lambda: datetime.now(timezone.utc))

    def generation(self, actor_id: str) -> int:
        return self._scope.generation(actor_id)

    def _load(self, actor_id: str, identity: str = "") -> list[GrowthPoint]:
        raw = self._scope.read(actor_id, identity, [])
        if not isinstance(raw, list):
            return []
        points: list[GrowthPoint] = []
        for item in raw:
            if not isinstance(item, Mapping):
                continue
            day = str(item.get("day") or "")
            captured = str(item.get("captured_at") or "")
            fields = item.get("fields")
            if not day or not captured or not isinstance(fields, Mapping):
                continue
            samples = item.get("samples", 1)
            points.append(
                GrowthPoint(
                    captured_at=captured,
                    day=day,
                    fields=dict(fields),
                    samples=samples if isinstance(samples, int) and samples >= 1 else 1,
                )
            )
        points.sort(key=lambda point: point.captured_at)
        return points

    def _save(
        self, actor_id: str, points: list[GrowthPoint], now: datetime, identity: str = ""
    ) -> None:
        cutoff = (now.astimezone(CST) - timedelta(days=MAX_AGE_DAYS)).date().isoformat()
        kept = [point for point in points if point.day >= cutoff][-MAX_ENTRIES:]
        self._scope.write(actor_id, identity, [point.to_dict() for point in kept])

    def record(
        self,
        actor_id: str,
        fields: Mapping[str, Any],
        *,
        now: datetime | None = None,
        source: str = "profile",
        identity: str = "",
        expected_generation: int | None = None,
    ) -> GrowthRecordResult:
        """写入一次成功同步快照；无效或空字段直接失败，绝不写入占位数据。"""
        current = now or self._clock()
        if not isinstance(current, datetime) or current.tzinfo is None:
            raise GrowthHistoryError("快照时间必须包含明确时区")
        if not isinstance(fields, Mapping):
            raise GrowthHistoryError("快照字段必须是映射")
        cleaned = _clean_fields(fields)
        if not cleaned:
            raise GrowthHistoryError("快照没有任何可用字段，未记录")
        if expected_generation is not None and self.generation(actor_id) != expected_generation:
            return GrowthRecordResult(
                recorded=False,
                duplicate_same_day=False,
                point=None,
                previous=None,
                changes=(),
            )
        day = current.astimezone(CST).date().isoformat()
        captured = current.astimezone(timezone.utc).isoformat()
        points = self._load(actor_id, identity)
        previous = points[-1] if points else None
        duplicate = previous is not None and previous.day == day
        if previous is not None and duplicate:
            point = GrowthPoint(
                captured_at=captured,
                day=day,
                fields=cleaned,
                samples=previous.samples + 1,
            )
            points[-1] = point
        else:
            point = GrowthPoint(captured_at=captured, day=day, fields=cleaned, samples=1)
            points.append(point)
        points.sort(key=lambda item: item.captured_at)
        self._save(actor_id, points, current, identity)
        baseline = previous if not duplicate else (points[-2] if len(points) > 1 else None)
        changes = diff_points(baseline, point)
        logger.debug(
            "[NIKKE] 养成历史已记录：用户=%s 来源=%s 同日重复=%s 字段数=%d",
            "***", source, duplicate, len(cleaned),
        )
        return GrowthRecordResult(
            recorded=True,
            duplicate_same_day=duplicate,
            point=point,
            previous=baseline,
            changes=changes,
        )

    def points(
        self, actor_id: str, *, limit: int = 10, identity: str = ""
    ) -> tuple[GrowthPoint, ...]:
        if not 1 <= limit <= MAX_ENTRIES:
            raise GrowthHistoryError("历史条数上限必须在 1–120")
        return tuple(self._load(actor_id, identity)[-limit:])

    def query_range(
        self,
        actor_id: str,
        *,
        days: int | None = None,
        start: str | None = None,
        end: str | None = None,
        identity: str = "",
    ) -> tuple[GrowthPoint, ...]:
        if days is not None and (isinstance(days, bool) or not isinstance(days, int) or days < 1 or days > MAX_AGE_DAYS):
            raise GrowthHistoryError(f"查询天数必须在 1–{MAX_AGE_DAYS}")
        points = self._load(actor_id, identity)
        cutoff = None
        if days is not None:
            cutoff = (self._clock().astimezone(CST) - timedelta(days=days - 1)).date().isoformat()
        start_day = str(start or "").strip() or None
        end_day = str(end or "").strip() or None
        return tuple(
            point
            for point in points
            if (cutoff is None or point.day >= cutoff)
            and (start_day is None or point.day >= start_day)
            and (end_day is None or point.day <= end_day)
        )

    def changes(self, actor_id: str, *, identity: str = "") -> tuple[GrowthChange, ...]:
        points = self._load(actor_id, identity)
        if len(points) < 2:
            return ()
        return diff_points(points[-2], points[-1])

    def clear(self, actor_id: str, *, identity: str | None = None) -> None:
        """解绑或用户主动清空时删除全部快照并推进清除代次。"""
        self._scope.clear(actor_id, identity)


def diff_points(before: GrowthPoint | None, after: GrowthPoint | None) -> tuple[GrowthChange, ...]:
    """比较两个快照的关键字段；只报告实际变化。"""
    if before is None or after is None:
        return ()
    changes: list[GrowthChange] = []
    for key, label in FIELD_LABELS.items():
        old = before.fields.get(key)
        new = after.fields.get(key)
        if old is None and new is None:
            continue
        if old == new:
            continue
        changes.append(GrowthChange(field=key, label=label, before=old, after=new))
    return tuple(changes)
