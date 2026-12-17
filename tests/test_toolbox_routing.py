# SPDX-License-Identifier: GPL-3.0-or-later
"""路由别名与新增日程类型的适配器派发验收。"""

from __future__ import annotations

import pytest

from astrbot_plugin_nikke.application.commands.contracts import CommandResult, TextReply
from plugin_fixtures import make_plugin_shell
from test_command_routing_contract import Event


class RecordingHandler:
    def __init__(self, name: str) -> None:
        self.name = name
        self.contexts = []

    async def handle(self, context):
        self.contexts.append(context)
        return CommandResult((TextReply(self.name),))


def plugin_with_recorders():
    plugin = make_plugin_shell()
    toolbox = RecordingHandler("toolbox")
    raid = RecordingHandler("raid")
    plugin.handlers.toolbox = toolbox
    plugin.handlers.raid = raid
    return plugin, toolbox, raid


async def route(plugin, command, arg1="", arg2=""):
    return [item async for item in plugin.nikke(Event(), command, arg1, arg2)]


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "command,arg1,arg2,expected_feature",
    (
        ("卡池", "", "", "gacha"),
        ("gacha", "皮肤", "", "gacha"),
        ("新闻", "订阅", "新闻", "news"),
        ("咨询", "拉毗", "作战", "counsel"),
        ("同步器", "计算", "200 210 0 0 0 1 1 1", "sync"),
        ("愿望单", "均衡", "", "wishlist"),
        ("洗词条", "攻击力增加", "头部,1,攻击力增加,15", "overload"),
        ("洗词条模拟", "攻击力增加", "头部,1,防御力增加,4", "overload_sim"),
        ("单人突袭", "赛季", "", "soloraid"),
        ("solo_raid", "我的", "", "soloraid"),
        ("uid", "123456789", "", "uid"),
        ("我的妮姬", "资料", "", "uid"),
        ("养成历史", "", "", "growth"),
        ("九宫格", "测试1号,测试2号,测试3号,测试4号,测试5号,测试6号,测试7号,测试8号,测试9号", "", "grid"),
        ("本命榜", "", "", "grid_rank"),
    ),
)
async def test_tool_aliases_dispatch_to_toolbox(
    command, arg1, arg2, expected_feature
) -> None:
    plugin, toolbox, raid = plugin_with_recorders()
    assert await route(plugin, command, arg1, arg2) == [("plain", "toolbox")]
    parameters = dict(toolbox.contexts[-1].parameters)
    assert parameters["feature"] == expected_feature
    assert parameters["action"] == arg1
    assert parameters["value"] == arg2
    assert raid.contexts == []


@pytest.mark.asyncio
async def test_schedule_command_is_extended_with_board_groups() -> None:
    plugin, toolbox, _ = plugin_with_recorders()
    assert await route(plugin, "日程", "卡池") == [("plain", "toolbox")]
    assert dict(toolbox.contexts[-1].parameters) == {
        "feature": "gacha",
        "action": "卡池",
        "value": "",
    }

    # 非类型参数仍走原日程命令，保持既有行为。
    plugin.handlers.calendar = RecordingHandler("calendar")
    assert await route(plugin, "日程", "14", "2") == [("plain", "calendar")]
    assert dict(plugin.handlers.calendar.contexts[-1].parameters) == {
        "horizon": "14",
        "page": "2",
    }


@pytest.mark.asyncio
async def test_union_raid_entry_stays_separate_from_solo_raid() -> None:
    plugin, toolbox, raid = plugin_with_recorders()
    assert await route(plugin, "突袭") == [("plain", "raid")]
    assert toolbox.contexts == []
    assert await route(plugin, "单人突袭") == [("plain", "toolbox")]
    assert dict(toolbox.contexts[-1].parameters)["feature"] == "soloraid"


# 用户输入的固定契约，不从生产路由表生成，以免两个入口同时分错还判绿。
_TOOL_ROUTES = (
    ("gacha", "info_feeds", "卡池 gacha"),
    ("news", "info_feeds", "新闻 feeds newsroom"),
    ("counsel", "calc_tools", "咨询 counsel"),
    ("sync", "calc_tools", "同步器 sync synclevel"),
    ("wishlist", "calc_tools", "愿望单 wishlist"),
    ("overload", "calc_tools", "洗词条 overload"),
    ("overload_sim", "calc_tools", "洗词条模拟 overloadsim"),
    ("soloraid", "solo_raid", "单人突袭 soloraid solo_raid"),
    ("uid", "shiftypad", "uid 我的妮姬 mynikke"),
    ("growth", "growth", "养成历史 growth"),
    ("grid", "favorite_grid", "九宫格 grid favorite"),
    ("grid_rank", "favorite_grid", "本命榜 favorite_rank"),
)


