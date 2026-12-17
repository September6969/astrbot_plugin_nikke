# SPDX-License-Identifier: GPL-3.0-or-later
"""真实 AstrBot 装配入口的离线黄金链路；不连接外部服务。"""

import ast
import asyncio
import os
from pathlib import Path
from warnings import catch_warnings, simplefilter
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from astrbot_plugin_nikke.application.commands.daily import DailyCommandHandler
from astrbot_plugin_nikke.core.asset_manager import AssetManager
from astrbot_plugin_nikke.core.feedback import DelayedFeedbackManager
from astrbot_plugin_nikke.core.lifecycle.scheduler import RuntimeScheduler
from astrbot_plugin_nikke.core.storage import NikkeStore
from astrbot_plugin_nikke.features.calendar.service import CalendarService
from astrbot_plugin_nikke.features.character.application import CharacterApplication
from astrbot_plugin_nikke.features.tower.application import TowerApplication
from astrbot_plugin_nikke.features.voice.application import VoiceApplication
from astrbot_plugin_nikke.features.web_portal import PortalSessionStore
from astrbot_plugin_nikke.integrations.blablalink.client import BlaBlaClient
from astrbot_plugin_nikke.integrations.nikke_calc.engine import SoloRaidDamageEngine
from astrbot_plugin_nikke.integrations.nikke_db.provider import NikkeDbProvider
from astrbot_plugin_nikke.integrations.web.portal_bridge import PortalHostBridge
from astrbot_plugin_nikke.integrations.web.service import BindingWebService
from astrbot_plugin_nikke import main as plugin_entry
from astrbot_plugin_nikke.main import NikkePlugin


class _Event:
    message_str = "#妮姬 工作台"
    unified_msg_origin = "synthetic:FriendMessage:fixture"
    is_at_or_wake_command = False

    def get_sender_id(self):
        return "synthetic-user"

    def get_platform_name(self):
        return "synthetic"

    def is_private_chat(self):
        return True

    def is_admin(self):
        return False

    def plain_result(self, text):
        return ("text", text)


