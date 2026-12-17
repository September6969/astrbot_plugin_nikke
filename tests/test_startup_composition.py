# SPDX-License-Identifier: GPL-3.0-or-later
"""真实 AstrBot 入口启动到关闭的装配合同；只有外部数据源被替换。"""

from __future__ import annotations

import asyncio
from dataclasses import fields
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

import pytest
from aiohttp import ClientSession

from astrbot_plugin_nikke.core import container as composition_root
from astrbot_plugin_nikke.core.lifecycle.coordinator import RuntimeCoordinator
from astrbot_plugin_nikke.core.lifecycle.scheduler import RuntimeScheduler
from astrbot_plugin_nikke.features.character.application import CharacterApplication
from astrbot_plugin_nikke.integrations.blablalink.client import BlaBlaClient
from astrbot_plugin_nikke.integrations.character.stat_resources import CharacterStatResourceLoader
from astrbot_plugin_nikke.integrations.nikke_db.provider import NikkeDbProvider
from astrbot_plugin_nikke.integrations.web.service import BindingWebService
from astrbot_plugin_nikke.main import NikkePlugin


async def boot_and_observe(monkeypatch, tmp_path, *, arena: bool, arena_web: bool):
    monkeypatch.chdir(tmp_path)
    # 保持真实启动、扩展打包、注册路由和停止；只离线替换对外 I/O 及定时 tick。
    initial = [{"name_code": "1", "name": "启动合成角色"}]
    monkeypatch.setattr(BlaBlaClient, "get_directory", AsyncMock(return_value=initial))
    monkeypatch.setattr(NikkeDbProvider, "get_l2d_index", Mock(return_value={}))
    monkeypatch.setattr(NikkeDbProvider, "get_l2d_file_tree", Mock(return_value={}))
    monkeypatch.setattr(CharacterStatResourceLoader, "load_base", Mock(return_value={}))
    monkeypatch.setattr(RuntimeScheduler, "tick", AsyncMock())
    roster_reader = AsyncMock(return_value=[])
    card_reader = AsyncMock(return_value="合成角色卡")
    monkeypatch.setattr(BlaBlaClient, "get_roster", roster_reader)
    monkeypatch.setattr(CharacterApplication, "character_card", card_reader)

    real_start = BindingWebService.start

    async def start_on_loopback(self, host, port):
        assert host == "127.0.0.1"
        await real_start(self, host, 0)

    monkeypatch.setattr(BindingWebService, "start", start_on_loopback)
    registered = []
    register_cleanup = RuntimeCoordinator.register_cleanup

    def observe_registration(owner, name, cleanup):
        # 真实登记保持不变；通过登记边界观察，不依赖协调器内部容器形状。
        register_cleanup(owner, name, cleanup)
        registered.append((owner, name))

    monkeypatch.setattr(RuntimeCoordinator, "register_cleanup", observe_registration)
    context = SimpleNamespace(send_message=AsyncMock(return_value=True))
    plugin = NikkePlugin(context, {
        "web_host": "127.0.0.1",
        "public_base_url": "https://example.invalid",
        "enable_arena": arena,
        "arena_web_enabled": arena_web,
        "enable_shiftypad_readonly": True,
    })
    services = plugin.services
    owner = services.runtime_coordinator
    try:
        # 登记启动任务不等于已完成初始化。协调器可在登记时即进入 STARTING。
        startup = owner._start_task
        assert startup is not None and not startup.done()
        assert plugin.runtime.start() is startup
        assert owner.active_task_count == 1
        assert services.web.runner is None and plugin._directory == []
        BlaBlaClient.get_directory.assert_not_awaited()
        NikkeDbProvider.get_l2d_index.assert_not_called()
        NikkeDbProvider.get_l2d_file_tree.assert_not_called()
        CharacterStatResourceLoader.load_base.assert_not_called()
        RuntimeScheduler.tick.assert_not_awaited()

        async with asyncio.timeout(5):
            while owner.state != "RUNNING":
                await asyncio.sleep(0.01)
        assert plugin._directory is initial
        assert services.config is plugin.config
        assert services.web.store is services.store
        assert services.web.client is services.client
        assert services.profile_builder.campaign_resolver is services.campaign_resolver
        assert services.character_application._identity is services.character_identity
        assert services.portal.hall.calendar is services.calendar_application
        assert services.calendar.application is services.calendar_application
        assert services.portal.hall.toolbox is services.toolbox
        assert services.portal.workspace.toolbox is services.toolbox
        assert services.toolbox.shiftypad_readonly is services.shiftypad_readonly
        assert services.toolbox.shiftypad_web is services.shiftypad_web
        assert services.daily_runner.store is services.store
        assert services.community_tasks.account_lock == services.daily_runner._account_lock
        assert services.session_renewal.account_lock == services.daily_runner._account_lock
        assert all(callback.__self__ is owner for callback in (
            services.client._task_factory,
            services.character_application._task_factory,
            services.raid_application._task_factory,
            services.calendar._task_factory,
            services.calendar_application._task_factory,
            services.feedback_manager._task_factory,
            services.voice_application._provider._task_factory,
        ))
        assert services.extension_zip.is_file()
        assert (services.arena_application is not None) is arena
        assert (services.arena_web is not None) is arena
        if services.arena_web is not None:
            assert services.arena_web.assets is services.asset_manager
            assert services.arena_web.application is services.arena_application
            assert services.arena_web.listener_ready()

        # 角色目录用晚绑定：启动后替换目录，语音、个人工作台和 QQ 角色工具都读取新值。
        updated = [{"name_code": "2", "name": "更新后的合成角色"}]
        plugin._apply_directory(updated)
        assert services.voice_application._directory_provider() is updated
        assert services.portal.workspace._directory_provider() is updated
        assert await services.toolbox.card_loader("fake-user", "角色") == "合成角色卡"
        assert card_reader.await_args.args == ("fake-user", "角色", updated)
        await services.toolbox.roster_loader({"qq_id": "fake-user"})
        assert roster_reader.await_args.kwargs == {"include_details": False}

        # 真站点仅监听回环，使用真实 aiohttp 路由和安全中间件；不创建账号或发送 QQ。
        runner = services.web.runner
        assert runner is not None
        port = runner.addresses[0][1]
        endpoints = {
            "/healthz": 200,
            "/hall/api/bootstrap": 200,
            "/workspace/api/bootstrap": 401,
            "/shiftypad/api/state": 401,
            "/arena/api/roster": 401 if arena_web else (404 if arena else 405),
        }
        observed = {}
        async with ClientSession() as http:
            for path, expected in endpoints.items():
                async with http.get(f"http://127.0.0.1:{port}{path}", allow_redirects=False) as response:
                    body = (
                        await response.json()
                        if response.content_type == "application/json" else await response.text()
                    )
                    headers = {
                        key: response.headers.get(key)
                        for key in ("X-Content-Type-Options", "Cache-Control", "Content-Security-Policy")
                    }
                    observed[path] = [response.status, body, headers]
                    assert response.status == expected, path
        assert all(registry_owner is owner for registry_owner, _ in registered)
        cleanup = [name for _, name in registered]
        assert cleanup[:2] == ["client", "calendar"] and cleanup[-1] == "web"
        installers = [item.__self__.__class__.__name__ for item in services.web._route_installers]
        assert installers == [
            "ShiftypadWebService", *(["ArenaWebRoutes"] if arena else []),
            "HallWebService", "WorkspaceWebService",
        ]
        return {
            "fields": [item.name for item in fields(type(services))],
            "endpoints": observed,
            "installers": installers,
            "cleanup": cleanup,
        }
    finally:
        await asyncio.wait_for(plugin.terminate(), timeout=5)
        assert owner.state == "CLOSED" and owner.active_task_count == 0
        assert services.web.runner is None
        assert services.client.closed and services.asset_manager._closed
        context.send_message.assert_not_awaited()


