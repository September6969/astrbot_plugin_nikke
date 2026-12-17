# SPDX-License-Identifier: GPL-3.0-or-later
"""把已创建的服务与 AstrBot 宿主端口交给各领域用例。"""

from __future__ import annotations

from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field
from typing import Any

from ...application.commands.account import AccountCommandHandler, RuntimeHealthDetails
from ...application.commands.announcement import AnnouncementCommandHandler
from ...application.commands.arena import ArenaCommandHandler
from ...application.commands.calendar import CalendarCommandHandler
from ...application.commands.campaign import CampaignCommandHandler
from ...application.commands.cdk import CdkCommandHandler
from ...application.commands.character import CharacterCommandHandler
from ...application.commands.community_automation import CommunityAutomationHandler
from ...application.commands.daily import DailyCommandHandler
from ...application.commands.guide import GuideCommandHandler
from ...application.commands.portal import PortalCommandHandler
from ...application.commands.profile import ProfileCommandHandler
from ...application.commands.raid import RaidCommandHandler
from ...application.commands.tarot import TarotCommandHandler
from ...application.commands.toolbox import build_toolbox_handlers
from ...application.commands.tower import TowerCommandHandler
from .command_presentation import AstrBotCommandPresentation
from .runtime import AstrBotRuntimeAdapter


@dataclass(slots=True)
class CommandBindings:
    """当前宿主的接线输入；不另行创建存储、网关或后台任务。"""

    services: Any
    config: dict[str, Any]
    public_base_url: str
    directory_provider: Callable[[], list[dict[str, Any]]]
    presentation: AstrBotCommandPresentation
    runtime: AstrBotRuntimeAdapter
    daily: DailyCommandHandler
    community: CommunityAutomationHandler
    asset_diagnostics: Callable[[str], str] | None = None
    _growth_generation: Callable[[str], int] | None = field(init=False, default=None)

    def __post_init__(self) -> None:
        if self.services.toolbox is not None:
            self._growth_generation = self.services.toolbox.growth_generation

    def _invalidate_cookie(self, actor_id: str) -> None:
        self.services.store.mark_cookie_invalid(actor_id)
        self.services.client.invalidate_cache(actor_id)

    def _on_unbind(self, actor_id: str) -> None:
        self.services.client.invalidate_cache(actor_id)
        toolbox = self.services.toolbox
        if toolbox is not None:
            toolbox.growth.clear(actor_id)
            toolbox.roster_growth.clear(actor_id)
            toolbox.manual_profiles.clear(actor_id)

    def _health_details(self) -> RuntimeHealthDetails:
        return self.runtime.health_details(len(self.directory_provider()))

    def _directory_snapshot(self) -> tuple[dict[str, Any], ...]:
        return tuple(self.directory_provider())

    def _render_calendar(self, payload: Any) -> Awaitable[str | list[str] | None]:
        return self.presentation.try_t2i("calendar_schedule", payload)

    def account(self) -> AccountCommandHandler:
        # 此端口可按部署版本注入；未注入时仍兼容不认识此参数的账号用例。
        options: dict[str, Any] = {}
        if self.asset_diagnostics is not None:
            options["asset_diagnostics"] = self.asset_diagnostics
        return AccountCommandHandler(
            application=self.services.account_application,
            public_base_url=self.public_base_url,
            allow_group_bind=bool(self.config.get("allow_group_bind", False)),
            runtime_health=self._health_details,
            render_manual_summary=self.daily.render_manual_summary,
            on_unbind=self._on_unbind,
            session_handler=self.community.handle_renewal,
            **options,
        )

    def announcement(self) -> AnnouncementCommandHandler:
        return AnnouncementCommandHandler(
            application=self.services.announcement_application,
            push_enabled=lambda: bool(self.config.get("enable_announcement_push", False)),
        )

    def cdk(self) -> CdkCommandHandler:
        return CdkCommandHandler(
            account_reader=self.services.store,
            store=self.services.store,
            client=self.services.client,
            service=self.services.cdk_service,
            config=self.config,
        )

    def calendar(self) -> CalendarCommandHandler:
        return CalendarCommandHandler(
            application=self.services.calendar_application,
            payload_builder=self.presentation.calendar_payload_builder,
            render=self._render_calendar,
            start_background_refresh=self.runtime.request_calendar_refresh,
            start_feedback=self.runtime.start_delayed_feedback,
        )

    def campaign(self) -> CampaignCommandHandler:
        return CampaignCommandHandler(
            application=self.services.campaign_application,
            present=self.presentation.render_campaign_record,
            invalidate_cookie=self._invalidate_cookie,
            start_feedback=self.runtime.start_delayed_feedback,
        )

    def character(self) -> CharacterCommandHandler:
        toolbox = self.services.toolbox
        return CharacterCommandHandler(
            application=self.services.character_application,
            directory=self._directory_snapshot,
            render_roster=self.presentation.render_roster,
            render_card=self.presentation.render_character_card,
            invalidate_cookie=self._invalidate_cookie,
            start_feedback=self.runtime.start_delayed_feedback,
            record_roster=toolbox.record_roster if toolbox is not None else None,
            growth_generation=self._growth_generation,
        )

    def daily_handler(self) -> DailyCommandHandler:
        return self.daily

    def guide(self) -> GuideCommandHandler:
        return GuideCommandHandler(self.services.guide_application)

    def profile(self) -> ProfileCommandHandler:
        toolbox = self.services.toolbox
        return ProfileCommandHandler(
            account_reader=self.services.store,
            application=self.services.profile_application,
            present=self.presentation.render_profile,
            invalidate_cookie=self._invalidate_cookie,
            start_feedback=self.runtime.start_delayed_feedback,
            record_history=toolbox.record_growth if toolbox is not None else None,
            growth_generation=self._growth_generation,
        )

    def raid(self) -> RaidCommandHandler:
        return RaidCommandHandler(
            application=self.services.raid_application,
            render_overview=self.presentation.render_raid_overview,
            render_ranking=self.presentation.render_raid_ranking,
            invalidate_cookie=self._invalidate_cookie,
            start_feedback=self.runtime.start_delayed_feedback,
        )

    def tarot(self) -> TarotCommandHandler:
        return TarotCommandHandler(self.services.tarot)

    def tower(self) -> TowerCommandHandler:
        return TowerCommandHandler(self.services.tower_application)

    def has_arena(self) -> bool:
        return self.services.arena_application is not None

    def arena(self) -> ArenaCommandHandler:
        return ArenaCommandHandler(
            self.services.arena_application, enabled=True, web_routes=self.services.arena_web,
            render=self.presentation.try_t2i,
        )

    def portal(self) -> PortalCommandHandler:
        return PortalCommandHandler(
            portal_links=self.services.portal,
            public_base_url=self.public_base_url,
            allow_group_workspace=bool(self.config.get("allow_group_bind", False)),
        )

    def toolbox_handlers(self) -> dict[str, Any]:
        return build_toolbox_handlers(
            self.services.toolbox,
            render_grid=self.presentation.render_favorite_grid,
            render_solo=self.presentation.render_solo_raid,
        )
