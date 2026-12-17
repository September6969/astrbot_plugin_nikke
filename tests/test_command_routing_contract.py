# SPDX-License-Identifier: GPL-3.0-or-later
"""统一验证中文、英文、哈希前缀与历史平铺命令的路由合同。"""

from __future__ import annotations

import pytest

from astrbot_plugin_nikke.application.commands.contracts import (
    CommandResult,
    TextReply,
)
from astrbot_plugin_nikke.main import NikkePlugin
from plugin_fixtures import make_plugin_shell


class Event:
    unified_msg_origin = "group:synthetic"

    def get_platform_name(self) -> str:
        return "synthetic-platform"

    def get_sender_id(self) -> str:
        return "synthetic-user"

    def is_admin(self) -> bool:
        return True

    def is_private_chat(self) -> bool:
        return False

    def plain_result(self, text: str):
        return ("plain", text)

    def image_result(self, path: str):
        return ("image", path)


class RecordingHandler:
    def __init__(self, name: str) -> None:
        self.name = name
        self.contexts = []

    async def handle(self, context):
        self.contexts.append(context)
        return CommandResult((TextReply(self.name),))


class VoiceAdapter:
    async def voice_settings(self, event, action: str, value: str):
        yield event.plain_result(f"voice:{action}:{value}")


def _plugin_with_recorders():
    plugin = make_plugin_shell()
    names = (
        "account",
        "announcement",
        "cdk",
        "calendar",
        "campaign",
        "character",
        "daily",
        "guide",
        "profile",
        "raid",
        "tarot",
        "tower",
    )
    recorders = {name: RecordingHandler(name) for name in names}
    for name, handler in recorders.items():
        setattr(plugin.handlers, name, handler)
    plugin.adapters.voice = VoiceAdapter()
    return plugin, recorders


async def _route(plugin: NikkePlugin, command: str, arg1: str = "", arg2: str = ""):
    return [
        result async for result in plugin.nikke(Event(), command, arg1, arg2)
    ]


@pytest.mark.asyncio
async def test_chinese_command_routes_keep_use_case_parameters() -> None:
    cases = (
        ("我的", "", "", "profile", {}),
        ("查询", "练度", "", "character", {"operation": "roster", "name": ""}),
        ("查询", "练度", "拉毗", "character", {"operation": "character", "name": "拉毗"}),
        ("查询", "资料", "爱丽丝", "character", {"operation": "info", "name": "爱丽丝"}),
        ("战役", "", "", "campaign", {"stage": "", "mode": ""}),
        ("战役", "46-40", "困难", "campaign", {"stage": "46-40", "mode": "困难"}),
        ("联盟突袭", "", "", "raid", {"operation": "overview", "page": "1"}),
        ("联盟突袭", "排名", "", "raid", {"operation": "ranking", "page": "1"}),
        ("联盟突袭", "我的", "", "raid", {"operation": "member", "page": "1"}),
        ("突袭", "排名", "2", "raid", {"operation": "ranking", "page": "2"}),
        ("raid", "my", "3", "raid", {"operation": "member", "page": "3"}),
        ("塔层", "无限塔", "50", "tower", {"tower": "无限塔", "floor": "50"}),
        ("攻略", "练度", "2", "guide", {"category": "练度", "page": "2"}),
        ("攻略", "", "", "guide", {"category": "", "page": "1"}),
        ("塔罗", "状态", "", "tarot", {"action": "状态", "value": ""}),
        ("签到", "", "", "daily", {"action": "", "value": "", "scope": "signin"}),
        ("日常", "自动", "开", "daily", {"action": "自动", "value": "开", "scope": "community"}),
        ("兑换", "CODE-1", "", "cdk", {"operation": "single", "code": "CODE-1"}),
        ("日程", "7", "", "calendar", {"horizon": "7", "page": ""}),
        ("日程", "14", "2", "calendar", {"horizon": "14", "page": "2"}),
        ("公告", "", "", "announcement", {"operation": "view"}),
        ("管理", "健康", "", "account", {"operation": "admin", "action": "健康", "value": "", "unified_msg_origin": "group:synthetic"}),
        ("账号", "绑定", "", "account", {"operation": "account", "action": "绑定", "value": "", "unified_msg_origin": "group:synthetic"}),
    )

    for command, arg1, arg2, expected_handler, expected_parameters in cases:
        plugin, recorders = _plugin_with_recorders()
        assert await _route(plugin, command, arg1, arg2) == [
            ("plain", expected_handler)
        ], command
        context = recorders[expected_handler].contexts[-1]
        assert dict(context.parameters) == expected_parameters, command
        assert context.conversation_id == Event.unified_msg_origin


