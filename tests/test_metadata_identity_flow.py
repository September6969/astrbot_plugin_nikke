"""不访问真实服务：以可控时钟、内存 HTTP、带遮罩的小图和合成骨架检查身份到成图的全过程。"""

from concurrent.futures import ThreadPoolExecutor
from dataclasses import replace
from datetime import datetime, timezone
from email.utils import formatdate
from pathlib import Path
from threading import Event
from types import SimpleNamespace
import base64
import io
import json
import os
import time

import httpx
import pytest
from PIL import Image, ImageDraw

from astrbot_plugin_nikke.integrations.nikke_db import provider as mod


def files(*versions):
    return [
        {"path": "l2d/" + k + ext, "type": kind, "sha": v * 40}
        for k, v in versions
        for ext, kind in (
            ("", "tree"),
            ("/hero.skel", "blob"),
            ("/hero.atlas", "blob"),
            ("/page.png", "blob"),
        )
    ]


class Origin:
    def __init__(self):
        self.index = [{"id": "c010"}]
        self.tree = files(("c010", "1"))
        self.commit = "a" * 40
        self.truncated = False
        self.sha = "b" * 40
        self.failure = {}
        self.requests = []
        self.hold = None

    def __call__(self, req):
        route = (
            "tree"
            if "/git/trees/" in req.url.path
            else "commit"
            if "/commits/" in req.url.path
            else "mirror"
            if req.url.host == "nikke-db.github.io"
            else "index"
        )
        self.requests.append(route)
        if route == "tree" and self.hold:
            self.hold[0].set()
            assert self.hold[1].wait(3)
        if route in self.failure:
            value = self.failure[route]
            if isinstance(value, Exception):
                raise value
            return httpx.Response(429, headers={"Retry-After": value})
        data = (
            self.index
            if route in {"index", "mirror"}
            else {"sha": self.commit, "commit": {"tree": {"sha": "b" * 40}}}
            if route == "commit"
            else {"sha": self.sha, "truncated": self.truncated, "tree": self.tree}
        )
        return httpx.Response(200, json=data)


@pytest.fixture
def fixture(tmp_path, monkeypatch):
    from astrbot_plugin_nikke.integrations.spine import deadline

    o = Origin()
    offset = [0]
    start = int(time.time())
    # 两层用同一条从零开始的假时钟；在精确的 120/300/900 秒边界不取真实耗时。
    clock = SimpleNamespace(time=lambda: start + offset[0], monotonic=lambda: offset[0])
    monkeypatch.setattr(mod, "time", clock)
    monkeypatch.setattr(deadline, "time", clock)
    transport = httpx.MockTransport(o)
    sync, async_ = httpx.Client, httpx.AsyncClient
    # 只替换本适配器的客户端，避免影响项目内继承 httpx.AsyncClient 的其他类。
    monkeypatch.setattr(
        mod,
        "httpx",
        SimpleNamespace(
            **{
                **vars(httpx),
                "Client": lambda **kw: sync(transport=transport, **kw),
                "AsyncClient": lambda **kw: async_(transport=transport, **kw),
            }
        ),
    )
    cache = tmp_path / "cache"
    assets = tmp_path / "assets"
    assets.mkdir()
    d = cache / "nikke-db/index"
    d.mkdir(parents=True)
    idx = d / "l2d.json"
    idx.write_text(json.dumps(o.index), encoding="utf8")
    os.utime(idx, (start, start))
    (d / "l2d-tree.json").write_text(
        json.dumps(
            {
                "tree_sha": o.sha,
                "commit_sha": o.commit,
                "entries": o.tree,
                "fetched_at": start,
            }
        ),
        encoding="utf8",
    )
    (assets / "costumes.json").write_text(
        json.dumps(
            {
                "schema_version": 3,
                "entries": [
                    {
                        "costume_id": "s77",
                        "character_resource_id": "10",
                        "spine": {"mode": "independent_asset", "asset_id": "c010_07"},
                        "source": "合成样例",
                        "source_sha256": "f" * 64,
                        "verified_at": "2020-01-01",
                    }
                ],
            }
        ),
        encoding="utf8",
    )
    providers = []

    def new(remote=True):
        p = mod.NikkeDbProvider(cache, assets, remote=remote)
        providers.append(p)
        return p

    def advance(sec):
        offset[0] += sec

    yield SimpleNamespace(p=new(), new=new, o=o, advance=advance, clock=clock, d=d)
    for p in providers:
        p.close()


