# SPDX-License-Identifier: GPL-3.0-or-later
"""联盟突袭和九宫格的离线渲染回归：真实模板、合成数据、无账号或网络。"""

import os
from pathlib import Path
from types import SimpleNamespace

from jinja2 import Environment, StrictUndefined
from PIL import Image
import pytest

from astrbot_plugin_nikke.features.raid.models import (
    BossStatus, RaidBossData, RaidResponseCoverage, RaidState, UnionRaidOverviewData,
)
from astrbot_plugin_nikke.features.raid.participants import (
    RaidAttackData, RaidParticipantSummary, RaidRankingData, RaidSquadMember,
)
from astrbot_plugin_nikke.ui.payloads.favorite_grid import FavoriteGridPayloadBuilder
from astrbot_plugin_nikke.ui.renderers.t2i import T2IRenderer

LONG_NAME = "超长中文合成角色名称换行测试，不改变角色身份 Alpha 08 " * 2


class LocalAssets:
    """只有本地合成 PNG。皮肤 10991 属于角色 10，不允许借给角色 17。"""

    def __init__(self, folder: Path):
        self.skin = folder / "synthetic-skin.png"
        Image.new("RGBA", (256, 128), "#a27654").save(self.skin)
        self.avatar = Image.new("RGBA", (128, 256), "#3d567a")
        self.lookups = []

    def get_lineup_portrait_by_resource_id(self, resource_id):
        self.lookups.append(("base", resource_id))
        return (self.avatar, False) if resource_id in {"10", "17"} else (None, True)

    def get_lineup_portrait(self, member):
        return self.avatar if member.slot == 1 else None

    def resolve_lineup_portrait(self, *, costume_id):
        self.lookups.append(("skin", costume_id))
        return SimpleNamespace(is_fallback=costume_id != "10991", resource_id=10, local_path=self.skin)


def test_favorite_payload_preserves_slots_and_does_not_substitute_wrong_costume(tmp_path):
    assets = LocalAssets(tmp_path)
    data = FavoriteGridPayloadBuilder(assets).build([
        {"index": 1, "name": "测试甲", "resource_id": "10", "name_code": "a"},
        {"index": 2, "name": "测试甲", "resource_id": "10", "name_code": "a",
         "costume_id": "10991", "costume_name": "指定造型"},
        {"index": 3, "name": "测试甲", "resource_id": "10", "name_code": "a"},
        {"index": 5, "name": "测试乙", "resource_id": "17", "name_code": "b",
         "costume_id": "10991", "costume_name": "无法核实的造型"},
        {"index": 6, "name": "测试丙", "resource_id": "10", "costume_name": "缺少身份的造型"},
    ])
    rows = data["cells"]
    assert [c["index"] for c in rows] == list(range(1, 10))
    assert [c["index"] for c in rows if c["empty"]] == [4, 7, 8, 9]
    assert [c["name"] for c in rows[:3]] == ["测试甲"] * 3
    assert rows[0]["portrait"] == rows[2]["portrait"] and rows[0]["portrait"]
    assert rows[1]["portrait"] and rows[1]["portrait"] != rows[0]["portrait"]
    assert rows[1]["skin_name"] == "指定造型"
    assert rows[4]["portrait"] is None and rows[5]["portrait"] is None
    assert assets.lookups.count(("base", "10")) == 1
    assert ("base", "17") not in assets.lookups


def example_overview():
    bosses = [
        RaidBossData("1", "已击破", 0, 500000000, 0.0, 1.0, BossStatus.DEFEATED),
        RaidBossData("2", "生命未知", 729000, None, None, None, BossStatus.UNKNOWN),
        RaidBossData("3", LONG_NAME, 12, 1000, .012, .988, BossStatus.UNKNOWN),
    ]
    return UnionRaidOverviewData(
        guild_name="合成联盟", difficulty=0, level=7, total_progress=None,
        total_current_hp=None, total_max_hp=None, bosses=bosses, season_end=None,
        fetched_at="2026-10-16 12:00", plugin_version="测试",
        response_coverage=RaidResponseCoverage.PARTIAL_RANGE, partial_boss_records=True,
        raid_state=RaidState.ACTIVE, current_season_name="第 7 季",
    )


async def local_chromium(pw):
    options = {"executable_path": os.environ["NIKKE_CHROMIUM"]} if os.environ.get("NIKKE_CHROMIUM") else {}
    return await pw.chromium.launch(**options)