@pytest.mark.asyncio
@pytest.mark.parametrize(("arena", "arena_web"), [(False, False), (True, False), (True, True)])
async def test_astrbot_bootstrap_assembles_and_closes_the_same_owners(
    monkeypatch, tmp_path, arena, arena_web,
):
    await boot_and_observe(monkeypatch, tmp_path, arena=arena, arena_web=arena_web)


@pytest.mark.parametrize("cleanup_raises", [False, True])
def test_failed_assembly_closes_assets_without_masking_original_failure(
    monkeypatch, tmp_path, cleanup_raises,
):
    captured = []
    original = composition_root.create_shared_resources

    def tracked(*args, **kwargs):
        shared = original(*args, **kwargs)
        real_close = shared.asset_manager.close

        def close():
            real_close()
            if cleanup_raises:
                raise OSError("测试清理失败")

        shared.asset_manager.close = Mock(side_effect=close)
        captured.append(shared)
        return shared

    monkeypatch.setattr(composition_root, "create_shared_resources", tracked)
    root = Path(__file__).resolve().parents[1]
    with pytest.raises(ValueError, match="绑定服务公网地址"):
        composition_root.create_container(root, tmp_path, {"public_base_url": "http://example.invalid"})

    assert len(captured) == 1
    shared = captured[0]
    shared.asset_manager.close.assert_called_once()
    assert shared.asset_manager._closed
    assert shared.runtime_coordinator.state == "NEW"
    assert shared.runtime_coordinator.active_task_count == 0


