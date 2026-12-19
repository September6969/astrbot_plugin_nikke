# SPDX-License-Identifier: GPL-3.0-or-later
"""目录溢出、断点续查及限流组合；固定时钟、真实适配器、本地 HTTP transport。"""

from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone
from email.utils import formatdate
from threading import Event
from types import SimpleNamespace

import pytest

from astrbot_plugin_nikke.core.lifecycle.coordinator import RuntimeCoordinator
from astrbot_plugin_nikke.core.lifecycle.scheduler import RuntimeScheduler
from astrbot_plugin_nikke.integrations.nikke_db.directory_queue import DirectoryRefreshQueue
from astrbot_plugin_nikke.tests.test_metadata_identity_flow import done, files, fixture  # noqa: F401


def directory(count):
    return [{"resource_id": 10}, *({"resource_id": key} for key in range(100, 100 + count))]


def published(count):
    return files(("c010", "1"), *((f"c{n}", "2") for n in range(100, 100 + count)))


def scheduler(p):
    async def unrelated(*args, **kwargs):
        pytest.fail("本例不应启动其他周期任务")

    co = RuntimeCoordinator()
    return co, RuntimeScheduler(
        coordinator=co, store=SimpleNamespace(get_setting=lambda _, d=None: d),
        config=dict(daily_hour=23, daily_minute=0, summary_hour=23, summary_minute=0),
        run_daily=unrelated, send_summary=unrelated, sync_announcements=unrelated,
        sync_calendar=unrelated, dispatch_announcements=unrelated,
        retry_pending_metadata=p.retry_pending_metadata,
        clock=lambda: datetime(2026, 12, 19, 4, tzinfo=timezone.utc), unix_time=lambda: 0,
    )


@pytest.mark.asyncio
@pytest.mark.parametrize("count", [33, 65])
async def test_tail_reaches_scheduler_on_unchanged_directory_and_index_after_restart(fixture, count):
    r, p = fixture, fixture.p
    p.note_official_directory(directory(0))
    r.o.tree = published(count - 1)
    p.note_official_directory(directory(count)).result(timeout=3)
    # 不手动查询末项。即使前 32/64 个已补齐，也须保留文件尚未发布的最后一个身份。
    assert p.metadata_status()["pending"] == 1
    assert r.o.requests == ["index", "commit", "tree"]
    p.close()
    new = r.new()
    journal = r.d / "directory-refresh.json"
    before = journal.stat().st_mtime_ns
    assert new.note_official_directory(directory(count)) is None
    assert journal.stat().st_mtime_ns == before
    r.o.tree = published(count)
    co, timer = scheduler(new)
    try:
        r.advance(119)
        await timer.tick()
        assert len(r.o.requests) == 3
        r.advance(1)
        await timer.tick()
        done(new)
    finally:
        await co.close()
    assert new.metadata_status()["pending"] == 0
    key = f"c{99 + count}"
    assert new.resolve_spine_bundle_source(key, allow_remote=False).asset_id == key
    assert key not in new.get_l2d_index(allow_remote=False)
    assert r.o.requests == ["index", "commit", "tree"] * 2


@pytest.mark.parametrize(("wait", "date"), [(300, False), (900, False), (900, True)])
def test_full_hot_queue_33_official_ids_and_persisted_retry_after_share_budget(fixture, wait, date):
    r, p = fixture, fixture.p
    r.o.failure["tree"] = formatdate(r.clock.time() + wait, usegmt=True) if date else str(wait)
    p.note_official_directory(directory(0))
    entered, release = r.o.hold = (Event(), Event())
    try:
        first = p.request_metadata_refresh("c800")
        assert entered.wait(2)
        with ThreadPoolExecutor(20) as pool:
            futures = list(pool.map(p.request_metadata_refresh, (f"c{n}" for n in range(801, 832))))
        assert all(job is first for job in futures)
        assert p.note_official_directory(directory(33)) is first
        status = p.metadata_status()
        assert (status["pending"], status["backlog"]) == (32, 33)
    finally:
        release.set()
    first.result(timeout=3)
    p.close()
    new = r.new()
    assert new.note_official_directory(directory(33)) is None
    r.o.hold = None
    r.o.failure.clear()
    r.o.tree = published(33)
    r.advance(wait - 1)
    assert new.retry_pending_metadata() is None
    assert r.o.requests == ["index", "commit", "tree"]
    r.advance(1)
    new.retry_pending_metadata().result(timeout=3)
    assert new.metadata_status()["pending"] == new.metadata_status()["backlog"] == 0
    assert new.resolve_spine_bundle_source("c132", allow_remote=False).source_version == "2" * 40
    assert r.o.requests == ["index", "commit", "tree"] * 2


