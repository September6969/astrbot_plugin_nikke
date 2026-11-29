# SPDX-License-Identifier: GPL-3.0-or-later
"""ShiftyPad 只读快照接入既有愿望单/单人突袭：fresh、隔离与 stale 边界。"""

from __future__ import annotations

from dataclasses import replace

import pytest

from astrbot_plugin_nikke.application.commands.toolbox import ToolboxCommandHandler
from astrbot_plugin_nikke.features.shiftypad.models import (
    ShiftypadCharacter,
    ShiftypadIdentity,
    ShiftypadPrivateError,
    ShiftypadProfile,
)
from astrbot_plugin_nikke.features.shiftypad.storage import ShiftypadReadOnlyStore
from astrbot_plugin_nikke.main import NikkePlugin
from plugin_fixtures import make_plugin_shell
from test_command_routing_contract import Event
from test_shiftypad_readonly_store import MemoryStore
from test_toolbox_commands import toolbox_services

OPENID = "12345-1234567890"


def directory_rows() -> tuple[dict, ...]:
    rows: list[dict] = []
    for index in range(1, 6):
        rows.append({
            "name_code": 9000 + index, "resource_id": 700 + index,
            "name_zh_cn": f"一号{index}", "name_zh_tw": f"一號{index}",
            "rare": "SSR", "corporation": "ELYSION", "pool_status": "ordinary_recruit",
            "burst": "Step1", "element": "Fire",
        })
        rows.append({
            "name_code": 9100 + index, "resource_id": 800 + index,
            "name_zh_cn": f"二号{index}", "name_zh_tw": f"二號{index}",
            "rare": "SSR", "corporation": "MISSILIS", "pool_status": "ordinary_recruit",
            "burst": "Step2", "element": "Wind",
        })
    for index in range(1, 16):
        rows.append({
            "name_code": 9200 + index, "resource_id": 900 + index,
            "name_zh_cn": f"三号{index}", "name_zh_tw": f"三號{index}",
            "rare": "SSR", "corporation": "TETRA", "pool_status": "ordinary_recruit",
            "burst": "Step3", "element": "Iron",
        })
    return tuple(rows)


def profile(actor_openid: str = OPENID, *, empty_characters: bool = False) -> ShiftypadProfile:
    rows = directory_rows()
    return ShiftypadProfile(
        identity=ShiftypadIdentity(
            openid=actor_openid, uid="123456789", server="na", area_id="83",
            source="trusted_mapping", source_url="https://example.invalid/map.json",
        ),
        nickname="只读指挥官",
        level=300,
        team_combat=123456,
        nikke_count=len(rows),
        synchro_level=200,
        visibility="public",
        characters=() if empty_characters else tuple(
            ShiftypadCharacter(
                name_code=str(row["name_code"]), level=200, grade=2, combat=100000
            )
            for row in rows
        ),
        fetched_at="2026-11-23T00:00:00+00:00",
    )


class PrivateFetcher:
    async def fetch(self, _identity):
        raise ShiftypadPrivateError("公开开关已关闭")


def plugin_with_readonly(actor: str, *, empty_characters: bool = False):
    store = MemoryStore()
    services = toolbox_services(store)
    services.account_reader = None
    rows = directory_rows()
    services.grid_rows = rows
    services.wishlist_rows = rows
    readonly = ShiftypadReadOnlyStore(store, game_enabled=True)
    readonly.bind(actor, profile(empty_characters=empty_characters))
    services.shiftypad_readonly = readonly
    plugin = make_plugin_shell()
    plugin.config = {}
    plugin.handlers.toolbox = ToolboxCommandHandler(services)
    return plugin, services, readonly


async def route(plugin: NikkePlugin, command: str, arg1: str = "", arg2: str = "") -> str:
    results = [item async for item in plugin.nikke(Event(), command, arg1, arg2)]
    assert results
    return results[0][1]


@pytest.mark.asyncio
async def test_fresh_readonly_snapshot_feeds_wishlist_and_solo_raid() -> None:
    plugin, _, _ = plugin_with_readonly("synthetic-user")
    wishlist = await route(plugin, "愿望单", "均衡")
    assert "按近期同步的角色档案生成，共 25 名" in wishlist
    assert "已有 2 星" in wishlist
    assert "测试" not in wishlist
    assert "一号1" in wishlist or "三号1" in wishlist

    solo = await route(plugin, "单人突袭", "编组")
    assert "按你近期同步的角色档案编组，共 25 名" in solo
    assert "第 1 队" in solo
    assert "暂未启用伤害估算" in solo
    # 核对用目录补齐爆裂定位后才能得出的编组结果。
    assert "爆裂链检查：全部完整" in solo


@pytest.mark.asyncio
async def test_stale_or_other_users_snapshot_does_not_recommend() -> None:
    plugin, _, readonly = plugin_with_readonly("synthetic-user")
    outcome = await readonly.sync("synthetic-user", PrivateFetcher())
    assert outcome.error_code == "PRIVATE"
    assert readonly.fresh_binding("synthetic-user") is None
    assert readonly.roster_snapshot("synthetic-user") == ()

    other_plugin, _, other_store = plugin_with_readonly("other-user")
    assert other_store.roster_snapshot("other-user")
    assert other_store.roster_snapshot("synthetic-user") == ()

    for blocked_plugin in (plugin, other_plugin):
        wishlist = await route(blocked_plugin, "愿望单", "均衡")
        assert "暂时读不到你的已有角色" in wishlist
        assert "普通招募愿望单" not in wishlist
        assert "一号1" not in wishlist and "只读指挥官" not in wishlist
        solo = await route(blocked_plugin, "单人突袭", "编组")
        assert "暂无法自动配队" in solo
        assert "第 1 队" not in solo and "一号1" not in solo


@pytest.mark.asyncio
async def test_manual_pool_still_takes_precedence_over_readonly() -> None:
    plugin, _, _ = plugin_with_readonly("synthetic-user")
    manual = await route(plugin, "愿望单", "均衡", "一号1:3")
    assert "按你输入的已有角色生成" in manual
    assert "1/5 名 3 星 SSR" in manual
    assert "按近期同步的角色档案生成" not in manual


@pytest.mark.asyncio
async def test_readonly_wishlist_distinguishes_zero_breakthrough_from_missing() -> None:
    plugin, _, readonly = plugin_with_readonly("synthetic-user")
    original = profile()
    first, *rest = original.characters
    readonly.bind("synthetic-user", replace(original, characters=(replace(first, grade=0), *rest)))
    zero = await route(plugin, "愿望单", "均衡")
    assert "按近期同步的角色档案生成，共 25 名" in zero

    readonly.bind("synthetic-user", replace(original, characters=(replace(first, grade=None), *rest)))
    missing = await route(plugin, "愿望单", "均衡")
    assert "缺少有效的突破星级" in missing
    assert "普通招募愿望单" not in missing


@pytest.mark.asyncio
async def test_empty_readonly_characters_is_an_explicit_gap_not_fake_roster() -> None:
    plugin, _, _ = plugin_with_readonly("synthetic-user", empty_characters=True)
    wishlist = await route(plugin, "愿望单", "均衡")
    assert "暂时没有具体角色列表" in wishlist
    assert "普通招募愿望单" not in wishlist
    solo = await route(plugin, "单人突袭", "编组")
    assert "暂时没有具体角色名单" in solo
    assert "第 1 队" not in solo
