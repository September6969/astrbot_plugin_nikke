# SPDX-License-Identifier: GPL-3.0-or-later
"""ShiftyPad 只读快照：同步幂等、公开变化、上游失败、隔离与解绑。"""

from __future__ import annotations

import asyncio
from datetime import datetime, timedelta, timezone

import pytest

from astrbot_plugin_nikke.features.shiftypad.models import (
    ShiftypadIdentity,
    ShiftypadPrivateError,
    ShiftypadProfile,
    ShiftypadUpstreamError,
)
from astrbot_plugin_nikke.features.shiftypad.storage import ShiftypadReadOnlyStore

OPENID = "12345-1234567890"


class MemoryStore:
    def __init__(self) -> None:
        self.values: dict[str, object] = {}

    def get_setting(self, key, default=None):
        return self.values.get(key, default)

    def set_setting(self, key, value):
        self.values[key] = value

    def compare_and_set_setting(self, key, expected, value):
        if self.values.get(key) != expected:
            return False
        self.values[key] = value
        return True


def identity() -> ShiftypadIdentity:
    return ShiftypadIdentity(
        openid=OPENID, uid="123456789", server="na", area_id="83",
        source="trusted_mapping", source_url="https://example.invalid/source",
    )


def make_profile(nickname: str = "公开昵称", level: int = 300) -> ShiftypadProfile:
    return ShiftypadProfile(
        identity=identity(),
        nickname=nickname,
        level=level,
        team_combat=123456,
        nikke_count=2,
        synchro_level=200,
        visibility="public",
        characters=(),
        fetched_at="2026-11-23T00:00:00+00:00",
    )


class FakeFetcher:
    def __init__(self, profile_factory) -> None:
        self.profile_factory = profile_factory
        self.calls = 0

    async def fetch(self, _identity):
        self.calls += 1
        value = self.profile_factory(self.calls)
        if isinstance(value, Exception):
            raise value
        return value


def store() -> ShiftypadReadOnlyStore:
    return ShiftypadReadOnlyStore(
        MemoryStore(), clock=lambda: datetime(2026, 11, 23, tzinfo=timezone.utc), game_enabled=True
    )


@pytest.mark.asyncio
async def test_bind_sync_is_idempotent_and_reports_changes() -> None:
    readonly = store()
    readonly.bind("user-a", make_profile())
    same = await readonly.sync("user-a", FakeFetcher(lambda _n: make_profile()))
    assert same.ok and same.changed is False
    assert reading(readonly, "user-a").profile.nickname == "公开昵称"

    changed = await readonly.sync("user-a", FakeFetcher(lambda _n: make_profile("新昵称", 301)))
    assert changed.ok and changed.changed is True
    assert reading(readonly, "user-a").profile.level == 301


def reading(readonly: ShiftypadReadOnlyStore, actor: str):
    value = readonly.get(actor)
    assert value is not None
    return value


@pytest.mark.asyncio
async def test_private_removes_game_data_while_upstream_failure_keeps_stale_snapshot() -> None:
    readonly = store()
    readonly.bind("user-a", make_profile())

    private = await readonly.sync(
        "user-a", FakeFetcher(lambda _n: ShiftypadPrivateError("公开开关已关闭"))
    )
    assert private.ok is False
    assert private.error_code == "PRIVATE"
    assert readonly.status("user-a")["status"] == "stale"
    assert readonly.status("user-a")["can_sync"] is True
    revoked = reading(readonly, "user-a").profile
    assert revoked.nickname == "" and revoked.level is None
    assert revoked.nikke_count is None and revoked.characters == ()
    assert revoked.identity.community_id == OPENID and revoked.identity.game_uid == ""
    assert readonly.fresh_binding("user-a") is None
    assert "characters" not in readonly.status("user-a")["binding"]

    readonly.bind("user-a", make_profile())
    upstream = await readonly.sync(
        "user-a", FakeFetcher(lambda _n: ShiftypadUpstreamError("上游 503"))
    )
    assert upstream.ok is False
    assert upstream.error_code == "UPSTREAM"
    assert readonly.status("user-a")["can_sync"] is True
    assert reading(readonly, "user-a").profile.nickname == "公开昵称"


