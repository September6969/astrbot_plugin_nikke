# SPDX-License-Identifier: GPL-3.0-or-later
"""一次性构造 AstrBot 宿主接线；由入口决定何时移交并启动。"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from ...application.commands.community_automation import CommunityAutomationHandler
from ...application.commands.daily import DailyCommandHandler
from .collections import AstrBotAdapterCollection, PluginCommandHandlers
from .command_adapter import AstrBotCommandAdapter
from .command_bindings import CommandBindings
from .command_presentation import AstrBotCommandPresentation
from .runtime import AstrBotRuntimeAdapter
from .voice_adapter import AstrBotVoiceAdapter


@dataclass(frozen=True, slots=True)
class AstrBotAssembly:
    """持有同一套应用服务上的接线结果；自身不拥有任务生命周期。"""

    adapters: AstrBotAdapterCollection
    presentation: AstrBotCommandPresentation
    runtime: AstrBotRuntimeAdapter
    handlers: PluginCommandHandlers


def build_astrbot_assembly(
    *,
    services: Any,
    context: Any,
    config: dict[str, Any],
    plugin_dir: Path,
    data_dir: Path,
    web_host: str,
    web_port: int,
    public_base_url: str,
    html_render: Callable[[], Any],
    directory_provider: Callable[[], list[dict[str, Any]]],
    on_directory_loaded: Callable[[list[dict[str, Any]]], None],
    asset_diagnostics: Callable[[str], str] | None = None,
) -> AstrBotAssembly:
    adapters = AstrBotAdapterCollection(
        command=AstrBotCommandAdapter(),
        voice=AstrBotVoiceAdapter(services.voice_application),
    )
    presentation = AstrBotCommandPresentation(services=services, html_render=html_render, context=context)
    community = CommunityAutomationHandler(
        tasks=services.community_tasks, renewal=services.session_renewal,
        store=services.store, config=config, send_notice=presentation.send_daily_notice,
    )
    # 手动命令与定时任务共用唯一的 Daily 实例，避免重复绑定自动结果回调。
    daily = DailyCommandHandler(
        account_reader=services.store, store=services.store, runner=services.daily_runner,
        client=services.client, config=config, format_summary=presentation.format_daily_summary,
        send_summary=presentation.send_summary, send_notice=presentation.send_daily_notice,
        extra_automation=community,
    )
    runtime = AstrBotRuntimeAdapter(
        coordinator=services.runtime_coordinator, services=services, context=context,
        plugin_dir=plugin_dir, data_dir=data_dir, config=config, web_host=web_host, web_port=web_port,
        run_daily=daily.run_all_daily, send_summary=daily.send_automatic_summary,
        on_directory_loaded=on_directory_loaded,
    )
    handlers = PluginCommandHandlers.bind(CommandBindings(
        services=services, config=config, public_base_url=public_base_url,
        directory_provider=directory_provider, presentation=presentation, runtime=runtime,
        daily=daily, community=community, asset_diagnostics=asset_diagnostics,
    ))
    return AstrBotAssembly(adapters=adapters, presentation=presentation, runtime=runtime, handlers=handlers)
