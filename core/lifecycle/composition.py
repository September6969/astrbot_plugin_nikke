# SPDX-License-Identifier: GPL-3.0-or-later
"""面向用例的启动装配。共享实例由组合根创建，消费者只接收所需端口。"""

from __future__ import annotations

import logging
from collections.abc import Awaitable
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Callable, Mapping

from ...features.account.application import AccountApplication
from ...features.account.renewal import SessionRenewalService
from ...features.cdk.service import CdkService
from ...features.daily.actions import CommunityTaskService
from ...features.daily.runner import DailyRunner
from ...features.guide.application import GuideApplication
from ...features.tarot.service import TarotService
from ...features.tower.application import TowerApplication
from ...features.voice.application import VoiceApplication
from ..feedback import DelayedFeedbackManager
from ..privacy import safe_exception_message
from ..providers.account import create_account_application
from ..providers.announcement import AnnouncementResources, create_announcement_resources
from ..providers.campaign import CampaignResources, create_campaign_resources
from ..providers.cdk import create_cdk_service
from ..providers.character import CharacterResources, create_character_resources
from ..providers.content import create_guide_application, create_tower_application
from ..providers.daily import create_community_automation, create_daily_runner
from ..providers.feedback import create_feedback_manager
from ..providers.profile import ProfileResources, create_profile_resources
from ..providers.raid import RaidResources, create_raid_resources
from ..providers.shared import SharedResources
from ..providers.tarot import create_tarot_service
from ..providers.toolbox import ToolboxServices, create_toolbox_services
from ..providers.voice import create_voice_application

_CST = timezone(timedelta(hours=8))
logger = logging.getLogger("astrbot_plugin_nikke")


def beijing_now() -> datetime:
    return datetime.now(_CST)


@dataclass(frozen=True, slots=True)
class StartupInputs:
    """每次创建容器的装配参数。保留原 config 与目录回调，不复制运行时状态。"""

    plugin_dir: Path
    data_dir: Path
    config: dict[str, Any]
    directory_provider: Callable[[], Any] | None
    clock: Callable[[], datetime] = beijing_now

    def current_directory(self) -> Any:
        # 一次启动后的多次目录更新必须仍能被查询，不在装配时读取或冻结。
        if self.directory_provider is None:
            return ()
        return self.directory_provider()


@dataclass(frozen=True, slots=True)
class GameQueries:
    """共享官方网关的查询组；档案与战役共享同一个关卡解析器。"""

    account: AccountApplication
    character: CharacterResources
    campaign: CampaignResources
    profile: ProfileResources
    raid: RaidResources


@dataclass(frozen=True, slots=True)
class CommandServices:
    """命令、定时用例和本地资料的已装配依赖；此阶段不启动任务。"""

    cdk: CdkService
    feedback: DelayedFeedbackManager
    voice: VoiceApplication
    announcement: AnnouncementResources
    toolbox: ToolboxServices
    tarot: TarotService | None
    daily: DailyRunner
    community: CommunityTaskService
    renewal: SessionRenewalService
    guide: GuideApplication
    tower: TowerApplication


def build_game_queries(inputs: StartupInputs, shared: SharedResources) -> GameQueries:
    store, client = shared.store, shared.client
    create_task = shared.runtime_coordinator.create_task
    account = create_account_application(store)
    character = create_character_resources(
        inputs.plugin_dir, inputs.data_dir, account_reader=store, gateway=client,
        clock=inputs.clock, config=inputs.config, task_factory=create_task,
    )
    campaign = create_campaign_resources(
        inputs.plugin_dir, account_reader=store, gateway=client, clock=inputs.clock,
    )
    profile = create_profile_resources(
        gateway=client, campaign_resolver=campaign.resolver, clock=inputs.clock,
    )
    raid = create_raid_resources(
        account_reader=store, gateway=client, clock=inputs.clock, task_factory=create_task,
    )
    return GameQueries(account, character, campaign, profile, raid)


def build_command_services(
    inputs: StartupInputs, shared: SharedResources, queries: GameQueries,
) -> CommandServices:
    store, client = shared.store, shared.client
    coordinator = shared.runtime_coordinator
    cdk = create_cdk_service(client)
    feedback = create_feedback_manager(coordinator)
    voice = create_voice_application(
        inputs.plugin_dir, inputs.data_dir, settings_store=store,
        task_factory=coordinator.create_task, config=inputs.config,
        directory_provider=inputs.directory_provider,
    )
    announcement = create_announcement_resources(
        inputs.data_dir, store=store, task_factory=coordinator.create_task,
    )
    toolbox = _build_toolbox(inputs, shared, queries.character, announcement)
    tarot = create_tarot_service(inputs.plugin_dir, inputs.data_dir)
    daily = create_daily_runner(client=client, store=store, config=inputs.config)
    community, renewal = create_community_automation(
        client=client, store=store, config=inputs.config, runner=daily,
    )
    return CommandServices(
        cdk=cdk, feedback=feedback, voice=voice, announcement=announcement,
        toolbox=toolbox, tarot=tarot, daily=daily, community=community, renewal=renewal,
        guide=create_guide_application(inputs.plugin_dir),
        tower=create_tower_application(inputs.plugin_dir),
    )


def _build_toolbox(
    inputs: StartupInputs, shared: SharedResources,
    character: CharacterResources, announcement: AnnouncementResources,
) -> ToolboxServices:
    def load_roster_summary(account: Mapping[str, Any]) -> Awaitable[Any]:
        return shared.client.get_roster(account, include_details=False)

    def load_character_card(actor_id: str, query: str) -> Awaitable[Any]:
        return character.application.character_card(actor_id, query, inputs.current_directory())

    return create_toolbox_services(
        plugin_dir=inputs.plugin_dir, data_dir=inputs.data_dir,
        store=shared.store, account_reader=shared.store,
        calendar=announcement.calendar_application, announcements=announcement.service,
        roster_loader=load_roster_summary, profile_loader=shared.client.get_profile,
        card_loader=load_character_card, config=inputs.config, clock=inputs.clock,
    )


def close_unpublished_resources(shared: SharedResources) -> None:
    """装配中途失败时释放已创建的同步资源，不掩盖原始错误。

    网关和其他异步服务此时尚未启动，不接管宿主的正常逆序关闭流程。
    """
    try:
        shared.asset_manager.close()
    except Exception as exc:
        logger.warning("[NIKKE] 未装配完成的素材清理失败：%s", safe_exception_message(exc))
