# SPDX-License-Identifier: GPL-3.0-or-later
"""一个监听器承载各公开入口；装配阶段只登记路由，不监听端口。"""

from __future__ import annotations

from dataclasses import dataclass, replace

from ...features.arena.application import ArenaApplication
from ...integrations.arena.web_routes import ArenaWebRoutes
from ...integrations.web.service import BindingWebService
from ..providers.arena import create_arena_application
from ..providers.portal import PortalResources, create_portal_resources
from ..providers.shared import SharedResources
from ..providers.shiftypad import ShiftypadResources, create_shiftypad_resources
from ..providers.toolbox import ToolboxServices
from ..providers.web import create_binding_web_service
from .composition import CommandServices, GameQueries, StartupInputs


@dataclass(frozen=True, slots=True)
class WebEntrypoints:
    """共享绑定监听器，以及同实例下的可选和固定入口。"""

    binding: BindingWebService
    shiftypad: ShiftypadResources
    arena_application: ArenaApplication | None
    arena_routes: ArenaWebRoutes | None
    portal: PortalResources
    toolbox: ToolboxServices


def build_web_entrypoints(
    inputs: StartupInputs, shared: SharedResources,
    queries: GameQueries, commands: CommandServices,
) -> WebEntrypoints:
    """准备各入口依赖，再按原顺序挂到同一个绑定监听器。"""
    binding = create_binding_web_service(
        shared.store, shared.client, shared.extension_zip, inputs.config,
    )
    shiftypad = create_shiftypad_resources(
        data_dir=inputs.data_dir, store=shared.store, site_origin=binding.site_origin,
        config=inputs.config, clock=inputs.clock,
    )
    # 站点只读导入和 QQ UID 命令共享这一份存储和普通工具集合。
    toolbox = replace(
        commands.toolbox, shiftypad_web=shiftypad.web, shiftypad_readonly=shiftypad.readonly,
    )
    arena, arena_routes = _build_arena(inputs, shared, queries, binding)
    portal = create_portal_resources(
        site_origin=binding.site_origin, store=shared.store, config=inputs.config,
        calendar=commands.announcement.calendar_application,
        announcements=commands.announcement.application,
        guide=commands.guide, tower=commands.tower, tarot=commands.tarot, toolbox=toolbox,
        profile_application=queries.profile.application,
        character_application=queries.character.application,
        arena_application=arena, arena_web=arena_routes, voice_application=commands.voice,
        grid_resolver=queries.character.identity, directory_provider=inputs.directory_provider,
        clock=inputs.clock,
    )

    binding.add_route_installer(shiftypad.web.mount)
    if arena_routes is not None:
        binding.add_route_installer(arena_routes.mount)
    binding.add_route_installer(portal.hall.mount)
    binding.add_route_installer(portal.workspace.mount)
    return WebEntrypoints(binding, shiftypad, arena, arena_routes, portal, toolbox)


def _build_arena(
    inputs: StartupInputs, shared: SharedResources, queries: GameQueries,
    binding: BindingWebService,
) -> tuple[ArenaApplication | None, ArenaWebRoutes | None]:
    config = inputs.config
    if config.get("enable_arena") is not True:
        return None, None
    history = (
        inputs.data_dir / "arena-history.json"
        if config.get("arena_external_stats_enabled") is True else None
    )
    application = create_arena_application(
        inputs.plugin_dir, account_reader=shared.store, gateway=shared.client,
        identity=queries.character.identity, history_path=history,
    )
    routes = ArenaWebRoutes(
        application, origin=binding.site_origin,
        template_root=inputs.plugin_dir / "templates" / "arena_web",
        enabled=lambda: config.get("enable_arena") is True and config.get("arena_web_enabled") is True,
        assets=shared.asset_manager,
        listener_ready=lambda: binding.listening,
    )
    return application, routes