def read(p, k):
    return p.resolve_spine_bundle_source(k, refresh_on_miss=True)


def done(p):
    p.metadata.future.result(timeout=3)


def test_prior_hot_cache_partial_publication_and_first_visible(fixture):
    r = fixture
    p, o = r.p, r.o
    p.note_official_directory([{"resource_id": 10}])
    r.advance(1800)
    assert (
        set(p.get_l2d_index()) == {"c010"}
        and p.get_l2d_file_tree()["commit_sha"] == "a" * 40
    )
    assert read(p, "c010").source_version == "1" * 40 and o.requests == []
    p.note_official_directory([{"resource_id": 10}, {"resource_id": 777}]).result(
        timeout=3
    )
    assert read(p, "c777") is None and o.requests == ["index", "commit", "tree"]
    r.advance(120)
    o.index += [{"id": "c777"}]
    o.tree = files(("c010", "1"), ("c777", "7"))[:-1]
    p.retry_pending_metadata().result(timeout=3)
    assert "c777" in p.get_l2d_index(allow_remote=False)
    assert read(p, "c777") is None and p.metadata_status()["pending"] == 1
    r.advance(60)
    o.tree = files(("c010", "1"), ("c777", "7"))
    o.commit = "d" * 40
    assert p.retry_pending_metadata() is None
    r.advance(60)
    p.retry_pending_metadata().result(timeout=3)
    assert (
        read(p, "c777").source_version == "7" * 40
        and p.metadata_status()["pending"] == 0
    )
    restart = r.new()
    assert read(restart, "c777").commit_sha == "d" * 40
    assert read(restart, "c010") and len(o.requests) == 9
    for _ in range(8):
        r.advance(20)
        assert p.retry_pending_metadata() is None


def test_twenty_missing_queries_do_not_wait_or_block_old(fixture):
    p, o = fixture.p, fixture.o
    assert read(p, "c010")
    o.index += [{"id": "c010_07"}]
    o.tree = files(("c010", "1"), ("c010_07", "2"))
    entered, release = o.hold = (Event(), Event())
    try:
        assert read(p, "c010_07") is None and entered.wait(2)
        with ThreadPoolExecutor(20) as pool:
            jobs = [pool.submit(read, p, "c010_07") for _ in range(20)]
            assert [j.result(timeout=1) for j in jobs] == [None] * 20
            assert (
                pool.submit(read, p, "c010").result(timeout=1).source_version
                == "1" * 40
            )
        assert o.requests == ["index", "commit", "tree"]
    finally:
        release.set()
    done(p)
    assert read(p, "c010_07").source_version == "2" * 40 and len(o.requests) == 3


@pytest.mark.parametrize(
    "kind",
    ["truncated", "bad_sha", "partial", "duplicate", "timeout", "index_duplicate"],
)
def test_bad_metadata_keeps_old_snapshot(fixture, kind):
    r = fixture
    p, o = r.p, r.o
    before = (r.d / "l2d-tree.json").read_bytes()
    before_index = (r.d / "l2d.json").read_bytes()
    o.commit = "c" * 40
    o.tree = files(("c010", "2"), ("c777", "7"))
    if kind == "truncated":
        o.truncated = True
    if kind == "bad_sha":
        o.sha = "c" * 40
    if kind == "partial":
        o.tree[-1]["sha"] = "invalid"
    if kind == "duplicate":
        o.tree.append(dict(o.tree[-1]))
    if kind == "timeout":
        o.failure["tree"] = httpx.ReadTimeout("synthetic")
    if kind == "index_duplicate":
        o.index = [{"id": "c777"}, {"id": "c777"}]
    assert p.request_metadata_refresh("c777").result(timeout=3) is None
    if kind == "index_duplicate":
        assert (r.d / "l2d.json").read_bytes() == before_index and p.is_failed(
            "index:l2d"
        )
    else:
        assert (r.d / "l2d-tree.json").read_bytes() == before and p.is_failed(
            "index:l2d-tree"
        )
        assert read(p, "c010").source_version == "1" * 40


