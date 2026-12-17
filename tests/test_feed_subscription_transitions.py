# SPDX-License-Identifier: GPL-3.0-or-later
"""以正式指令和临时数据库验证订阅迁移不漏发、不补发。"""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
from types import SimpleNamespace

import pytest

from astrbot_plugin_nikke.application.commands.contracts import CommandContext
from astrbot_plugin_nikke.application.commands.info_feeds import InfoFeedsCommandHandler
from astrbot_plugin_nikke.core.storage import NikkeStore
from astrbot_plugin_nikke.features.announcement.feeds import (
    KIND_STATE_INITIALIZED,
    KIND_STATE_UNINITIALIZED,
    KIND_STATE_UNAVAILABLE,
    AnnouncementCatalog,
    FeedCatalog,
    FeedItem,
    FeedSubscriptions,
    FeedUnavailable,
)
from astrbot_plugin_nikke.features.announcement.models import AnnouncementRecord
from astrbot_plugin_nikke.features.announcement.service import AnnouncementService


class ToggleNews(AnnouncementCatalog):
    offline = False

    def items(self, *, now):
        if self.offline:
            raise FeedUnavailable("模拟官方接口超时")
        return super().items(now=now)


class StaticFeed:
    def __init__(self, *rows: FeedItem) -> None:
        self.rows = rows

    def items(self, *, now):
        return self.rows


class Scenario:
    origin = datetime(2026, 9, 21, 10, tzinfo=timezone.utc)
    group = "synthetic-group"
    owner = "synthetic-owner"

    def __init__(self, tmp_path) -> None:
        self.now = self.origin
        self.news = AnnouncementService(tmp_path / "records", clock=lambda: self.now)
        self.source = ToggleNews(self.news)
        self.store = NikkeStore(tmp_path / "settings")
        old_time = (self.origin - timedelta(hours=1)).isoformat()
        self.catalog = FeedCatalog({
            "news": self.source,
            "video": StaticFeed(FeedItem("video", "old-video", 1, "已有视频", "", old_time)),
            "schedule": StaticFeed(),
        })
        self.service = FeedSubscriptions(self.store, self.catalog, clock=lambda: self.now)
        self.handler = InfoFeedsCommandHandler(SimpleNamespace(feeds=self.service))
        self.calls: list[tuple[str, str, bool, str]] = []
        self.accept = True

    async def command(self, action, value="", *, actor=owner):
        result = await self.handler.handle(CommandContext(
            actor_id=actor, conversation_id=self.group,
            parameters={"feature": "news", "action": action, "value": value},
        ))
        return result.messages[0].text

    def record(self, record_id, title, *, published):
        self.news.add_or_update(AnnouncementRecord(
            record_id, title, "用于回归的本地合成公告。", published.isoformat(),
            source_url=f"https://example.invalid/announcement/{record_id}",
        ))

    def preference(self, *, actor=owner):
        key = FeedSubscriptions.target_key(self.group, actor, False)
        return self.store.get_setting(FeedSubscriptions.SETTING)["targets"][key]

    async def dispatch(self):
        async def sender(conversation, actor, private, text):
            self.calls.append((conversation, actor, private, text))
            return self.accept

        return await self.service.dispatch_due(sender, now=self.now)


@pytest.mark.asyncio
@pytest.mark.parametrize("selection", ["视频", "新闻", "全部"])
@pytest.mark.parametrize("through_outage", [False, True])
async def test_existing_pending_news_survives_subscribe_command(tmp_path, selection, through_outage):
    scenario = Scenario(tmp_path)
    original_time = scenario.now - timedelta(hours=1)
    scenario.record("revised", "旧公告第一版", published=original_time)
    await scenario.command("订阅", "新闻")
    if through_outage:
        scenario.source.offline = True
        assert (await scenario.dispatch())["succeeded"] == 0
        assert scenario.preference()["kind_states"]["news"] == KIND_STATE_UNAVAILABLE
        scenario.source.offline = False
    scenario.now += timedelta(minutes=5)
    scenario.record("revised", "旧公告的新版本", published=original_time)
    scenario.record("new", "刚发布的新公告", published=scenario.now)
    scenario.now += timedelta(minutes=1)

    await scenario.command("订阅", selection)
    await scenario.command("订阅", "新闻,视频", actor="synthetic-new-subscriber")

    result = await scenario.dispatch()
    assert result["succeeded"] == 2
    assert [(group, actor, private) for group, actor, private, _ in scenario.calls] == [
        (scenario.group, scenario.owner, False), (scenario.group, scenario.owner, False)
    ]
    assert {text.splitlines()[0] for *_, text in scenario.calls} == {
        "【新闻】旧公告的新版本", "【新闻】刚发布的新公告",
    }
    assert scenario.preference()["baseline"]["news:revised"] == 1
    assert (await scenario.dispatch())["succeeded"] == 0