@pytest.mark.asyncio
async def test_english_and_hash_prefix_routes_are_preserved() -> None:
    routes = (
        ("me", "", "", "profile", {}),
        ("raid", "", "", "raid", {"operation": "overview", "page": "1"}),
        ("character", "Rapi", "", "character", {"operation": "character", "name": "Rapi"}),
        ("schedule", "7", "", "calendar", {"horizon": "7", "page": ""}),
        ("#妮姬", "我的", "", "profile", {}),
        ("#nikke", "character", "Rapi", "character", {"operation": "character", "name": "Rapi"}),
        ("#妮姬", "查询", "练度 拉毗", "character", {"operation": "character", "name": "拉毗"}),
    )
    for command, arg1, arg2, expected_handler, expected_parameters in routes:
        plugin, recorders = _plugin_with_recorders()
        assert await _route(plugin, command, arg1, arg2) == [
            ("plain", expected_handler)
        ], (command, arg1, arg2)
        assert dict(recorders[expected_handler].contexts[-1].parameters) == expected_parameters

    plugin, _ = _plugin_with_recorders()
    assert await _route(plugin, "voice", "开", "日语") == [
        ("plain", "voice:开:日语")
    ]


@pytest.mark.asyncio
async def test_all_legacy_flat_aliases_remain_routed() -> None:
    cases = (
        ("bind", "", "", "account", {"operation": "bind"}),
        ("unbind", "", "", "account", {"operation": "unbind"}),
        ("status", "", "", "account", {"operation": "status"}),
        ("roster", "", "", "character", {"operation": "roster", "name": ""}),
        ("character", "Rapi", "", "character", {"operation": "character", "name": "Rapi"}),
        ("info", "Rapi", "", "character", {"operation": "info", "name": "Rapi"}),
        ("campaign", "46-40", "hard", "campaign", {"stage": "46-40", "mode": "hard"}),
        ("raid", "", "", "raid", {"operation": "overview", "page": "1"}),
        ("news", "", "", "announcement", {"operation": "view"}),
        ("guide", "progression", "", "guide", {"category": "progression", "page": "1"}),
        ("push", "on", "", "account", {"operation": "push", "state": "on"}),
        ("group", "set", "", "account", {"operation": "group_set", "action": "set"}),
        ("schedule", "7", "", "calendar", {"horizon": "7", "page": ""}),
        ("summary", "08:30", "", "account", {"operation": "summary", "value": "08:30"}),
        ("run", "", "", "account", {"operation": "run"}),
        ("health", "", "", "account", {"operation": "health"}),
        ("tarot", "status", "", "tarot", {"action": "status", "value": ""}),
    )
    for command, arg1, arg2, expected_handler, expected_parameters in cases:
        plugin, recorders = _plugin_with_recorders()
        assert await _route(plugin, command, arg1, arg2) == [
            ("plain", expected_handler)
        ], command
        context = recorders[expected_handler].contexts[-1]
        parameters = dict(context.parameters)
        for key, value in expected_parameters.items():
            assert parameters[key] == value, (command, key, parameters)


class NonAdminEvent(Event):
    def is_admin(self) -> bool:
        return False