@pytest.mark.asyncio
@pytest.mark.parametrize("legacy", [False, True], ids=["领域处理器", "兼容门面"])
@pytest.mark.parametrize("feature,domain,aliases", _TOOL_ROUTES)
async def test_tool_aliases_reach_the_same_domain_from_hash_entry(
    monkeypatch, feature, domain, aliases, legacy
):
    from astrbot_plugin_nikke.application.commands.toolbox import (
        ToolboxCommandHandler, build_toolbox_handlers,
    )

    plugin = make_plugin_shell()
    if legacy:
        plugin.handlers.toolbox = ToolboxCommandHandler(object())
        delegate = plugin.handlers.toolbox._domain_handlers[domain]
    else:
        handlers = build_toolbox_handlers(object())
        for name, handler in handlers.items():
            setattr(plugin.handlers, name, handler)
        delegate = handlers[domain]
        plugin.handlers.toolbox = RecordingHandler("不该回退")

    async def echo(context, action, value):
        assert dict(context.parameters) == {
            "feature": feature, "action": "动作", "value": "多词 尾参\n下一行",
        }
        return f"{domain}/{feature}"

    # 只替换领域逻辑；解析、分派、门面和最终 AstrBot 回复仍走正式代码。
    monkeypatch.setattr(delegate, f"_{feature}", echo)
    for alias in aliases.split():
        event = Event()
        event.message_str = f"#NIKKE {alias.upper()} 动作 多词 尾参\n下一行"
        assert [reply async for reply in plugin.nikke_hash_prefix(event)] == [
            ("plain", f"{domain}/{feature}"),
        ], alias


@pytest.mark.asyncio
async def test_missing_tool_handler_and_unknown_command_stay_distinct():
    plugin = make_plugin_shell()
    assert await route(plugin, "newsroom") == [("plain", "本地工具功能尚未就绪。")]
    assert await route(plugin, "grid_rank") == [
        ("plain", "未知指令。发送 /妮姬 帮助 查看可用功能。"),
    ]


@pytest.mark.asyncio
async def test_legacy_toolbox_maps_do_not_share_mutations(monkeypatch):
    from astrbot_plugin_nikke.adapters.astrbot import toolbox_routes
    from astrbot_plugin_nikke.application.commands import toolbox
    from astrbot_plugin_nikke.application.commands.contracts import CommandContext

    plugin, _, _ = plugin_with_recorders()
    plugin.handlers.growth = RecordingHandler("平台专用领域")
    facade = toolbox.ToolboxCommandHandler(None)
    facade._domain_handlers.update(
        info_feeds=RecordingHandler("默认领域"),
        calc_tools=RecordingHandler("门面专用领域"),
    )
    context = CommandContext(parameters={"feature": "gacha"})

    monkeypatch.setitem(toolbox_routes.DOMAIN_HANDLER_ATTRS, "gacha", "growth")
    assert await route(plugin, "卡池") == [("plain", "平台专用领域")]
    assert (await facade.handle(context)).messages == (TextReply("默认领域"),)

    monkeypatch.setitem(toolbox.FEATURE_TO_DOMAIN_ATTR, "gacha", "calc_tools")
    assert (await facade.handle(context)).messages == (TextReply("门面专用领域"),)
    assert await route(plugin, "卡池") == [("plain", "平台专用领域")]


def test_toolbox_empty_factory_ignores_legacy_map_mutations(monkeypatch):
    from astrbot_plugin_nikke.adapters.astrbot import toolbox_routes
    from astrbot_plugin_nikke.application.commands import toolbox

    baseline = dict.fromkeys((
        "info_feeds", "calc_tools", "solo_raid", "shiftypad", "growth", "favorite_grid",
    ))
    monkeypatch.setitem(toolbox_routes.DOMAIN_HANDLER_ATTRS, "external_a", "test_field_a")
    monkeypatch.setitem(toolbox.FEATURE_TO_DOMAIN_ATTR, "external_b", "test_field_b")
    assert toolbox.build_toolbox_handlers(None) == baseline
