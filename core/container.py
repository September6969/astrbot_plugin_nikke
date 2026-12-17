# SPDX-License-Identifier: GPL-3.0-or-later
"""插件组合根。按共享资源、应用端口、宿主入口的顺序构建旧容器接口。"""

from __future__ import annotations

from contextlib import ExitStack
from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING, Any, Callable

if TYPE_CHECKING:
    from ..features.account.application import AccountApplication
    from ..features.character.builder import CharacterCardBuilder
    from ..integrations.blablalink.client import BlaBlaClient
    from .asset_manager import AssetManager
    from .feedback import DelayedFeedbackManager

from ..features.announcement.application import AnnouncementApplication
from ..features.announcement.service import AnnouncementService
from ..features.calendar.service import CalendarService
from ..features.calendar.application import CalendarApplication
from ..features.campaign.application import CampaignApplication
from ..features.campaign.builder import CampaignHistoryBuilder
from ..features.campaign.stage_resolver import CampaignStageResolver
from ..features.cdk.service import CdkService
from ..features.character.application import CharacterApplication
from ..features.character.identity import CharacterDirectoryResolver
from ..integrations.character.stat_resources import CharacterStatResourceLoader
from ..features.daily.runner import DailyRunner
from ..features.guide.application import GuideApplication
from ..features.profile.builder import ProfileBuilder
from ..features.profile.application import ProfileApplication
from ..features.raid.application import RaidApplication
from ..features.raid.builder import UnionRaidBuilder
from ..features.tarot.service import TarotService
from ..features.tower.application import TowerApplication
from ..features.voice.application import VoiceApplication
from ..integrations.web.service import BindingWebService
from ..features.arena.application import ArenaApplication
from ..integrations.arena.web_routes import ArenaWebRoutes
from ..features.daily.actions import CommunityTaskService
from ..features.account.renewal import SessionRenewalService
from .lifecycle.coordinator import RuntimeCoordinator
from .storage import NikkeStore
from .lifecycle.composition import (
    StartupInputs,
    build_command_services,
    build_game_queries,
    close_unpublished_resources,
)
from .lifecycle.web_wiring import build_web_entrypoints
from .providers.portal import PortalResources
from .providers.shared import create_shared_resources
from .providers.toolbox import ToolboxServices


@dataclass
class ServiceContainer:
    """保留宿主及既有集成使用的容器字段；具体装配由下层阶段完成。"""

    plugin_dir: Path
    data_dir: Path
    config: dict[str, Any]
    extension_zip: Path
    store: NikkeStore
    account_application: AccountApplication
    character_application: CharacterApplication
    character_stat_resources: CharacterStatResourceLoader
    client: BlaBlaClient
    character_builder: CharacterCardBuilder
    character_identity: CharacterDirectoryResolver
    asset_manager: AssetManager
    campaign_resolver: CampaignStageResolver
    profile_builder: ProfileBuilder
    profile_application: ProfileApplication
    raid_builder: UnionRaidBuilder
    raid_application: RaidApplication
    campaign_builder: CampaignHistoryBuilder
    campaign_application: CampaignApplication
    cdk_service: CdkService
    runtime_coordinator: RuntimeCoordinator
    feedback_manager: DelayedFeedbackManager
    voice_application: VoiceApplication
    announcements: AnnouncementService
    announcement_application: AnnouncementApplication
    calendar: CalendarService
    calendar_application: CalendarApplication
    tarot: TarotService | None
    guide_application: GuideApplication
    web: BindingWebService
    daily_runner: DailyRunner
    tower_application: TowerApplication
    community_tasks: CommunityTaskService
    session_renewal: SessionRenewalService
    arena_application: ArenaApplication | None = None
    arena_web: ArenaWebRoutes | None = None
    toolbox: ToolboxServices | None = None
    shiftypad_web: Any | None = None
    shiftypad_readonly: Any | None = None
    portal: PortalResources | None = None


def create_container(
    plugin_dir: Path,
    data_dir: Path,
    config: dict[str, Any],
    *,
    directory_provider: Callable[[], Any] | None = None,
) -> ServiceContainer:
    """先确保完整装配，再把这些资源交给宿主统一启动和关闭。"""
    shared = create_shared_resources(plugin_dir, data_dir, config)
    inputs = StartupInputs(plugin_dir, data_dir, config, directory_provider)
    with ExitStack() as pending:
        pending.callback(close_unpublished_resources, shared)
        queries = build_game_queries(inputs, shared)
        commands = build_command_services(inputs, shared, queries)
        web = build_web_entrypoints(inputs, shared, queries, commands)
        announcement = commands.announcement
        container = ServiceContainer(
            plugin_dir=plugin_dir,
            data_dir=data_dir,
            config=config,
            extension_zip=shared.extension_zip,
            store=shared.store,
            client=shared.client,
            asset_manager=shared.asset_manager,
            runtime_coordinator=shared.runtime_coordinator,
            account_application=queries.account,
            character_application=queries.character.application,
            character_stat_resources=queries.character.stat_resources,
            character_builder=queries.character.builder,
            character_identity=queries.character.identity,
            campaign_resolver=queries.campaign.resolver,
            campaign_builder=queries.campaign.builder,
            campaign_application=queries.campaign.application,
            profile_builder=queries.profile.builder,
            profile_application=queries.profile.application,
            raid_builder=queries.raid.builder,
            raid_application=queries.raid.application,
            cdk_service=commands.cdk,
            feedback_manager=commands.feedback,
            voice_application=commands.voice,
            announcements=announcement.service,
            announcement_application=announcement.application,
            calendar=announcement.calendar,
            calendar_application=announcement.calendar_application,
            tarot=commands.tarot,
            guide_application=commands.guide,
            tower_application=commands.tower,
            daily_runner=commands.daily,
            community_tasks=commands.community,
            session_renewal=commands.renewal,
            web=web.binding,
            arena_application=web.arena_application,
            arena_web=web.arena_routes,
            toolbox=web.toolbox,
            shiftypad_web=web.shiftypad.web,
            shiftypad_readonly=web.shiftypad.readonly,
            portal=web.portal,
        )
        # 正常返回后由现有 AstrBot 运行时登记逆序清理，避免装配组重复关闭。
        pending.pop_all()
        return container