async def render_entry(browser, output, assets=None):
    requests = []
    page = await browser.new_page(device_scale_factor=1)
    async def block(route):
        requests.append(route.request.url)
        await route.abort()
    await page.route("**/*", block)

    async def native(template, payload, *, options):
        assert options["type"] == "png" and options["full_page"]
        assert options["viewport"]["width"] == 1080
        markup = Environment(autoescape=False, undefined=StrictUndefined).from_string(template).render(**payload)
        assert 'script-src \'none\'' in markup and 'img-src data:' in markup
        await page.set_viewport_size(options["viewport"])
        await page.set_content(markup, wait_until="load")
        await page.evaluate("document.fonts.ready.then(() => true)")
        await page.screenshot(path=output, full_page=True)
        assert not requests
        return str(output)

    return T2IRenderer(native, assets), page


async def assert_layout(page, selectors):
    """验证全页、主要文字字号、最小辅字和状态块文字实际对比。"""
    fit = await page.evaluate("""(selectors) => {
      const contrast = (a,b) => {
        const L = s => s.match(/[0-9.]+/g).slice(0,3).map(Number)
            .map(n => n/255 <= .04045 ? n/255/12.92 : ((n/255+.055)/1.055)**2.4)
            .reduce((x,y,i)=>x+y*[.2126,.7152,.0722][i],0)
        const x=L(a), y=L(b)
        return (Math.max(x,y)+.05)/(Math.min(x,y)+.05)
      }
      return {
        width: document.documentElement.scrollWidth,
        height: document.documentElement.scrollHeight,
        foot: document.querySelector('footer')?.getBoundingClientRect().bottom || 0,
        mainSize: Math.min(...[...document.querySelectorAll(selectors)].map(el=>parseFloat(getComputedStyle(el).fontSize))),
        mainCount: document.querySelectorAll(selectors).length,
        minAux: Math.min(...[...document.body.querySelectorAll('*')].filter(el=>
          el.getBoundingClientRect().width && [...el.childNodes].some(n=>n.nodeType===3 && n.textContent.trim())
         ).map(el=>parseFloat(getComputedStyle(el).fontSize))),
        minContrast: Math.min(...[...document.querySelectorAll('.state')].map(el=>{
          const s=getComputedStyle(el); return contrast(s.color,s.backgroundColor)
        })),
      }
    }""", selectors)
    assert fit["mainCount"]
    assert fit["width"] == 1080 and fit["foot"] <= fit["height"] + 1
    assert fit["mainSize"] * 432 / 1080 >= 14
    assert fit["minAux"] * 432 / 1080 >= 7
    assert fit["minContrast"] >= 4.5
    assert await page.locator("button").count() == 0


@pytest.mark.asyncio
async def test_chromium_overview_missing_max_and_zero_are_distinct(tmp_path):
    chromium = pytest.importorskip("playwright.async_api")
    async with chromium.async_playwright() as pw:
        browser = await local_chromium(pw)
        try:
            render, page = await render_entry(browser, tmp_path / "overview.png")
            await render.render_view("union_overview", example_overview())
            bosses = page.locator(".boss-row")
            assert await bosses.count() == 5
            assert "0.0%" in await bosses.nth(0).inner_text()
            assert "已击破" in await bosses.nth(0).inner_text()
            assert await bosses.nth(0).locator(".hp-track").count() == 1
            assert "待确认" in await bosses.nth(1).inner_text()
            assert "729,000" in await bosses.nth(1).inner_text()
            assert await bosses.nth(1).locator(".hp-track").count() == 0
            assert await bosses.nth(1).locator(".hp-unknown").count() == 1
            hint = bosses.nth(1).locator(".boss-reading .muted")
            assert (await hint.bounding_box())["height"] <= await hint.evaluate(
                "e => parseFloat(getComputedStyle(e).lineHeight) + 1"
            )
            assert "0.0%" not in await bosses.nth(1).inner_text()
            assert LONG_NAME.strip() in await bosses.nth(2).inner_text()
            # 三个真实返回、两个纯占位：严格模板也不得造出头像、血条或虚构百分比。
            missing = page.locator(".boss-row.is-placeholder")
            assert await missing.count() == 2
            assert await missing.locator("img, .hp-track, .boss-percent").count() == 0
            assert await missing.locator(".boss-reading .state").all_text_contents() == ["未返回"] * 2
            await assert_layout(page, ".boss-percent, .hp-unknown, .raid-state-metrics dd")
        finally:
            await browser.close()


