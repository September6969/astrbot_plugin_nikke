# SPDX-License-Identifier: GPL-3.0-or-later
"""角色练度快照：区分未知与零、只存最新名单，按日累积变化。"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timezone
from typing import Any, Callable, Mapping

from .storage import (
    CST,
    ROSTER_IDENTITIES_PREFIX,
    ROSTER_KEY_PREFIX,
    GrowthHistoryError,
    GrowthStorePort,
    ScopedHistoryStore,
)

ROSTER_MAX_CHARACTERS = 300


@dataclass(frozen=True, slots=True)
class CharacterPoint:
    name_code: str
    name: str
    level: int | None
    grade: int | None
    combat: int | None


@dataclass(frozen=True, slots=True)
class CharacterChange:
    name_code: str
    name: str
    field: str
    before: int | None
    after: int | None


@dataclass(frozen=True, slots=True)
class RosterSnapshot:
    captured_at: str
    day: str
    characters: tuple[CharacterPoint, ...]
    changes: tuple[CharacterChange, ...] = ()
    recorded: bool = True

    def to_dict(self) -> dict[str, Any]:
        return {
            "captured_at": self.captured_at,
            "day": self.day,
            "characters": [
                {
                    "name_code": item.name_code,
                    "name": item.name,
                    "level": item.level,
                    "grade": item.grade,
                    "combat": item.combat,
                }
                for item in self.characters
            ],
            "changes": [
                {
                    "name_code": item.name_code,
                    "name": item.name,
                    "field": item.field,
                    "before": item.before,
                    "after": item.after,
                }
                for item in self.changes
            ],
        }


def _optional_int(value: Any, field: str) -> int | None:
    if value in (None, ""):
        return None
    if isinstance(value, bool):
        raise GrowthHistoryError(f"角色 {field} 必须是非负整数")
    try:
        parsed = int(str(value).strip())
    except (TypeError, ValueError) as exc:
        raise GrowthHistoryError(f"角色 {field} 必须是非负整数") from exc
    if parsed < 0:
        raise GrowthHistoryError(f"角色 {field} 必须是非负整数")
    return parsed


def _parse_characters(rows: list[Any] | tuple[Any, ...]) -> list[CharacterPoint]:
    characters: list[CharacterPoint] = []
    seen: set[str] = set()
    for row in rows:
        if not isinstance(row, Mapping):
            continue
        code = str(row.get("name_code") or "").strip()
        if not code or code in seen:
            continue
        seen.add(code)
        characters.append(
            CharacterPoint(
                name_code=code,
                name=str(row.get("name_zh_tw") or row.get("name_zh_cn") or row.get("name") or code),
                level=_optional_int(row.get("lv", row.get("level")), "等级"),
                grade=_optional_int(row.get("grade"), "突破"),
                combat=_optional_int(row.get("combat"), "战力"),
            )
        )
        if len(characters) >= ROSTER_MAX_CHARACTERS:
            break
    if not characters:
        raise GrowthHistoryError("角色名单为空，未记录")
    return characters


def _changes_since(previous: RosterSnapshot | None, current: list[CharacterPoint]) -> list[CharacterChange]:
    """按当前名单顺序报告新入手、等级、突破；未知数值不算差异。"""
    if previous is None:
        return []
    before = {item.name_code: item for item in previous.characters}
    changes: list[CharacterChange] = []
    for item in current:
        old = before.get(item.name_code)
        if old is None:
            changes.append(CharacterChange(item.name_code, item.name, "new", None, item.level))
            continue
        for field in ("level", "grade"):
            old_value = getattr(old, field)
            new_value = getattr(item, field)
            if old_value is not None and new_value is not None and old_value != new_value:
                changes.append(CharacterChange(item.name_code, item.name, field, old_value, new_value))
    return changes


def _merge_today(earlier: tuple[CharacterChange, ...], later: list[CharacterChange]) -> list[CharacterChange]:
    """同日保留首次出现的顺序、最初值和最新值；重复读取保留原摘要。"""
    if not later:
        return list(earlier)
    merged = {(item.name_code, item.field): item for item in earlier}
    for item in later:
        key = (item.name_code, item.field)
        prior = merged.get(key)
        merged[key] = (
            CharacterChange(item.name_code, item.name, item.field, prior.before, item.after)
            if prior is not None
            else item
        )
    return list(merged.values())


class RosterGrowthHistory:
    """只保留最近一次角色名单快照与相对上次的变化，避免无界存储。"""

    def __init__(self, store: GrowthStorePort, *, clock: Callable[[], datetime] | None = None) -> None:
        self._scope = ScopedHistoryStore(store, ROSTER_KEY_PREFIX, ROSTER_IDENTITIES_PREFIX)
        self._clock = clock or (lambda: datetime.now(timezone.utc))

    def generation(self, actor_id: str) -> int:
        return self._scope.generation(actor_id)

    def record(
        self,
        actor_id: str,
        rows: Any,
        *,
        now: datetime | None = None,
        identity: str = "",
        expected_generation: int | None = None,
    ) -> RosterSnapshot:
        """写入成功读取的角色名单快照；空名单或非法条目不会生成占位快照。"""
        if not isinstance(rows, (list, tuple)):
            raise GrowthHistoryError("角色名单必须是数组")
        current = now or self._clock()
        if not isinstance(current, datetime) or current.tzinfo is None:
            raise GrowthHistoryError("快照时间必须包含明确时区")
        characters = _parse_characters(rows)
        if expected_generation is not None and self.generation(actor_id) != expected_generation:
            return RosterSnapshot(
                captured_at="",
                day="",
                characters=(),
                changes=(),
                recorded=False,
            )
        characters.sort(key=lambda item: item.name_code)
        previous = self.latest(actor_id, identity=identity)
        day = current.astimezone(CST).date().isoformat()
        changes = _changes_since(previous, characters)
        if previous is not None and previous.day == day and previous.changes:
            changes = _merge_today(previous.changes, changes)
        snapshot = RosterSnapshot(
            captured_at=current.astimezone(timezone.utc).isoformat(),
            day=day,
            characters=tuple(characters),
            changes=tuple(changes[:50]),
            recorded=True,
        )
        self._scope.write(actor_id, identity, snapshot.to_dict())
        return snapshot

    def latest(self, actor_id: str, *, identity: str = "") -> RosterSnapshot | None:
        raw = self._scope.read(actor_id, identity, None)
        if not isinstance(raw, Mapping):
            return None
        characters_raw = raw.get("characters")
        if not isinstance(characters_raw, list):
            return None

        def read_int(val: Any) -> int | None:
            return val if isinstance(val, int) and not isinstance(val, bool) else None

        characters = tuple(
            CharacterPoint(
                name_code=str(item.get("name_code") or ""),
                name=str(item.get("name") or ""),
                level=read_int(item.get("level")),
                grade=read_int(item.get("grade")),
                combat=read_int(item.get("combat")),
            )
            for item in characters_raw
            if isinstance(item, Mapping) and str(item.get("name_code") or "").strip()
        )
        changes_raw = raw.get("changes")
        changes = tuple(
            CharacterChange(
                name_code=str(item.get("name_code") or ""),
                name=str(item.get("name") or ""),
                field=str(item.get("field") or ""),
                before=read_int(item.get("before")),
                after=read_int(item.get("after")),
            )
            for item in changes_raw or ()
            if isinstance(item, Mapping)
        )
        return RosterSnapshot(
            captured_at=str(raw.get("captured_at") or ""),
            day=str(raw.get("day") or ""),
            characters=characters,
            changes=changes,
        )

    def clear(self, actor_id: str, *, identity: str | None = None) -> None:
        self._scope.clear(actor_id, identity)