@pytest.mark.parametrize("date", [False, True])
def test_retry_after_blocks_both_sources_not_just_current_id(fixture, date):
    r = fixture
    p, o = r.p, r.o
    o.failure["index"] = (
        formatdate(r.clock.time() + 901, usegmt=True) if date else "900"
    )
    p.request_metadata_refresh("c777").result(timeout=3)
    assert (
        o.requests == ["index"]
        and p.metadata_status()["sources"]["index"]["result"] == "rate_limited"
    )
    r.advance(899)
    assert p.request_metadata_refresh("c888") is None
    assert read(p, "c010").source_version == "1" * 40 and o.requests == ["index"]
    r.advance(2)
    o.failure.clear()
    p.request_metadata_refresh("c777").result(timeout=3)
    assert o.requests == ["index", "index", "commit", "tree"]


@pytest.mark.asyncio
@pytest.mark.parametrize(("wait", "date", "source"), [
    (300, False, "index"), (900, False, "tree"), (900, True, "index"),
])
async def test_scheduler_recovers_directory_after_retry_without_a_new_query(
    fixture, wait, date, source
):
    from astrbot_plugin_nikke.core.lifecycle.coordinator import RuntimeCoordinator
    from astrbot_plugin_nikke.core.lifecycle.scheduler import RuntimeScheduler

    r = fixture
    p, o = r.p, r.o
    assert r.clock.monotonic() == 0
    o.failure[source] = formatdate(r.clock.time() + wait, usegmt=True) if date else str(wait)
    assert p.note_official_directory([{"resource_id": 10}]) is None
    directory = [{"resource_id": 10}, {"resource_id": 522}]
    p.note_official_directory(directory).result(timeout=3)
    blocked = ["index"] if source == "index" else ["index", "commit", "tree"]
    assert o.requests == blocked
    assert "待复查身份=1" in p.metadata_health()
    assert f"下次按需复查等待={wait}秒" in p.metadata_health()

    async def unrelated(*args, **kwargs):
        pytest.fail("本例不应启动其他周期任务")

    co = RuntimeCoordinator()
    scheduler = RuntimeScheduler(
        coordinator=co, store=SimpleNamespace(get_setting=lambda _, d=None: d),
        config=dict(daily_hour=23, daily_minute=0, summary_hour=23, summary_minute=0),
        run_daily=unrelated, send_summary=unrelated, sync_announcements=unrelated,
        sync_calendar=unrelated, dispatch_announcements=unrelated,
        retry_pending_metadata=p.retry_pending_metadata,
        clock=lambda: datetime(2026, 12, 19, 4, tzinfo=timezone.utc), unix_time=lambda: 0,
    )
    try:
        o.failure.clear()
        o.index.append({"id": "c522"})
        o.tree = files(("c010", "1"), ("c522", "2"))
        for moment in sorted({120, 240, min(300, wait - 1), wait - 1}):
            r.advance(moment - r.clock.monotonic())
            await scheduler.tick()
            assert p.note_official_directory(directory) is None
            assert o.requests == blocked
        r.advance(1)
        await scheduler.tick()
        done(p)
        assert o.requests == blocked + ["index", "commit", "tree"]
        assert p.metadata_status()["pending"] == 0
        assert "待复查身份=0" in p.metadata_health()
        assert p.resolve_spine_bundle_source("c522", allow_remote=False).source_version == "2" * 40
    finally:
        await co.close()