# G8-main-legacy-a/b（PR-6C）：NikkePlugin 的 36 个未注册平铺方法删除后，
# 每个方法曾覆盖的 QQ 命令都必须仍经 3 个宿主注册入口与 NikkeCommandRuntime 可达。
REMOVED_METHOD_ROUTES = (
    ("tarot_command", "塔罗", "单抽", "", "tarot", {"action": "单抽", "value": ""}),
    ("me", "我的", "", "", "profile", {}),
    ("progress", "progress", "", "", "profile", {}),
    ("query", "查询", "资料", "Rapi", "character", {"operation": "info", "name": "Rapi"}),
    ("daily", "daily", "自动", "开", "daily", {"action": "自动", "value": "开", "scope": "community"}),
    ("claim", "claim", "", "", "daily", {"action": "", "value": "", "scope": "community"}),
    ("cdk", "cdk", "CODE-1", "", "cdk", {"operation": "single", "code": "CODE-1"}),
    ("cdk_batch", "兑换", "批量", "CODE-1 CODE-2", "cdk", {"operation": "batch", "codes": "CODE-1 CODE-2"}),
    ("cdk_available", "兑换", "可用", "", "cdk", {"operation": "available"}),
    ("cdk_history", "兑换", "历史", "", "cdk", {"operation": "history"}),
    ("campaign", "战役", "46-40", "困难", "campaign", {"stage": "46-40", "mode": "困难"}),
    ("event_schedule", "日程", "30", "2", "calendar", {"horizon": "30", "page": "2"}),
    ("announcements_view", "公告", "语言", "ja", "announcement", {"operation": "view", "locale": "ja"}),
    ("announcements_view", "公告", "分类", "活动", "announcement", {"operation": "view", "category": "活动"}),
    ("announcements_view", "公告", "搜索", "维护", "announcement", {"operation": "view", "query": "维护"}),
    ("announcement_deep_rescan", "公告", "深度刷新", "ja", "announcement", {"operation": "deep_rescan", "locale": "ja"}),
    ("announcement_subscription", "公告", "订阅", "", "announcement", {"operation": "subscribe", "target": "group:synthetic"}),
    ("announcement_subscription", "公告", "取消订阅", "", "announcement", {"operation": "unsubscribe", "target": "group:synthetic"}),
    ("guide", "攻略", "练度", "", "guide", {"category": "练度", "page": "1"}),
    ("account", "account", "绑定", "", "account", {"operation": "account", "action": "绑定", "value": ""}),
    ("bind", "bind", "", "", "account", {"operation": "bind"}),
    ("unbind", "unbind", "", "", "account", {"operation": "unbind"}),
    ("status", "status", "", "", "account", {"operation": "status"}),
    ("push", "push", "off", "", "account", {"operation": "push", "state": "off"}),
    ("admin", "admin", "健康", "", "account", {"operation": "admin", "action": "健康", "value": ""}),
    ("group_set", "group", "", "", "account", {"operation": "group_set", "action": ""}),
    ("schedule", "schedule", "08:00", "", "account", {"operation": "schedule", "value": "08:00"}),
    ("summary", "summary", "21:30", "", "account", {"operation": "summary", "value": "21:30"}),
    ("run", "run", "", "", "account", {"operation": "run"}),
    ("health", "health", "", "", "account", {"operation": "health"}),
    ("roster", "roster", "", "", "character", {"operation": "roster", "name": ""}),
    ("character", "character", "Rapi", "", "character", {"operation": "character", "name": "Rapi"}),
    ("info", "info", "Rapi", "", "character", {"operation": "info", "name": "Rapi"}),
    ("union_raid", "union_raid", "", "", "raid", {"operation": "overview", "page": "1"}),
    ("union_raid_ranking", "突袭", "排名", "", "raid", {"operation": "ranking", "page": "1"}),
    ("union_raid_my", "突袭", "我的", "", "raid", {"operation": "member", "page": "1"}),
)


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "method,command,arg1,arg2,expected_handler,expected_parameters",
    REMOVED_METHOD_ROUTES,
    ids=[f"{row[0]}:{row[1]}:{row[2]}" for row in REMOVED_METHOD_ROUTES],
)
async def test_removed_plugin_methods_keep_qq_command_routes(
    method, command, arg1, arg2, expected_handler, expected_parameters
) -> None:
    assert not hasattr(NikkePlugin, method)
    plugin, recorders = _plugin_with_recorders()
    assert await _route(plugin, command, arg1, arg2) == [("plain", expected_handler)]
    parameters = dict(recorders[expected_handler].contexts[-1].parameters)
    for key, value in expected_parameters.items():
        assert parameters[key] == value, (command, key, parameters)