@pytest.fixture
def unstarted_binding(tmp_path):
    from astrbot_plugin_nikke.core.storage import NikkeStore

    return BindingWebService(NikkeStore(tmp_path), BlaBlaClient(2), tmp_path / "extension.zip")


@pytest.mark.asyncio
async def test_binding_port_conflict_is_not_ready_and_same_service_can_retry(unstarted_binding):
    import socket

    binding = unstarted_binding
    try:
        with socket.socket() as busy:
            busy.bind(("127.0.0.1", 0))
            busy.listen()
            host, port = busy.getsockname()
            with pytest.raises(OSError):
                await binding.start(host, port)
            assert binding.runner is None and not binding.listening
        await binding.start(host, port)
        assert binding.listening and binding.runner.addresses == [(host, port)]
    finally:
        await binding.stop()
    assert not binding.listening


@pytest.mark.asyncio
async def test_simultaneous_starts_publish_one_listener(unstarted_binding, monkeypatch):
    from aiohttp import web

    binding = unstarted_binding
    real_start = web.TCPSite.start
    calls = []

    async def tracked(site):
        calls.append(site)
        await real_start(site)

    monkeypatch.setattr(web.TCPSite, "start", tracked)
    try:
        await asyncio.gather(binding.start("127.0.0.1", 0), binding.start("127.0.0.1", 0))
        assert len(calls) == 1
        assert binding.listening and len(binding.runner.addresses) == 1
    finally:
        await binding.stop()


@pytest.mark.asyncio
@pytest.mark.parametrize("cancel", [False, True], ids=["停止并淘汰排队启动", "任务取消"])
async def test_inflight_listener_never_publishes_after_stop_or_cancel(
    unstarted_binding, monkeypatch, cancel,
):
    from aiohttp import web

    binding = unstarted_binding
    real_start = web.TCPSite.start
    started, release = asyncio.Event(), asyncio.Event()
    runners = []

    async def gated(site):
        runners.append(site._runner)
        started.set()
        await release.wait()
        await real_start(site)

    monkeypatch.setattr(web.TCPSite, "start", gated)
    task = asyncio.create_task(binding.start("127.0.0.1", 0))
    pending = []
    try:
        await asyncio.wait_for(started.wait(), timeout=2)
        assert binding.runner is None and not binding.listening
        if cancel:
            task.cancel()
            with pytest.raises(asyncio.CancelledError):
                await task
        else:
            another_start = asyncio.create_task(binding.start("127.0.0.1", 0))
            stopping = asyncio.create_task(binding.stop())
            pending.extend((another_start, stopping))
            await asyncio.sleep(0)
            release.set()
            outcomes = await asyncio.wait_for(
                asyncio.gather(task, another_start, stopping, return_exceptions=True), timeout=2,
            )
            assert all(isinstance(value, RuntimeError) and "停止请求" in str(value) for value in outcomes[:2])
            assert outcomes[2] is None

        assert len(runners) == 1 and not runners[0].sites and not runners[0].addresses
        assert binding.runner is None and not binding.listening
    finally:
        release.set()
        await asyncio.gather(task, *pending, return_exceptions=True)
        await binding.stop()
