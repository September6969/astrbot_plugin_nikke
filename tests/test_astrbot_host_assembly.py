# SPDX-License-Identifier: GPL-3.0-or-later
"""用真实 AstrBot 和正式容器验证命令装配、权限、启动与停止边界。"""

from __future__ import annotations

import asyncio
from dataclasses import dataclass
from datetime import datetime, timezone
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

import pytest

from astrbot.api.star import Star
from astrbot_plugin_nikke import main
from test_command_routing_contract import Event


class GroupUser(Event):
    def is_admin(self) -> bool:
        return False


@pytest.fixture
def offline_host(tmp_path, monkeypatch):
    """用生产容器，仅替换外部网络 I/O，保留生命周期和正式用例。"""
    monkeypatch.chdir(tmp_path)
    origin_factory = main.create_container
    finished_preload = asyncio.Event()
    events: list[str] = []
    rows = [{"resource_id": "581", "name_cn": "离线角色"}]
    containers = []

    def create(*args, **kwargs):
        services = origin_factory(*args, **kwargs)
        containers.append(services)

        async def web_start(host, port):
            assert callable(services.portal.bridge.send_to_qq)
            assert (host, port) == ("127.0.0.1", 6211)
            events.append("web-start")

        async def stop():
            events.append("web-stop")

        async def preload():
            finished_preload.set()

        real_client_close = services.client.aclose

        async def client_close():
            await real_client_close()
            events.append("client-close")

        monkeypatch.setattr(services.web, "start", web_start)
        monkeypatch.setattr(services.web, "stop", stop)
        monkeypatch.setattr(services.client, "aclose", client_close)
        monkeypatch.setattr(services.client, "get_directory", AsyncMock(return_value=rows))
        monkeypatch.setattr(services.asset_manager.nikke_db, "get_l2d_index", Mock(return_value={}))
        monkeypatch.setattr(services.asset_manager.nikke_db, "get_l2d_file_tree", Mock(return_value=None))
        for hook in ("note_official_directory", "retry_pending_metadata"):
            if hasattr(services.asset_manager.nikke_db, hook):
                monkeypatch.setattr(services.asset_manager.nikke_db, hook, Mock())
        monkeypatch.setattr(services.character_application, "preload_stat_resources", preload)
        monkeypatch.setattr(services.tower_application, "preload", AsyncMock())
        monkeypatch.setattr(services.announcement_application, "sync_announcements", AsyncMock())
        monkeypatch.setattr(services.calendar_application, "refresh_schedule", AsyncMock())
        return services

    monkeypatch.setattr(main, "create_container", create)
    return SimpleNamespace(
        events=events, finished=finished_preload, rows=rows, containers=containers,
        context=SimpleNamespace(send_message=AsyncMock()),
    )


def _config(*, arena=False):
    return {
        "web_host": "127.0.0.1",
        "web_port": 6211,
        "allow_group_bind": False,
        "enable_arena": arena,
        "daily_hour": 23,
        "summary_hour": 23,
    }


async def _route(plugin, event, command, arg1="", arg2=""):
    replies = [reply async for reply in plugin.nikke(event, command, arg1, arg2)]
    assert len(replies) == 1 and replies[0][0] == "plain"
    return replies[0][1]


@pytest.mark.asyncio
@pytest.mark.parametrize("arena", [False, True])
async def test_full_plugin_routes_and_starts_after_shared_host_is_bound(offline_host, arena) -> None:
    plugin = main.NikkePlugin(offline_host.context, _config(arena=arena))
    plugin.runtime.scheduler._clock = lambda: datetime(2026, 1, 1, tzinfo=timezone.utc)
    try:
        assert isinstance(plugin, Star)
        assert (plugin.handlers.arena is not None) is arena
        assert plugin.handlers.info_feeds is not None and plugin.handlers.toolbox is None
        assert plugin.runtime.scheduler._run_daily.__self__ is plugin.handlers.daily
        assert plugin.runtime.scheduler._send_summary.__self__ is plugin.handlers.daily
        assert plugin.adapters.voice._application is plugin.services.voice_application
        assert plugin.handlers.account._application is plugin.services.account_application
        assert plugin.services.portal.bridge.render_t2i == plugin.presentation.try_t2i
        assert plugin.runtime.start() is plugin.runtime.start()
        await asyncio.wait_for(offline_host.finished.wait(), timeout=3)
        assert offline_host.events == ["web-start"]

        reply = await _route(plugin, Event(), "管理", "健康")
        assert "目录：1" in reply and "127.0.0.1:6211" in reply
        assert plugin._directory is offline_host.rows
        assert "仅管理员" in await _route(plugin, GroupUser(), "管理", "健康")
        assert "请私聊" in await _route(plugin, GroupUser(), "账号", "绑定")
        legacy_bind = await _route(plugin, GroupUser(), "bind")
        assert "请私聊" in legacy_bind and "https://" not in legacy_bind
        assert "没有绑定账号" in await _route(plugin, GroupUser(), "status")
    finally:
        await plugin.terminate()
        await plugin.close()

    assert offline_host.events == ["web-start", "web-stop", "client-close"]
    assert plugin.services.runtime_coordinator.closed
    assert plugin.services.runtime_coordinator.active_task_count == 0
    offline_host.context.send_message.assert_not_awaited()