@pytest.mark.asyncio
async def test_chromium_records_ties_and_member_positions_without_avatar(tmp_path):
    chromium = pytest.importorskip("playwright.async_api")
    async with chromium.async_playwright() as pw:
        browser = await local_chromium(pw)
        try:
            render, page = await render_entry(browser, tmp_path / "ranking.png")
            attacks = [RaidAttackData("1", 1, 0, 7, 0, 0, False, [
                RaidSquadMember(str(tid), 441, 200000+i, i) for i, tid in
                reversed(list(enumerate([201004, 301704, 447105, 423401, 235207], 1)))
            ])]
            participants = [RaidParticipantSummary(LONG_NAME, 0, 1, attacks),
                            RaidParticipantSummary("无图合成测试", 0, 1, attacks)]
            data = RaidRankingData(participants, total_records=2)
            await render.render_view("union_records", data)
            assert await page.locator(".tie").count() == 2
            assert await page.locator(".rank-table .damage").all_text_contents() == ["0", "0"]
            assert "无法确认" in await page.locator("main").inner_text()
            assert await page.locator(".share-track").count() == 0
            await assert_layout(page, ".rank-table .damage, .raid-metrics dd")
            await render.render_view("union_records", RaidRankingData([]))
            assert "暂无返回记录，不表示本赛季未战斗" in await page.locator("main").inner_text()
            assert "已确认未出刀" not in await page.locator("main").inner_text()
            member_data = RaidRankingData(participants[:1], scope="CURRENT_RESPONSE_MEMBER", total_records=1)
            await render.render_view("union_member", member_data)
            assert await page.locator(".member-slot").all_text_contents() == ["P1", "P2", "P3", "P4", "P5"]
            assert await page.get_by_text("暂无头像", exact=True).count() == 5
            assert "难度 0 · 层级 7 · 阶段 0" in await page.locator(".attack-target + .scope").inner_text()
            assert await page.locator(".attack-result .state").inner_text() == "非尾刀"
            assert await page.locator(".attack-damage").inner_text() == "0"
            await assert_layout(page, ".attack-damage, .raid-metrics dd")
        finally:
            await browser.close()


@pytest.mark.asyncio
async def test_chromium_favorite_names_fixed_crops_and_empty_slot(tmp_path):
    chromium = pytest.importorskip("playwright.async_api")
    async with chromium.async_playwright() as pw:
        browser = await local_chromium(pw)
        try:
            render, page = await render_entry(browser, tmp_path / "favorites.png")
            assets = LocalAssets(tmp_path)
            payload = FavoriteGridPayloadBuilder(assets).build([
                {"index":1, "name":LONG_NAME, "resource_id":"10"},
                {"index":2, "name":"测试甲", "resource_id":"10", "costume_id":"10991", "costume_name":"指定皮肤"},
                {"index":4, "name":"测试甲", "resource_id":"10"},
                {"index":9, "name":"测试乙", "resource_id":"99"},
            ])
            await render.render_view("favorite_grid", payload)
            assert await page.locator(".cell-index").all_text_contents() == [f"P{i}" for i in range(1,10)]
            assert await page.locator(".grid-cell.is-empty").count() == 5
            assert LONG_NAME.strip() == (await page.locator(".cell-name").first.text_content()).strip()
            assert await page.locator(".cell-skin").inner_text() == "指定皮肤"
            assert await page.get_by_text("头像暂缺", exact=True).count() == 1
            assert await page.locator("img").count() == 3
            geometry = await page.locator(".grid-cell").evaluate_all("""cells=>cells.map(e=>{
              const b=e.getBoundingClientRect(), r=document.createRange()
              r.selectNodeContents(e.querySelector('.cell-caption'))
              const t=r.getBoundingClientRect(), img=e.querySelector('img')
              const within = (child,parent) => child.top>=parent.top-1 && child.bottom<=parent.bottom+1 &&
                                            child.left>=parent.left-1 && child.right<=parent.right+1
              const art=e.querySelector('.cell-visual').getBoundingClientRect()
              return [b.width,b.height,within(t,b),img ? getComputedStyle(img).objectFit : null,
                      !img || within(img.getBoundingClientRect(),art)]
            })""")
            widths = [w for w, _, _, _, _ in geometry]
            heights = [h for _, h, _, _, _ in geometry]
            assert max(widths) - min(widths) < 0.25 and max(heights) - min(heights) < 0.25
            assert all(fit and contained and crop in (None,"contain") for _,_,fit,crop,contained in geometry), geometry
            await assert_layout(page, ".grid-header h1, .cell-name.regular")
        finally:
            await browser.close()