def test_repeated_throttling_has_one_budget_per_pending_identity(fixture):
    r = fixture
    p, o = r.p, r.o
    o.failure["index"] = "900"
    p.request_metadata_refresh("c522").result(timeout=3)
    # 新的衣装在等待中加入，不延长原角色的轮数。即使首个可用 tick 迟到，也只合并复查一次。
    r.advance(800)
    assert p.request_metadata_refresh("c522") is None
    assert p.request_metadata_refresh("c010_07") is None
    r.advance(700)
    for _ in range(2):
        job = p.retry_pending_metadata()
        assert job is not None
        job.result(timeout=3)
        r.advance(900)
    job = p.retry_pending_metadata()
    assert job is not None
    job.result(timeout=3)
    assert "c522" not in p.metadata.targets()
    r.advance(900)
    assert p.retry_pending_metadata() is None
    assert p.metadata_status()["pending"] == 0
    assert o.requests == ["index"] * 4


def test_complete_tree_without_catalogue_entry_finishes_the_target(fixture):
    r = fixture
    p, o = r.p, r.o
    o.tree = files(("c010", "1"), ("c522", "2"), ("c010_07", "7"))
    p.note_official_directory([{"resource_id": 10}])
    p.note_official_directory([{"resource_id": 10}, {"resource_id": 522}]).result(timeout=3)
    assert "c522" not in p.get_l2d_index(allow_remote=False)
    assert p.resolve_spine_bundle_source("c522", allow_remote=False).asset_id == "c522"
    assert p.metadata_status()["pending"] == 0
    # 文件配对不等于索引已收录或已经过 worker 渲染。
    assert p.resolve_spine_version("c522", allow_remote=False) is None
    r.advance(120)
    assert p.retry_pending_metadata() is None
    assert o.requests == ["index", "commit", "tree"]


def test_zero_network_offline_and_three_round_ceiling(fixture):
    r = fixture
    p, o = r.p, r.o
    off = r.new(False)
    assert read(off, "c777") is None and read(off, "c010") and o.requests == []
    assert p.note_official_directory([]) is None
    assert p.request_metadata_refresh("missing") is None
    p.note_official_directory([{"resource_id": 10}])
    p.note_official_directory([{"resource_id": n} for n in range(90)]).result(timeout=3)
    assert p.metadata_status()["pending"] <= 32
    for _ in range(2):
        r.advance(120)
        p.retry_pending_metadata().result(timeout=3)
    r.advance(60)
    assert (
        p.retry_pending_metadata() is None
        and p.metadata_status()["pending"] == 0
        and len(o.requests) == 9
    )
    p.close()
    assert p.request_metadata_refresh("c999") is None


@pytest.fixture
def lineup(tmp_path):
    from astrbot_plugin_nikke.features.character.lineup_portrait_resolver import (
        LineupPortraitResolver,
    )

    root = tmp_path / "si"
    root.mkdir()
    for name, color in {
        "si_c010_00_s": "blue",
        "si_c010_03_s": "green",
        "si_c777_03_s": "red",
        "default": "gray",
    }.items():
        im = Image.new("RGBA", (19, 19))
        ImageDraw.Draw(im).ellipse((3, 3, 15, 15), fill=color)
        im.save(root / (name + ".png"))
    a = LineupPortraitResolver.__new__(LineupPortraitResolver)
    a.search_roots = [root]
    a.fallback_file = root / "default.png"
    a._res_to_char = {
        i: {"resource_id": i, "name": str(i), "character_id": i + 1000}
        for i in (10, 777)
    }
    a._tid_to_char = {i + 1000: v for i, v in a._res_to_char.items()}
    a._name_to_char = {}
    a._avatar_map = {888: {"resource_id": 10, "costume_index": 3}}
    a._costume_map = {
        "s77": {"resource_id": 10, "costume_index": 3},
        "sother": {"resource_id": 777, "costume_index": 3},
        "s09": {"resource_id": 10, "costume_index": 9},
    }
    return a


