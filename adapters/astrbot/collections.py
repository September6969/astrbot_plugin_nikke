# SPDX-License-Identifier: GPL-3.0-or-later
"""AstrBot 插件入口注入的 handler 与平台适配器集合。"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass, field, fields
from typing import Any, Literal

from ...application.commands.account import AccountCommandHandler
from ...application.commands.announcement import AnnouncementCommandHandler
from ...application.commands.arena import ArenaCommandHandler
from ...application.commands.calendar import CalendarCommandHandler
from ...application.commands.campaign import CampaignCommandHandler
from ...application.commands.cdk import CdkCommandHandler
from ...application.commands.character import CharacterCommandHandler
from ...application.commands.daily import DailyCommandHandler
from ...application.commands.guide import GuideCommandHandler
from ...application.commands.portal import PortalCommandHandler
from ...application.commands.profile import ProfileCommandHandler
from ...application.commands.raid import RaidCommandHandler
from ...application.commands.tarot import TarotCommandHandler
from ...application.commands.toolbox import ToolboxCommandHandler
from ...application.commands.tower import TowerCommandHandler
from .command_adapter import AstrBotCommandAdapter
from .command_bindings import CommandBindings
from .voice_adapter import AstrBotVoiceAdapter

_BINDING = "nikke_command_binding"


@dataclass(frozen=True, slots=True)
class _Slot:
    source: Literal["application", "toolbox", "legacy"]
    build: Callable[[CommandBindings], object] | None = None
    enabled: Callable[[CommandBindings], bool] | None = None


def _application(
    build: Callable[[CommandBindings], object],
    *,
    enabled: Callable[[CommandBindings], bool] | None = None,
) -> Any:
    return field(default=None, metadata={_BINDING: _Slot("application", build, enabled)})


def _toolbox() -> Any:
    return field(default=None, metadata={_BINDING: _Slot("toolbox")})


def _legacy() -> Any:
    return field(default=None, metadata={_BINDING: _Slot("legacy")})


@dataclass
class PluginCommandHandlers:
    """在字段处声明唯一装配来源；保留允许手动注入的空壳构造。"""

    account: AccountCommandHandler | None = _application(CommandBindings.account)
    announcement: AnnouncementCommandHandler | None = _application(CommandBindings.announcement)
    cdk: CdkCommandHandler | None = _application(CommandBindings.cdk)
    calendar: CalendarCommandHandler | None = _application(CommandBindings.calendar)
    campaign: CampaignCommandHandler | None = _application(CommandBindings.campaign)
    character: CharacterCommandHandler | None = _application(CommandBindings.character)
    daily: DailyCommandHandler | None = _application(CommandBindings.daily_handler)
    guide: GuideCommandHandler | None = _application(CommandBindings.guide)
    profile: ProfileCommandHandler | None = _application(CommandBindings.profile)
    raid: RaidCommandHandler | None = _application(CommandBindings.raid)
    tarot: TarotCommandHandler | None = _application(CommandBindings.tarot)
    tower: TowerCommandHandler | None = _application(CommandBindings.tower)
    arena: ArenaCommandHandler | None = _application(CommandBindings.arena, enabled=CommandBindings.has_arena)
    toolbox: ToolboxCommandHandler | None = _legacy()
    portal: PortalCommandHandler | None = _application(CommandBindings.portal)
    info_feeds: object | None = _toolbox()
    calc_tools: object | None = _toolbox()
    solo_raid: object | None = _toolbox()
    shiftypad: object | None = _toolbox()
    growth: object | None = _toolbox()
    favorite_grid: object | None = _toolbox()

    @classmethod
    def bind(cls, bindings: CommandBindings) -> PluginCommandHandlers:
        """完整初始化才强校验，兼容外部测试或调用方单独注入处理器。"""
        slots: dict[str, _Slot] = {}
        for entry in fields(cls):
            slot = entry.metadata.get(_BINDING)
            if not isinstance(slot, _Slot):
                raise RuntimeError(f"NIKKE 命令装配缺少来源：{entry.name}")
            slots[entry.name] = slot

        toolbox = bindings.toolbox_handlers()
        expected_toolbox = {name for name, slot in slots.items() if slot.source == "toolbox"}
        if toolbox.keys() != expected_toolbox:
            missing = "、".join(sorted(expected_toolbox - toolbox.keys())) or "无"
            extra = "、".join(sorted(toolbox.keys() - expected_toolbox)) or "无"
            raise RuntimeError(f"NIKKE 工具命令装配不一致（缺：{missing}；多：{extra}）")

        wired: dict[str, Any] = {}
        for name, slot in slots.items():
            if slot.source == "legacy":
                continue
            if slot.source == "toolbox":
                enabled = bindings.services.toolbox is not None
                handler = toolbox[name]
            else:
                enabled = slot.enabled(bindings) if slot.enabled is not None else True
                handler = slot.build(bindings) if enabled and slot.build is not None else None
            if enabled and not callable(getattr(handler, "handle", None)):
                raise RuntimeError(f"NIKKE 命令缺少有效处理器：{name}")
            wired[name] = handler if enabled else None
        return cls(**wired)


@dataclass
class AstrBotAdapterCollection:
    """统一注入给入口的宿主命令与语音适配器。"""

    command: AstrBotCommandAdapter | None = None
    voice: AstrBotVoiceAdapter | None = None