@pytest.mark.asyncio
@pytest.mark.parametrize("listener_fails", [False, True])
async def test_real_plugin_assembly_shares_resources_and_unwinds(tmp_path, monkeypatch, listener_fails):
    monkeypatch.chdir(tmp_path)
    events = []
    constructed = {}
    readiness = asyncio.Event()
    source_reads = []
    directory = [{"name_code": 581, "name_zh_cn": "合成角色", "resource_id": "c581"}]

    def watch_construction(cls):
        init = cls.__init__

        def traced(self, *args, **kwargs):
            init(self, *args, **kwargs)
            constructed.setdefault(cls, []).append(self)

        monkeypatch.setattr(cls, "__init__", traced)

    for cls in (NikkeStore, BlaBlaClient, AssetManager, DailyCommandHandler):
        watch_construction(cls)

    attach = PortalHostBridge.attach

    def traced_attach(self, **callbacks):
        events.append("attach")
        return attach(self, **callbacks)

    monkeypatch.setattr(PortalHostBridge, "attach", traced_attach)

    async def start_web(self, host, port):
        assert (host, port) == ("127.0.0.1", 6210)
        assert events.count("attach") == 1
        canonical = {route.resource.canonical for route in self.app().router.routes()}
        assert {"/healthz", "/api/bind/session", "/hall/api/bootstrap",
                "/workspace/api/bootstrap", "/shiftypad/api/state"} <= canonical
        events.append("listen")
        if listener_fails:
            raise OSError("模拟监听失败")

    async def get_directory(self):
        assert constructed[BlaBlaClient] == [self]
        events.append("directory")
        return directory

    async def preload_tower(self):
        events.append("tower")

    async def preload_character(self):
        events.append("stats")

    async def scheduler(self):
        events.append("scheduler")
        readiness.set()
        try:
            await asyncio.Event().wait()
        finally:
            events.append("scheduler-stopped")

    def get_index(self, *, allow_remote):
        source_reads.append(("index", allow_remote))
        return {}

    def get_tree(self, *, allow_remote, deadline=None):
        source_reads.append(("tree", allow_remote))
        if allow_remote:
            assert deadline is not None and deadline > 0
        return {}

    monkeypatch.setattr(BindingWebService, "start", start_web)
    monkeypatch.setattr(BlaBlaClient, "get_directory", get_directory)
    monkeypatch.setattr(TowerApplication, "preload", preload_tower)
    monkeypatch.setattr(CharacterApplication, "preload_stat_resources", preload_character)
    monkeypatch.setattr(RuntimeScheduler, "run", scheduler)
    monkeypatch.setattr(NikkeDbProvider, "get_l2d_index", get_index)
    monkeypatch.setattr(NikkeDbProvider, "get_l2d_file_tree", get_tree)

    async def forbidden_remote(self, *args, **kwargs):
        raise AssertionError("离线启停测试不应进入真实 HTTP 客户端")

    monkeypatch.setattr(BlaBlaClient, "_get_client", forbidden_remote)
    monkeypatch.setattr(BlaBlaClient, "_get_public_client", forbidden_remote)

    def watch_cleanup(cls, name, label, *, synchronous=False):
        if synchronous:
            def close(self):
                events.append(label)
        else:
            async def close(self):
                events.append(label)
        monkeypatch.setattr(cls, name, close)

    watch_cleanup(BindingWebService, "stop", "web")
    watch_cleanup(PortalSessionStore, "clear", "portal_sessions", synchronous=True)
    watch_cleanup(SoloRaidDamageEngine, "aclose", "solo_engine")
    watch_cleanup(AssetManager, "close", "assets", synchronous=True)
    watch_cleanup(VoiceApplication, "close", "voice")
    watch_cleanup(DelayedFeedbackManager, "close", "feedback")
    watch_cleanup(CalendarService, "aclose", "calendar")
    watch_cleanup(BlaBlaClient, "aclose", "client")

    evidence = []
    require_assets = os.environ.get("NIKKE_EXPECT_ASSET_FRESHNESS") == "1"
    if require_assets:
        def note(self, rows):
            evidence.append((self, rows))
        monkeypatch.setattr(NikkeDbProvider, "note_official_directory", note)
        monkeypatch.setattr(NikkeDbProvider, "metadata_health", lambda self: "synthetic-assets-health")

    if os.environ.get("NIKKE_EXPECT_AST_HOST_ASSEMBLY") == "1":
        assemble = plugin_entry.build_astrbot_assembly

        def verify_not_started(**kwargs):
            result = assemble(**kwargs)
            coordinator = kwargs["services"].runtime_coordinator
            assert coordinator.state == "NEW" and coordinator.active_task_count == 0
            assert not result.runtime.closing
            assert kwargs["services"].portal.bridge.send_to_qq is None
            return result

        monkeypatch.setattr(plugin_entry, "build_astrbot_assembly", verify_not_started)

    context = SimpleNamespace(send_message=AsyncMock())
    component = NikkePlugin(context, {
        "web_host": "127.0.0.1", "web_port": 6210,
        "public_base_url": "https://test.invalid", "enable_arena": False,
        "enable_daily_actions": False, "enable_cdk_redemption": False,
        "enable_announcement_push": False,
    })
    try:
        await asyncio.wait_for(readiness.wait(), timeout=4)
        shared = component.services
        assert constructed == {NikkeStore: [shared.store], BlaBlaClient: [shared.client],
                               AssetManager: [shared.asset_manager],
                               DailyCommandHandler: [component.handlers.daily]}
        assert shared.web.store is shared.store and shared.web.client is shared.client
        assert shared.portal.workspace.store is shared.store
        assert shared.portal.hall.calendar is shared.calendar_application
        assert shared.portal.hall.toolbox is shared.portal.workspace.toolbox is shared.toolbox
        assert shared.toolbox.calendar is shared.calendar_application
        assert shared.portal.hall.bridge is shared.portal.workspace.bridge is shared.portal.bridge
        assert shared.portal.workspace.sessions is shared.portal.hall.sessions is shared.portal.sessions
        assert callable(shared.portal.bridge.send_to_qq) and callable(shared.portal.bridge.render_t2i)
        assert tuple(shared.portal.workspace._directory_provider()) == tuple(directory)
        assert shared.portal.bridge.build_calendar_payload.__self__ is component.presentation.calendar_payload_builder
        assert component.runtime.start() is component.runtime.start()
        assert events == ["attach", "tower", "listen", "directory", "stats", "scheduler"]

        event = _Event()
        normal = [result async for result in component.nikke(event, "工作台")]
        hashed = [result async for result in component.nikke_hash_prefix(event)]
        assert all(len(seq) == 1 and seq[0][0] == "text" and
                   "https://test.invalid/workspace/open/" in seq[0][1] for seq in (normal, hashed))
        event.is_at_or_wake_command = True
        assert [result async for result in component.nikke_hash_prefix(event)] == []
        context.send_message.assert_not_awaited()
        if require_assets:
            assert evidence == [(shared.asset_manager.nikke_db, directory)]
            assert "synthetic-assets-health" in component.runtime.health_details(1).diagnostics
            source_reads.clear()
            refused = [item async for item in component.nikke(event, "管理", "素材", "c581")]
            assert "管理员" in refused[0][1] and source_reads == []
            event.is_admin = lambda: True
            probe = [item async for item in component.nikke(event, "管理", "素材", "c581")]
            assert len(probe) == 1 and "目录已收录" in probe[0][1] and "诊断不渲染" in probe[0][1]
            assert not any(remote for _, remote in source_reads)
    finally:
        await component.terminate()
        await component.close()

    assert events[-9:] == ["scheduler-stopped", "web", "portal_sessions", "solo_engine",
                           "assets", "voice", "feedback", "calendar", "client"]
    assert shared.runtime_coordinator.closed and not shared.runtime_coordinator.survivors
    assert shared.runtime_coordinator.active_task_count == 0
    assert component.runtime.request_calendar_refresh() is None