@pytest.mark.asyncio
async def test_factory_keeps_disabled_tools_cold_and_passes_optional_account_port(
    offline_host, monkeypatch, tmp_path,
) -> None:
    from astrbot_plugin_nikke.adapters.astrbot import assembly, command_bindings

    config = main.normalize_runtime_config(_config())
    services = main.create_container(main._PACKAGE_DIR, tmp_path / "cold", config)
    services.toolbox = None
    current = command_bindings.AccountCommandHandler
    expected = Mock(return_value="离线素材诊断")
    observed = []

    def account_with_diagnostics(*, asset_diagnostics, **kwargs):
        observed.append(asset_diagnostics)
        return current(**kwargs)

    monkeypatch.setattr(command_bindings, "AccountCommandHandler", account_with_diagnostics)
    try:
        bound = assembly.build_astrbot_assembly(
            services=services, context=offline_host.context, config=config, plugin_dir=main._PACKAGE_DIR,
            data_dir=tmp_path / "cold", web_host="127.0.0.1", web_port=6211,
            public_base_url="https://example.invalid", html_render=lambda: None,
            directory_provider=lambda: [], on_directory_loaded=lambda _: None,
            asset_diagnostics=expected,
        )
        assert observed == [expected]
        expected.assert_not_called()
        assert bound.handlers.arena is None and bound.handlers.toolbox is None
        assert all(getattr(bound.handlers, field) is None for field in (
            "info_feeds", "calc_tools", "solo_raid", "shiftypad", "growth", "favorite_grid",
        ))
        assert bound.handlers.account is not None
        assert services.runtime_coordinator.active_task_count == 0
        assert services.portal.bridge.send_to_qq is None
        assert offline_host.events == []
    finally:
        await services.runtime_coordinator.close()


def test_unbound_slots_and_compatibility_injections_keep_clear_contract() -> None:
    from astrbot_plugin_nikke.adapters.astrbot.collections import PluginCommandHandlers

    legacy_toolbox = object()
    assert PluginCommandHandlers(toolbox=legacy_toolbox).toolbox is legacy_toolbox

    @dataclass
    class MissingSlot(PluginCommandHandlers):
        extra_handler: object | None = None

    with pytest.raises(RuntimeError, match="缺少来源：extra_handler"):
        MissingSlot.bind(object())


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("fault", "error"),
    [("toolbox", "缺：shiftypad；多：wrong_slot"), ("primary", "缺少有效处理器：guide")],
)
async def test_miswired_registry_is_rejected_before_host_starts(offline_host, monkeypatch, fault, error) -> None:
    from astrbot_plugin_nikke.adapters.astrbot import command_bindings

    if fault == "toolbox":
        original = command_bindings.CommandBindings.toolbox_handlers

        def broken(self):
            tools = original(self)
            tools["wrong_slot"] = tools.pop("shiftypad")
            return tools

        monkeypatch.setattr(command_bindings.CommandBindings, "toolbox_handlers", broken)
    else:
        monkeypatch.setattr(command_bindings, "GuideCommandHandler", lambda _: object())
    try:
        with pytest.raises(RuntimeError, match=error):
            main.NikkePlugin(offline_host.context, _config())
        assert offline_host.events == []
        assert offline_host.containers[0].runtime_coordinator.active_task_count == 0
    finally:
        for container in offline_host.containers:
            await container.runtime_coordinator.close()