def pixels(out):
    with Image.open(out.local_path) as im:
        assert im.getpixel((0, 0))[3] == 0
        return im.getpixel((9, 9))


@pytest.mark.parametrize(
    "select",
    [{"resource_id": 10}, {"tid": 1010}, {"character_id": 1010}, {"avatar_id": 888}],
)
def test_other_owners_same_number_skin_is_not_a_hit(lineup, select):
    result = lineup.resolve(**select, costume_id="sother")
    assert (
        result.is_fallback
        and result.fallback_reason == "COSTUME_OWNER_MISMATCH"
        and result.resource_id == 10
    )
    assert pixels(result) == (128, 128, 128, 255)


def test_masked_avatar_has_explicit_default_unknown_and_missing_variants(lineup):
    assert pixels(lineup.resolve(resource_id=10)) == (0, 0, 255, 255)
    assert not lineup.resolve(resource_id=10, costume_id=0).is_fallback
    assert pixels(lineup.resolve(tid=1010, costume_id="s77")) == (0, 128, 0, 255)
    assert pixels(lineup.resolve(costume_id="sother")) == (255, 0, 0, 255)
    for skin in ("unknown", "s09"):
        assert pixels(lineup.resolve(resource_id=10, costume_id=skin)) == (
            128,
            128,
            128,
            255,
        )
    assert pixels(lineup.resolve(tid=98765, costume_id="s77")) == (128, 128, 128, 255)


