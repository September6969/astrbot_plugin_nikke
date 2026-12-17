# SPDX-License-Identifier: GPL-3.0-or-later
"""解析联盟突袭接口本次返回的阶段、首领和血量，不推测未返回的进度。"""

from dataclasses import dataclass, field
from typing import Any

from .models import BossStatus, RaidBossData, RaidResponseCoverage


def response_identifier(value: Any) -> str:
    """只接受非空文本或明确的整数标识，不把容器转成伪 ID。"""
    if isinstance(value, str):
        return value.strip()
    if type(value) is int:
        return str(value)
    return ""


def _optional_text(value: Any) -> str:
    """展示文本只接受去除首尾空白后的字符串，拒绝容器和隐式数值转换。"""
    return value.strip() if isinstance(value, str) else ""


def _optional_integer(value: Any, *, clamp_negative: bool = False) -> int | None:
    """只接受明确的整型值；仅 HP 调用方保留负数归零边界。"""
    parsed: int | None = None
    if type(value) is int:
        parsed = value
    elif isinstance(value, str):
        normalized = value.strip()
        digits = normalized[1:] if normalized[:1] in {"+", "-"} else normalized
        if digits and digits.isascii() and digits.isdecimal():
            parsed = int(normalized)
    if parsed is None:
        return None
    if parsed < 0:
        return 0 if clamp_negative else None
    return parsed


def _parse_boss(raw: dict[str, Any]) -> RaidBossData:
    boss_id = response_identifier(raw.get("boss_id"))
    names = raw.get("name_localvalues")
    name = ""
    if isinstance(names, dict):
        for locale in ("zh-cn", "zh-tw", "zh_tw", "en", "ja", "ko"):
            name = _optional_text(names.get(locale))
            if name:
                break
    if not name:
        name = _optional_text(raw.get("name_localkey")) or f"Boss {boss_id or '?'}"

    current_hp = _optional_integer(raw.get("current_hp"), clamp_negative=True)
    max_hp = _optional_integer(raw.get("max_hp"))
    hp_percent = cleared_percent = None
    status = BossStatus.UNKNOWN
    if current_hp is not None and max_hp is not None and max_hp > 0:
        # 展示与汇总都使用同一有效血量，上游缺值不能误判为已击破。
        current_hp = min(current_hp, max_hp)
        hp_percent = current_hp / max_hp
        cleared_percent = max(0.0, min(1.0, 1.0 - hp_percent))
        if current_hp == 0:
            status = BossStatus.DEFEATED

    elements = raw.get("element_id")
    element_ids = (response_identifier(value) for value in elements) if isinstance(elements, list) else ()
    return RaidBossData(
        boss_id=boss_id,
        name=name,
        current_hp=current_hp,
        max_hp=max_hp,
        hp_percent=hp_percent,
        cleared_percent=cleared_percent,
        status=status,
        elements=[key for key in element_ids if key],
        icon_id=response_identifier(raw.get("icon_id")) or None,
        monster_model_id=response_identifier(raw.get("monster_model_id")) or None,
    )


def _parse_boss_records(rows: Any) -> tuple[list[RaidBossData], bool]:
    """保留重复或无 ID 的行用于展示，但不能用不完整记录计算总进度。"""
    if not isinstance(rows, list):
        return [], True
    bosses: list[RaidBossData] = []
    seen: set[str] = set()
    partial = False
    for raw in rows:
        if not isinstance(raw, dict):
            partial = True
            continue
        boss = _parse_boss(raw)
        if not boss.boss_id or boss.boss_id in seen:
            partial = True
        seen.add(boss.boss_id)
        bosses.append(boss)
    return bosses, partial


@dataclass(slots=True)
class LevelProgress:
    """当前响应的 Boss 进度；休赛或结算时用空实例，不沿用旧记录。"""

    difficulty: int | None = None
    level: int | None = None
    bosses: list[RaidBossData] = field(default_factory=list)
    coverage: RaidResponseCoverage = RaidResponseCoverage.CURRENT_RESPONSE
    partial: bool = False

    @classmethod
    def from_response(cls, raw_levels: Any) -> "LevelProgress":
        # 多个阶段的排序并未证实，不把其中第一项当作当前阶段。
        if not (isinstance(raw_levels, list) and len(raw_levels) == 1 and isinstance(raw_levels[0], dict)):
            return cls(coverage=RaidResponseCoverage.UNKNOWN_COVERAGE)
        level = raw_levels[0]
        # 空阶段无记录；已返回阶段字段却缺少 Boss 列表，则是部分响应。
        bosses, partial = _parse_boss_records(level.get("boss_info") if level else [])
        return cls(
            difficulty=_optional_integer(level.get("difficulty")),
            level=_optional_integer(level.get("level")),
            bosses=bosses,
            coverage=RaidResponseCoverage.UNKNOWN_COVERAGE if partial else RaidResponseCoverage.CURRENT_RESPONSE,
            partial=partial,
        )

    def weighted_hp(self) -> tuple[int | None, int | None, float | None]:
        """仅汇总完整的当前响应，按实际总血量加权。"""
        if self.coverage != RaidResponseCoverage.CURRENT_RESPONSE or not self.bosses:
            return None, None, None
        current = maximum = 0
        for boss in self.bosses:
            if boss.current_hp is None or boss.max_hp is None or boss.max_hp <= 0:
                return None, None, None
            current += boss.current_hp
            maximum += boss.max_hp
        return current, maximum, max(0.0, min(1.0, 1.0 - current / maximum))
