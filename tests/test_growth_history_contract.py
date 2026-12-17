# SPDX-License-Identifier: GPL-3.0-or-later
"""从原导入路径和命令入口钉住 v1 历史兼容性，不读取真实账号。"""

from datetime import datetime, timedelta, timezone
from types import SimpleNamespace

import pytest

from astrbot_plugin_nikke.application.commands.contracts import CommandContext
from astrbot_plugin_nikke.application.commands.growth import GrowthCommandHandler
from astrbot_plugin_nikke.core.storage import NikkeStore
from astrbot_plugin_nikke.features.growth.history import GrowthHistory, RosterGrowthHistory, growth_identity_key


@pytest.mark.asyncio
async def test_binding_switch_clear_rebind_through_growth_command(tmp_path):
    """A/B 切换不串号；清空再绑定同一号不能恢复旧同步；另一用户不受影响。"""
    store = NikkeStore(tmp_path)
    now = datetime(2026, 9, 21, tzinfo=timezone.utc)
    profile = GrowthHistory(store, clock=lambda: now)
    roster = RosterGrowthHistory(store, clock=lambda: now)
    a = {"platform": "jp", "area_id": "82", "game_uid": "100001"}
    b = {"platform": "global", "area_id": "81", "game_uid": "100002"}
    bindings = {"player": a, "neighbor": a}
    handler = GrowthCommandHandler(SimpleNamespace(
        growth=profile,
        roster_growth=roster,
        account_reader=SimpleNamespace(get_account=bindings.get),
    ))

    async def reply(action, actor="player"):
        context = CommandContext(actor_id=actor, parameters={"feature": "growth", "action": action})
        return (await handler.handle(context)).messages[0].text

    for actor, account, level, name in [
        ("player", a, 101, "角色甲"), ("player", b, 202, "角色乙"), ("neighbor", a, 303, "角色丙")
    ]:
        ident = growth_identity_key(account)
        profile.record(actor, {"commander_level": level}, identity=ident)
        roster.record(actor, [{"name_code": "1", "name": name}], identity=ident)
    assert "指挥官等级：101" in await reply("7天")
    bindings["player"] = b
    text = await reply("状态")
    assert "指挥官等级：202" in text and "指挥官等级：101" not in text
    stale = profile.generation("player")
    assert await reply("清空") == "已清空你的账号与角色养成历史快照。"
    assert profile.generation("player") == roster.generation("player") == stale + 2
    for account in (a, b):
        ident = growth_identity_key(account)
        bindings["player"] = account
        assert "还没有成长记录" in await reply("状态")
        assert not profile.record("player", {"credits": 10}, identity=ident, expected_generation=stale).recorded
        assert not roster.record("player", [{"name_code": 1}], identity=ident, expected_generation=stale).recorded
        assert profile.points("player", identity=ident) == ()
        assert roster.latest("player", identity=ident) is None
    assert "指挥官等级：303" in await reply("状态", "neighbor")


def test_v1_settings_can_be_read_and_invalid_rows_stay_unmodified(tmp_path):
    store = NikkeStore(tmp_path)
    key = "growth_history_v1:actor"
    records = [
        False,
        {"day": "missing-time", "fields": {}},
        {"day": "2026-09-20", "captured_at": "2026-09-20T02:00:00+00:00", "fields": {"credits": 0}, "samples": 0},
        {"day": "2026-09-19", "captured_at": "2026-09-19T02:00:00+00:00", "fields": {"legacy": 1}},
    ]
    store.set_setting(key, records)
    points = GrowthHistory(store).points("actor")
    assert [(p.fields, p.samples) for p in points] == [({"legacy": 1}, 1), ({"credits": 0}, 1)]
    assert store.get_setting(key) == records
    roster_key = "growth_roster_v1:actor:id-a"
    store.set_setting(roster_key, {"day": "old", "characters": [None, {}, {"name_code": "1", "level": False, "grade": 0}]})
    snapshot = RosterGrowthHistory(store).latest("actor", identity="id-a")
    assert snapshot.captured_at == "" and snapshot.day == "old" and snapshot.changes == ()
    assert [(p.name_code, p.level, p.grade) for p in snapshot.characters] == [("1", None, 0)]
    store.set_setting(roster_key, {"characters": {}})
    assert RosterGrowthHistory(store).latest("actor", identity="id-a") is None


def test_same_server_day_across_sources_and_exact_utc_boundary(tmp_path):
    store = NikkeStore(tmp_path)
    history = GrowthHistory(store)
    boundary = datetime(2026, 9, 20, 16, tzinfo=timezone.utc)
    before = boundary - timedelta(seconds=1)
    history.record("owner", {"credits": 0, "synchro_level": 10}, now=before, source="profile")
    history.record("owner", {"credits": 10}, now=boundary, source="profile")
    update = history.record("owner", {"credits": 20}, now=boundary + timedelta(seconds=1), source="workspace")
    assert update.duplicate_same_day and update.point.samples == 2
    assert update.previous.day == "2026-09-20"
    assert [(v.field, v.before, v.after) for v in update.changes] == [
        ("synchro_level", 10, None), ("credits", 0, 20)
    ]
    assert store.get_setting("growth_history_v1:owner") == [p.to_dict() for p in history.points("owner")]


def test_roster_caps_input_order_before_sorting_and_caps_cumulative_changes(tmp_path):
    store = NikkeStore(tmp_path)
    roster = RosterGrowthHistory(store)
    first = datetime(2026, 9, 19, tzinfo=timezone.utc)
    rows = [{"name_code": code, "name": str(code), "lv": 1} for code in range(301, 0, -1)]
    rows.insert(1, {"name_code": 301, "lv": 99})
    baseline = roster.record("owner", rows, now=first)
    assert len(baseline.characters) == 300
    assert baseline.characters[0].name_code == "10"
    assert not any(p.name_code == "1" for p in baseline.characters)
    assert next(p for p in baseline.characters if p.name_code == "301").level == 1
    next_day = first + timedelta(days=1)
    changed = roster.record("owner", [{**row, "lv": 2} for row in rows], now=next_day)
    assert [c.name_code for c in changed.changes] == [p.name_code for p in baseline.characters[:50]]
    third = roster.record("owner", [{**row, "lv": 3} for row in rows], now=next_day + timedelta(hours=1))
    assert third.changes == roster.latest("owner").changes
    assert [(c.name_code, c.before, c.after) for c in third.changes] == [
        (c.name_code, 1, 3) for c in changed.changes
    ]
