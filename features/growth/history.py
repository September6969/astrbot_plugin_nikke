# SPDX-License-Identifier: GPL-3.0-or-later
"""将账户时间线和最新角色快照合为一份 QQ 文本，保留原养成历史导入入口。"""

from __future__ import annotations

from typing import Any

from .profile import (
    FIELD_LABELS,
    MAX_AGE_DAYS,
    MAX_ENTRIES,
    GrowthChange,
    GrowthHistory,
    GrowthPoint,
    GrowthRecordResult,
    diff_points,
    snapshot_from_dashboard,
)
from .roster import (
    ROSTER_MAX_CHARACTERS,
    CharacterChange,
    CharacterPoint,
    RosterGrowthHistory,
    RosterSnapshot,
)
from .storage import (
    CLEAR_GEN_PREFIX,
    CST,
    IDENTITIES_PREFIX,
    KEY_PREFIX,
    ROSTER_IDENTITIES_PREFIX,
    ROSTER_KEY_PREFIX,
    GrowthHistoryError,
    GrowthStorePort,
    growth_identity_key,
)


def _fmt_growth_value(val: Any) -> str:
    if val is None:
        return "—"
    if isinstance(val, int) and not isinstance(val, bool):
        return f"{val:,}"
    return str(val)


def render_growth_history(
    points: tuple[GrowthPoint, ...],
    changes: tuple[GrowthChange, ...],
    *,
    upstream_error: str = "",
    roster: RosterSnapshot | None = None,
) -> str:
    """渲染养成历史；清晰展示最近记录与数值变化。"""
    lines = ["【养成成长记录】"]
    if upstream_error:
        lines.append(f"本次没能同步最新数据（{upstream_error}），先看之前的记录：")
    if not points:
        lines.append("还没有成长记录，先发送一次 /妮姬 我的 查看资料后就会自动开始记录。")
        if roster is None:
            return "\n".join(lines)
    else:
        latest = points[-1]
        lines.append(f"最近记录：{latest.day}")
        for key, label in FIELD_LABELS.items():
            value = latest.fields.get(key)
            if value is None:
                continue
            lines.append(f"• {label}：{_fmt_growth_value(value)}")
    if changes:
        lines.append("")
        lines.append("较上次变化：")
        for change in changes:
            delta = change.delta
            suffix = f"（{delta:+,}）" if delta not in (None, 0) else ""
            lines.append(
                f"• {change.label}：{_fmt_growth_value(change.before)}"
                f" → {_fmt_growth_value(change.after)}{suffix}"
            )
    elif len(points) >= 2:
        lines.append("较上次没有明显变化。")
    if roster is not None:
        lines.append("")
        lines.append(f"角色练度记录：共 {len(roster.characters)} 名（{roster.day}）")
        if roster.changes:
            for character_change in roster.changes[:10]:
                if character_change.field == "new":
                    lines.append(f"• 新入手 {character_change.name}")
                else:
                    label = "等级" if character_change.field == "level" else "突破"
                    lines.append(f"• {character_change.name} {label}：{character_change.before} → {character_change.after}")
        else:
            lines.append("角色等级和星级较上次没有变化。")
    lines.append(f"\n共保留 {len(points)} 条记录（最多存 {MAX_ENTRIES} 条 / {MAX_AGE_DAYS} 天）。")
    return "\n".join(lines)


__all__ = [
    "FIELD_LABELS",
    "GrowthChange",
    "GrowthHistory",
    "GrowthHistoryError",
    "CharacterChange",
    "CharacterPoint",
    "GrowthPoint",
    "GrowthRecordResult",
    "ROSTER_KEY_PREFIX",
    "ROSTER_MAX_CHARACTERS",
    "RosterGrowthHistory",
    "RosterSnapshot",
    "MAX_AGE_DAYS",
    "MAX_ENTRIES",
    "diff_points",
    "growth_identity_key",
    "render_growth_history",
    "snapshot_from_dashboard",
]