def test_published_host_registrations_and_legacy_container_identity_stay_fixed():
    root = Path(plugin_entry.__file__).resolve().parent
    tree = ast.parse((root / "main.py").read_text(encoding="utf-8"))
    star = next(node for node in tree.body if isinstance(node, ast.ClassDef) and node.name == "NikkePlugin")
    handlers = {}
    for node in star.body:
        if not isinstance(node, (ast.AsyncFunctionDef, ast.FunctionDef)):
            continue
        for decorator in node.decorator_list:
            if (isinstance(decorator, ast.Call) and isinstance(decorator.func, ast.Attribute)
                    and isinstance(decorator.func.value, ast.Name) and decorator.func.value.id == "filter"):
                assert node.name not in handlers
                handlers[node.name] = decorator
    assert {name: call.func.attr for name, call in handlers.items()} == {
        "nikke": "command", "nikke_hash_prefix": "regex", "on_nikke_poke": "event_message_type",
    }
    assert ast.literal_eval(handlers["nikke"].args[0]) == "妮姬"
    aliases = next(value.value for value in handlers["nikke"].keywords if value.arg == "alias")
    assert ast.literal_eval(aliases) == {"nikke", "#妮姬", "#nikke"}
    assert ast.unparse(handlers["nikke_hash_prefix"].args[0]) == "HASH_PREFIX_PATTERN"
    assert ast.unparse(handlers["on_nikke_poke"].args[0]) == "filter.EventMessageType.ALL"
    from astrbot_plugin_nikke.core.container import ServiceContainer, create_container
    with catch_warnings():
        simplefilter("ignore", DeprecationWarning)
        from astrbot_plugin_nikke import container as old_container
    assert old_container.ServiceContainer is ServiceContainer
    assert old_container.create_container is create_container