@pytest.mark.asyncio
async def test_removed_plugin_help_and_voice_methods_keep_qq_routes() -> None:
    # G8-main-legacy-f（PR-6C）：nikke_help / voice_settings 删除后由运行时帮助与语音分支承接。
    for name in ("nikke_help", "voice_settings", "_help_text"):
        assert not hasattr(NikkePlugin, name)
    plugin, _ = _plugin_with_recorders()
    help_result = await _route(plugin, "帮助", "账号")
    assert "【账号】" in help_result[0][1]
    assert await _route(plugin, "语音", "服装", "默认") == [("plain", "voice:服装:默认")]


@pytest.mark.asyncio
async def test_schedule_clock_reaches_account_only_for_admin() -> None:
    # G8-main-legacy-b 质询补充：管理员 `schedule HH:MM` → 账号任务时间；非管理员落到日程。
    plugin, recorders = _plugin_with_recorders()
    results = [item async for item in plugin.nikke(Event(), "schedule", "08:00")]
    assert results == [("plain", "account")]
    assert dict(recorders["account"].contexts[-1].parameters) == {
        "operation": "schedule",
        "value": "08:00",
        "unified_msg_origin": "group:synthetic",
    }

    plugin, recorders = _plugin_with_recorders()
    results = [item async for item in plugin.nikke(NonAdminEvent(), "schedule", "08:00")]
    assert results == [("plain", "calendar")]
    assert dict(recorders["calendar"].contexts[-1].parameters) == {"horizon": "08:00", "page": ""}
    assert recorders["account"].contexts == []


@pytest.mark.asyncio
async def test_query_help_lists_the_supported_tarot_help_action() -> None:
    plugin, _ = _plugin_with_recorders()

    result = await _route(plugin, "帮助", "查询")

    assert "/妮姬 塔罗 [单抽|三张|今日|状态|帮助]" in result[0][1]


def test_broad_class_level_forwarders_are_absent() -> None:
    from astrbot_plugin_nikke.adapters.astrbot.command_runtime import NikkeCommandRuntime

    assert "__getattr__" not in NikkePlugin.__dict__
    assert "__getattr__" not in NikkeCommandRuntime.__dict__


@pytest.mark.asyncio
async def test_dispatch_preserves_reply_order_and_partial_stream_errors():
    from astrbot_plugin_nikke.application.commands.contracts import ImageReply

    class MultiReply:
        async def handle(self, context):
            return CommandResult((TextReply("先说明"), ImageReply("fixture.png"), TextReply("再补充")))

    class InterruptedVoice:
        async def voice_settings(self, event, action, value):
            yield event.plain_result("已开始")
            raise RuntimeError("合成错误")

    plugin = make_plugin_shell()
    plugin.handlers.campaign = MultiReply()
    assert await _route(plugin, "stage") == [
        ("plain", "先说明"), ("image", "fixture.png"), ("plain", "再补充"),
    ]
    plugin.adapters.voice = InterruptedVoice()
    replies = plugin.nikke(Event(), "语音")
    assert await anext(replies) == ("plain", "已开始")
    with pytest.raises(RuntimeError, match="合成错误"):
        await anext(replies)