@pytest.mark.asyncio
async def test_resubscribing_while_offline_uses_first_recovered_snapshot_as_baseline(tmp_path):
    scenario = Scenario(tmp_path)
    original_time = scenario.now - timedelta(hours=1)
    scenario.record("revised", "旧公告第一版", published=original_time)
    await scenario.command("订阅", "新闻")
    await scenario.command("取消订阅", "新闻")

    scenario.now += timedelta(minutes=1)
    scenario.source.offline = True
    await scenario.command("订阅", "新闻")
    pending_state = scenario.preference()["kind_states"]["news"]

    scenario.source.offline = False
    scenario.record("revised", "未订阅期间的修订", published=original_time)
    scenario.record("while-offline", "首次恢复时已有", published=scenario.now)
    scenario.now += timedelta(minutes=1)

    assert (await scenario.dispatch())["succeeded"] == 0
    assert pending_state == KIND_STATE_UNINITIALIZED
    ready = scenario.preference()
    assert ready["kind_states"]["news"] == KIND_STATE_INITIALIZED
    assert ready["baseline"] == {"news:revised": 2, "news:while-offline": 1}
    scenario.record("revised", "恢复后新增修订", published=original_time)
    assert (await scenario.dispatch())["succeeded"] == 1
    assert "恢复后新增修订" in scenario.calls[0][3]


@pytest.mark.asyncio
async def test_confirmed_retry_survives_additional_subscription(tmp_path):
    scenario = Scenario(tmp_path)
    await scenario.command("订阅", "新闻")
    scenario.now += timedelta(minutes=1)
    scenario.record("retry", "等待重试的公告", published=scenario.now)

    scenario.accept = False
    assert (await scenario.dispatch())["failed"] == 1
    await scenario.command("订阅", "视频")

    scenario.now += timedelta(minutes=6)
    scenario.accept = True
    assert (await scenario.dispatch())["succeeded"] == 1
    assert [text.splitlines()[0] for *_, text in scenario.calls] == ["【新闻】等待重试的公告"] * 2
    assert (await scenario.dispatch())["succeeded"] == 0


def retention_scenario(tmp_path, kind):
    """固定同一实体持续留在来源，主动推进版本和时间。"""
    scenario = Scenario(tmp_path)
    published = (scenario.origin - timedelta(hours=1)).isoformat()
    source = StaticFeed()
    scenario.service.catalog = FeedCatalog({kind: source})

    def revision(version):
        source.rows = (
            FeedItem(kind, "fixed", version, f"公告版本 {version}", "", published),
        )

    return scenario, revision


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("kind", "label"), [("news", "新闻"), ("video", "视频"), ("schedule", "日程")],
)
async def test_pruning_confirmed_delivery_keeps_its_version_for_each_kind(tmp_path, kind, label):
    scenario, revision = retention_scenario(tmp_path, kind)
    revision(1)
    await scenario.command("订阅", label)
    revision(2)
    assert (await scenario.dispatch())["succeeded"] == 1
    await scenario.command("订阅", label)

    scenario.now += timedelta(days=91)
    assert (await scenario.dispatch())["succeeded"] == 0
    assert scenario.preference()["baseline"] == {f"{kind}:fixed": 2}
    state = scenario.store.get_setting(FeedSubscriptions.SETTING)
    assert not state["delivered"], "保留版本水位，而不是无限期保留整条旧回执"

    revision(3)
    assert (await scenario.dispatch())["succeeded"] == 1
    assert (await scenario.dispatch())["succeeded"] == 0
    assert [text.splitlines()[0] for *_, text in scenario.calls] == [
        f"【{label}】公告版本 2", f"【{label}】公告版本 3",
    ]


@pytest.mark.asyncio
@pytest.mark.parametrize("uncertain", [False, True])
async def test_pruning_does_not_change_newer_failure_or_unknown_outcome(tmp_path, uncertain):
    scenario, revision = retention_scenario(tmp_path, "news")
    revision(1)
    await scenario.command("订阅", "新闻")
    revision(2)
    assert (await scenario.dispatch())["succeeded"] == 1

    scenario.now += timedelta(days=90)
    revision(3)
    scenario.accept = None if uncertain else False
    outcome = await scenario.dispatch()
    assert outcome["unknown" if uncertain else "failed"] == 1

    scenario.now += timedelta(minutes=1)
    scenario.accept = True
    scenario.calls.clear()
    assert (await scenario.dispatch())["succeeded"] == 0
    assert scenario.preference()["baseline"] == {"news:fixed": 2}
    assert not scenario.calls, "未决回执禁止重放；明确失败不得早于重试时刻调用发送器"

    scenario.now += timedelta(minutes=5)
    assert (await scenario.dispatch())["succeeded"] == (0 if uncertain else 1)
    assert len(scenario.calls) == (0 if uncertain else 1)
    assert len(scenario.store.get_setting(FeedSubscriptions.SETTING)["dispatch_intents"]) == int(uncertain)


@pytest.mark.asyncio
async def test_pruning_older_receipt_never_lowers_resubscribed_baseline(tmp_path):
    scenario, revision = retention_scenario(tmp_path, "news")
    revision(1)
    await scenario.command("订阅", "新闻")
    revision(2)
    assert (await scenario.dispatch())["succeeded"] == 1
    await scenario.command("取消订阅", "新闻")
    revision(3)
    await scenario.command("订阅", "新闻")

    scenario.now += timedelta(days=91)
    assert (await scenario.dispatch())["succeeded"] == 0
    assert scenario.preference()["baseline"] == {"news:fixed": 3}
    assert not scenario.store.get_setting(FeedSubscriptions.SETTING)["delivered"]