@pytest.mark.asyncio
async def test_late_sync_cannot_restore_game_data_after_private_response() -> None:
    readonly = store()
    readonly.bind("user-a", make_profile())
    started = asyncio.Event()
    release = asyncio.Event()

    class SlowSuccess:
        async def fetch(self, _identity):
            started.set()
            await release.wait()
            return make_profile("晚到的公开快照")

    earlier = asyncio.create_task(readonly.sync("user-a", SlowSuccess()))
    await started.wait()
    revoked = await readonly.sync("user-a", FakeFetcher(lambda _n: ShiftypadPrivateError("已关闭")))
    assert revoked.error_code == "PRIVATE"

    release.set()
    assert (await earlier).error_code == "SUPERSEDED"
    assert readonly.fresh_binding("user-a") is None
    assert "level" not in readonly.status("user-a")["binding"]


@pytest.mark.asyncio
async def test_bindings_are_isolated_and_unbind_does_not_touch_other_users() -> None:
    readonly = store()
    readonly.bind("user-a", make_profile("A"))
    readonly.bind("user-b", make_profile("B"))
    assert readonly.get("user-a").profile.nickname == "A"
    assert readonly.get("user-b").profile.nickname == "B"

    readonly.unbind("user-a")
    assert readonly.get("user-a") is None
    assert readonly.get("user-b").profile.nickname == "B"
    assert readonly.status("user-a")["status"] == "unbound"


@pytest.mark.asyncio
async def test_sync_without_binding_and_roster_snapshot() -> None:
    readonly = store()
    outcome = await readonly.sync("user-a", FakeFetcher(lambda _n: make_profile()))
    assert outcome.ok is False and outcome.status == "unbound"

    readonly.bind("user-a", make_profile())
    assert readonly.roster_snapshot("user-a") == ()
    assert readonly.status("user-a")["status"] == "fresh"
    assert readonly.status("user-a")["can_sync"] is True


def test_rebind_different_openid_resets_bound_at_and_sync_count() -> None:
    ticks = iter([
        datetime(2026, 11, 23, 0, 0, tzinfo=timezone.utc),
        datetime(2026, 11, 24, 0, 0, tzinfo=timezone.utc),
        datetime(2026, 11, 25, 0, 0, tzinfo=timezone.utc),
    ])
    readonly = ShiftypadReadOnlyStore(MemoryStore(), clock=lambda: next(ticks), game_enabled=True)
    first = readonly.bind("user-a", make_profile("A1"))
    same = readonly.bind("user-a", make_profile("A2"))
    assert same.bound_at == first.bound_at
    assert same.sync_count == 2

    other_identity = ShiftypadIdentity(
        openid="99999-9999999999", uid="999999999", server="jp", area_id="82",
        source="public_reference", source_url="https://example.invalid/other",
    )
    other = ShiftypadProfile(
        identity=other_identity, nickname="B", level=100, team_combat=1000,
        nikke_count=1, synchro_level=100, visibility="public", characters=(),
        fetched_at="2026-11-25T00:00:00+00:00",
    )
    rebound = readonly.bind("user-a", other)
    assert rebound.bound_at != first.bound_at
    assert rebound.sync_count == 1


def test_expired_or_disabled_game_snapshot_is_unavailable_to_state_and_roster():
    now = [datetime(2026, 11, 23, tzinfo=timezone.utc)]
    records = MemoryStore()
    readonly = ShiftypadReadOnlyStore(records, clock=lambda: now[0], game_enabled=True)
    readonly.bind("actor", make_profile())
    assert readonly.status("actor")["status"] == "fresh"
    assert readonly.fresh_binding("actor")
    now[0] += timedelta(days=1, seconds=1)
    state = readonly.status("actor")
    assert state["status"] == "expired"
    assert "level" not in state["binding"]
    assert readonly.fresh_binding("actor") is None

    disabled = ShiftypadReadOnlyStore(records, clock=lambda: now[0], game_enabled=False)
    assert disabled.status("actor") == {"status": "disabled", "can_sync": False}
    assert disabled.fresh_binding("actor") is None
    assert disabled.roster_snapshot("actor") == ()
    with pytest.raises(ValueError, match="游戏资料功能尚未启用"):
        disabled.bind("actor", make_profile())