def test_trace_image_and_new_runtime_incompatible_stays_same_costume(
    fixture, lineup, tmp_path
):
    from jinja2 import Environment
    from astrbot_plugin_nikke.core.assets.portrait_state import describe_character
    from astrbot_plugin_nikke.features.character.models import CharacterCardAssets
    from astrbot_plugin_nikke.tests.test_character_replica import example_card
    from astrbot_plugin_nikke.tests.test_runtime_character_portrait import (
        RuntimeCharacterPortraitTests,
    )
    from astrbot_plugin_nikke.ui.payloads.character import CharacterT2IPayloadBuilder
    from astrbot_plugin_nikke.ui.t2i_assets import T2IAssetResolver
    from astrbot_plugin_nikke.ui.t2i_templates import T2ITemplateLoader

    r = fixture
    p, o = r.p, r.o
    root = tmp_path / "render"
    root.mkdir()
    m, worker, fetcher, _ = RuntimeCharacterPortraitTests()._manager(root)
    original = m.nikke_db
    m.nikke_db = m.environment.nikke_db = p
    m.lineup_resolver = lineup
    m.character_master = SimpleNamespace(
        resolve_resource_id=lambda i: object() if i == 10 else None
    )
    directory = [
        {"resource_id": 10, "name_code": 10},
        {"resource_id": 777, "name_code": 77},
    ]

    def inspect(spec):
        count = len(o.requests), worker.calls
        report = describe_character(m, directory, spec)
        assert (
            count == (len(o.requests), worker.calls)
            and str(tmp_path) not in report
            and "https:" not in report
        )
        return report

    try:
        assert "仅缓存快照未见" in inspect("name:77") and "name_code=77" in inspect(
            "c777"
        )
        assert "本地主表无" in inspect("c777") and "尚无这套衣装" in inspect("c777")
        assert "所属角色不符" in inspect("c777 s77") and "映射缺失" in inspect(
            "c10 unknown"
        )
        assert "角色或衣装未核验" in inspect("c912") and o.requests == []
        assert m.get_character_portrait(77, 777).size == (600, 900)
        done(p)
        assert "最近成功取回的快照未收录" in inspect("c777") and "中性占位" in inspect(
            "c777"
        )
        r.advance(120)
        o.index += [{"id": "c777"}, {"id": "c010_07"}]
        o.tree = files(("c010", "1"), ("c777", "7"), ("c010_07", "2"))
        p.retry_pending_metadata().result(timeout=3)
        art = m.get_character_portrait(77, 777)
        assert art.size == (32, 64) and art.getpixel((16, 32)) == (22, 177, 88, 255)
        assert "当前版本新渲染" in inspect("c777") and "777777777777" in inspect("c777")
        assert m.get_character_portrait(
            77, 777
        ).size == art.size and "当前版本渲染缓存" in inspect("c777")
        card = replace(
            example_card(),
            resource_id="777",
            name_code="77",
            costume_id=None,
            name_cn="合成角色",
            name_en="Synthetic",
            commander_name="离线验收",
        )
        assets = CharacterCardAssets(art, {}, None, None, None, None, None, None)
        data = CharacterT2IPayloadBuilder(
            T2IAssetResolver(), identity_resolver=p
        ).build(card, assets)
        uri = data["character_art_data_uri"]
        with Image.open(io.BytesIO(base64.b64decode(uri.split(",", 1)[1]))) as embedded:
            assert embedded.getpixel((16, 32))[:3] == (22, 177, 88)
        loader = T2ITemplateLoader()
        html = Environment().from_string(loader.load("character")).render(data)
        assert uri in html and 'class="art"' in html
        (tmp_path / "fresh-character.html").write_text(html, encoding="utf8")
        art.save(tmp_path / "fresh-character.png")
        assert m.get_character_portrait(10, 10, "s77").size == (32, 64)
        assert "本地 SI 文件命中（衣装序号 3）" in inspect("c10 s77")
        r.advance(120)
        o.tree = files(("c010", "1"), ("c777", "7"), ("c010_07", "3"))
        fetcher.bundle.skeleton.write_text(
            '{"skeleton":{"spine":"4.2.01"}}', encoding="utf8"
        )
        p.request_metadata_refresh("c010_07").result(timeout=3)
        assert m.get_character_portrait(10, 10, "s77").getpixel(
            (16, 32)
        ) == art.getpixel((16, 32))
        last = inspect("c10 s77")
        assert (
            "同角色同衣装旧图；骨架版本与 worker 不匹配" in last
            and "222222222222" in last
            and "333333333333" in last
        )
        assert m.get_character_portrait(77, 777, "s77").size == (
            600,
            900,
        ) and "中性占位；角色或衣装未解析" in inspect("c777 s77")
        from astrbot_plugin_nikke.core.assets.spine_assets import SpineAssetService

        off = r.new(False)
        m.environment.nikke_db = off
        m.environment.remote = False
        restart = SpineAssetService(m.environment)
        assert restart.get_character_portrait(10, 10, "s77").size == (32, 64)
        assert restart.get_character_portrait(77, 777, "s77").size == (600, 900)
    finally:
        m.close()
        original.close()


@pytest.mark.asyncio
async def test_admin_gate_is_before_readonly_diagnosis():
    from unittest.mock import Mock
    from astrbot_plugin_nikke.application.commands.account import AccountCommandHandler
    from astrbot_plugin_nikke.tests.test_account_command_contract import context

    check = Mock(return_value="素材诊断样例")
    h = AccountCommandHandler(
        application=None,
        public_base_url="",
        allow_group_bind=False,
        runtime_health=lambda: None,
        render_manual_summary=None,
        asset_diagnostics=check,
    )
    denied = await h.handle(
        context(admin=False, operation="admin", action="素材", value="c010 s77")
    )
    assert "仅管理员" in denied.messages[0].text
    check.assert_not_called()
    ok = await h.handle(
        context(admin=True, operation="admin", action="素材", value="c010 s77")
    )
    check.assert_called_once_with("c010 s77")
    assert ok.messages[0].text == "素材诊断样例"
