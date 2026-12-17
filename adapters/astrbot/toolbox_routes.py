# SPDX-License-Identifier: GPL-3.0-or-later
"""AstrBot 工具分派的兼容入口与日程类型选择。"""

from __future__ import annotations

from ...application.commands.toolbox_catalog import (
    default_feature_domains,
    default_toolbox_aliases,
)

# 历史入口允许调用方修改本地字典，不能影响应用层的兼容门面。
DOMAIN_HANDLER_ATTRS: dict[str, str] = default_feature_domains()
TOOLBOX_COMMANDS: dict[str, str] = default_toolbox_aliases()

CALENDAR_BOARD_GROUPS: frozenset[str] = frozenset({"卡池", "活动", "皮肤", "突袭"})


def toolbox_feature(command_key: str) -> str | None:
    """返回命令对应的工具 feature；未登记时返回 None。"""
    return TOOLBOX_COMMANDS.get(str(command_key or "").strip().casefold())


def toolbox_handler_attr(feature: str) -> str | None:
    """返回功能对应的按领域拆分处理器字段名。"""
    return DOMAIN_HANDLER_ATTRS.get(str(feature or "").strip())


def is_calendar_board_group(value: str) -> bool:
    """日程命令的类型参数是否应转到卡池/活动日历视图。"""
    return str(value or "").strip() in CALENDAR_BOARD_GROUPS


__all__ = [
    "CALENDAR_BOARD_GROUPS",
    "DOMAIN_HANDLER_ATTRS",
    "TOOLBOX_COMMANDS",
    "is_calendar_board_group",
    "toolbox_feature",
    "toolbox_handler_attr",
]