def test_cutoff_between_local_batches_resumes_without_http_or_resetting_rounds(fixture, monkeypatch):
    r, p = fixture, fixture.p
    r.o.tree = published(65)
    p.note_official_directory(directory(0))
    real = p._bundle_in_snapshot
    visited = []

    def budget(*args):
        if len(visited) == 32:
            raise TimeoutError("模拟局部读取用完本轮时间")
        visited.append(args[0])
        return real(*args)

    monkeypatch.setattr(p, "_bundle_in_snapshot", budget)
    p.note_official_directory(directory(65)).result(timeout=3)
    assert len(set(visited)) == 32
    assert (p.metadata_status()["pending"], p.metadata_status()["backlog"]) == (32, 1)
    p.close()
    new = r.new()
    assert new.note_official_directory(directory(65)) is None
    cold = []
    def recheck(*args):
        cold.append(args[0])
        return real(*args)
    monkeypatch.setattr(new, "_bundle_in_snapshot", recheck)
    new.retry_pending_metadata().result(timeout=3)
    assert len(set(cold)) == 33 and set(visited).isdisjoint(cold)
    assert new.metadata_status()["pending"] == 0 and new.retry_pending_metadata() is None
    assert r.o.requests == ["index", "commit", "tree"]
    assert r.clock.monotonic() == 0


def test_unpublished_tree_does_not_count_as_evidence_and_three_rounds_survive_restart(fixture):
    r, p = fixture, fixture.p
    p.note_official_directory(directory(0))
    r.o.failure["index"] = "300"
    p.note_official_directory(directory(33)).result(timeout=3)
    for _ in range(2):
        p.close()
        p = r.new()
        assert p.note_official_directory(directory(33)) is None
        assert p.retry_pending_metadata() is None
        r.advance(300)
        p.retry_pending_metadata().result(timeout=3)
    assert p.metadata_status()["directory_unverified"] == 33
    assert p.metadata_status()["pending"] == p.metadata_status()["backlog"] == 0
    p.close()
    p = r.new()
    r.advance(900)
    assert p.metadata_status()["directory_unverified"] == 33
    assert p.retry_pending_metadata() is None
    assert r.o.requests == ["index"] * 3


def test_oversized_directory_does_not_advance_baseline(fixture, monkeypatch):
    r, p = fixture, fixture.p
    monkeypatch.setattr(DirectoryRefreshQueue, "MAX_IDS", 35)
    p.note_official_directory(directory(0))
    assert p.note_official_directory(directory(35)) is None
    assert p.metadata_status()["directory_over_capacity"]
    assert "未推进目录水位" in p.metadata_health() and r.o.requests == []
    r.o.tree = published(34)
    p.note_official_directory(directory(34)).result(timeout=3)
    assert not p.metadata_status()["directory_over_capacity"]
    assert p.metadata_status()["pending"] == 0 and r.o.requests == ["index", "commit", "tree"]

def test_unwritable_journal_keeps_budget_and_stops_directory_http(fixture, monkeypatch):
    from astrbot_plugin_nikke.integrations.nikke_db import directory_queue

    r, p = fixture, fixture.p
    p.note_official_directory(directory(0))
    def fail(*args, **kwargs):
        raise OSError("测试：暂不可写")
    with monkeypatch.context() as m:
        m.setattr(directory_queue, "write_index", fail)
        assert p.note_official_directory(directory(33)) is None
        assert p.retry_pending_metadata() is None
        assert not p.metadata_status()["directory_durable"] and r.o.requests == []
    r.o.tree = published(33)
    r.advance(120)
    p.retry_pending_metadata().result(timeout=3)
    assert p.metadata_status()["directory_durable"]
    assert p.metadata_status()["pending"] == p.metadata_status()["backlog"] == 0
    assert r.o.requests == ["index", "commit", "tree"]


def test_absent_full_directory_uses_three_global_rounds_not_three_per_batch(fixture):
    r, p = fixture, fixture.p
    p.note_official_directory(directory(0))
    p.note_official_directory(directory(97)).result(timeout=3)
    for _ in range(2):
        r.advance(120)
        p.retry_pending_metadata().result(timeout=3)
    status = p.metadata_status()
    assert status["directory_unpublished"] == 97 and status["directory_unverified"] == 0
    assert status["pending"] == status["backlog"] == 0
    r.advance(120)
    assert p.retry_pending_metadata() is None and r.o.requests == ["index", "commit", "tree"] * 3

def test_previous_valid_tree_is_not_evidence_for_a_failed_new_round(fixture):
    r, p = fixture, fixture.p
    # 旧树有 c132，但当前上下游在三轮都未能发布，不能据旧缓存把末项标成本轮已核验。
    r.o.tree = published(33)
    p.request_metadata_refresh("c132").result(timeout=3)
    assert p.resolve_spine_bundle_source("c132", allow_remote=False)
    p.note_official_directory(directory(0))
    r.o.failure["index"] = "300"
    r.advance(120)
    p.note_official_directory(directory(33)).result(timeout=3)
    assert (p.metadata_status()["pending"], p.metadata_status()["backlog"]) == (32, 1)
    for _ in range(2):
        r.advance(300)
        p.retry_pending_metadata().result(timeout=3)
    assert p.metadata_status()["directory_unverified"] == 33
    assert p.metadata_status()["directory_unpublished"] == 0
