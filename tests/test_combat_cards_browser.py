# SPDX-License-Identifier: GPL-3.0-or-later
"""战役、单突和竞技场通过生产 payload、Jinja、Chromium 离线验证。"""

from __future__ import annotations

import os
from dataclasses import replace

import pytest
from jinja2 import Environment, StrictUndefined
from PIL import Image

from astrbot_plugin_nikke.features.arena.models import (
    ArenaAnalysis, ArenaCharacter, ArenaTeam, ArenaThreeTeamPlan,
    BurstChain, BurstStep, MatchupEvidence, Provenance, Recommendation, SpeedEstimate,
)
from astrbot_plugin_nikke.features.campaign.models import ClearLineupStatus, StageClearMember, StageClearRecord
from astrbot_plugin_nikke.features.solo_raid.builder import Member, build_five_teams
from astrbot_plugin_nikke.features.solo_raid.seasons import Boss
from astrbot_plugin_nikke.ui.payloads.arena import ArenaT2IPayloadBuilder
from astrbot_plugin_nikke.ui.payloads.solo_raid import SoloRaidPayloadBuilder
from astrbot_plugin_nikke.ui.renderers.t2i import T2IRenderer


class ExampleArt:
    """合成双色测试图，仅用于验证纵横比及缺图布局。"""

    def __init__(self):
        self.art = Image.new("RGBA", (60, 94), "#4677a1")
        self.art.paste("#c5e4fa", (16, 8, 44, 66))

    def get_lineup_portrait(self, member):
        return self.art if member.slot % 2 else None

    def get_lineup_portrait_by_resource_id(self, code):
        return (self.art, False) if code == "example" else (None, True)


def campaign_record(case: str):
    names = ["皇冠", "阿妮斯：超级巨星", "白雪公主：重型武装", "桃乐丝：机缘巧遇", "海伦"]
    numbers = [232663, 258765, 260154, 265133, 269885]
    members = [
        StageClearMember(i, 441, n, i, name_cn=name, resource_id="example", name_code=i)
        for i, (name, n) in enumerate(zip(names, numbers), 1)
    ]
    if case in {"long", "wide_digits"}:
        members[0].name_cn = "常规特殊行动边界测试合成长名称第十九测试角色战斗形态仅用于版面验证"
        for member in members:
            member.combat = 999_999_999
    if case in {"unavailable", "rate_limited", "error"}:
        status = {
            "unavailable": ClearLineupStatus.UNAVAILABLE,
            "rate_limited": ClearLineupStatus.RATE_LIMITED,
            "error": ClearLineupStatus.ERROR,
        }[case]
        return StageClearRecord("UNKNOWN", 46, "46-40", 123456, status=status,
                                status_message="本次没有可展示的通关阵容。")
    return StageClearRecord("HARD" if case in {"long", "wide_digits"} else "NORMAL", 46, "46-40", 123456,
                            members=members, commander_name="合成案例", plugin_version="TEST")


def solo_plan(case: str):
    if case == "full":
        return build_five_teams([
            Member(str(i+1), f"队员 {i+1:02}", f"Step{i%3+1}") for i in range(25)
        ])
    name = "拉毗" if case == "missing" else "尚未识别爆裂的超长角色名称测试" * 3
    stage = "Step1" if case == "missing" else ""
    return build_five_teams(
        [Member("1", name, stage, "Iron", "example")],
        damage_model={"per_member": 0, "label": "合成模型"} if case == "zero" else None,
    )


def arena_dtos(edge=False):
    provenance = Provenance("mock-arena-fixture", "reference-v1", "reference", ())
    name = ("超长角色名称边界示例" * 4) if edge else "阿妮斯：超级巨星"
    names = [name, "诺雅", "饼干", "豺狼", "海伦"]
    speeds = SpeedEstimate(None if edge else 2.5, provenance)

    def lineup(prefix, offset):
        return ArenaTeam(tuple(
            ArenaCharacter(f"{prefix}{i}", names[(i+offset) % 5], f"{prefix}{i}",
                           i % 3 + 1, provenance, resource_id="example" if edge and i % 2 else "")
            for i in range(5)
        ))

    def chain(team):
        return BurstChain(tuple(
            BurstStep(char.burst, i, char.key, char.name) for i, char in enumerate(team.characters[:3], 1)
        ), not edge, ("测试缺口",) if edge else (), provenance)

    def match(i):
        enemy = lineup(f"敌{i}", i)
        ally = lineup(f"我{i}", i+1)
        reason = "同一场的敌我位置应成对显示" * 26 if edge else "保留模板参考，效果以实战为准。"
        evidence = (MatchupEvidence("mechanic", "fixture", provenance),
                    MatchupEvidence("heuristic", reason, provenance))
        recommendation = Recommendation(ally, chain(ally), speeds, 64, evidence, ("技能与养成数据待确认。",))
        return ArenaAnalysis(enemy, chain(enemy), speeds, (recommendation,), ("相对评分，不是获胜概率。",),
                             "fixture", 1, snapshot_date="2026-12-17")

    matches = tuple(match(i) for i in range(3))
    single = replace(matches[0], recommendations=tuple(m.recommendations[0] for m in matches))
    three = ArenaThreeTeamPlan(matches, tuple(m.recommendations[0] for m in matches), "fixture", 3, False,
                              ("同一结果的全部页允许完整回退。",))
    return single, three


@pytest.mark.asyncio
async def test_combat_cards_on_production_renderer_and_real_chromium():
    playwright = pytest.importorskip("playwright.async_api")
    # 不要求日常 CI 安装浏览器；验收环境启动并运行实际 Chrome，绝不访问上游。
    binary = os.environ.get("PLAYWRIGHT_CHROMIUM_EXECUTABLE_PATH")
    async with playwright.async_playwright() as api:
        try:
            browser = await api.chromium.launch(executable_path=binary, headless=True)
        except playwright.Error as exc:
            if not binary and "Executable doesn't exist" in str(exc):
                pytest.skip("需要已安装的 Playwright Chromium 或显式 Chrome 路径")
            raise
        page = await browser.new_page()
        page.set_default_timeout(3000)
        urls, images = [], []
        async def abort(route):
            urls.append(route.request.url)
            await route.abort()
        await page.route("**/*", abort)

        async def render(template, payload, *, options):
            assert options["full_page"] and options["type"] == "png"
            env = Environment(undefined=StrictUndefined)
            await page.set_viewport_size(options["viewport"])
            await page.set_content(env.from_string(template).render(**payload), wait_until="load")
            await page.evaluate("document.fonts.ready")
            assert await page.evaluate("document.documentElement.scrollWidth === innerWidth")
            assert await page.locator("img").evaluate_all("(imgs)=>imgs.every(i=>i.complete&&i.naturalWidth)")
            images.append(await page.screenshot(type="png", full_page=True))
            return "local.png"

        renderer = T2IRenderer(render, ExampleArt())
        for case in ("normal", "long", "wide_digits", "unavailable", "rate_limited", "error"):
            record = campaign_record(case)
            await renderer.render_campaign_history(record)
            assert await page.evaluate("innerWidth === 1600 && document.documentElement.scrollHeight === 900")
            if record.members:
                assert await page.locator(".portrait-card").count() == 5
                if case == "wide_digits":
                    # 用系统等宽回退模拟不同宿主的数字宽度，布局仍须完整保留九位战力。
                    await page.locator(".campaign .combat").evaluate_all(
                        "nodes => nodes.forEach(node => node.style.fontFamily = 'monospace')"
                    )
                slots = await page.locator(".portrait-card").evaluate_all("""rows=>rows.map(row=>{
                  const bounds = row.getBoundingClientRect();
                  const name = row.querySelector('.character-name');
                  const level = row.querySelector('.level');
                  const cp = row.querySelector('.combat');
                  const n=name.getBoundingClientRect(), c=cp.getBoundingClientRect(), l=level.getBoundingClientRect();
                  const value = document.createRange();
                  value.selectNodeContents(cp);
                  const numbers = [...value.getClientRects()];
                  return {
                    name: name.textContent,
                    levelsReadable: parseFloat(getComputedStyle(level).fontSize) * 432 / innerWidth >= 10,
                    contained: [n,c,l].every(box => box.top >= bounds.top && box.bottom <= bounds.bottom+1),
                    separate: n.right < c.left && (l.right <= c.left || c.bottom <= l.top+1),
                    // 字体回退可以在一行内产生几个矩形；检查实测边界，而非矩形个数。
                    powerFits: numbers.length > 0 && numbers.every(r =>
                      r.top < numbers[0].bottom && r.bottom > numbers[0].top &&
                      r.left >= c.left-1 && r.right <= c.right+1),
                    powerBounds: [c.left, c.right, numbers.map(r => [r.left, r.right, r.top])],
                  };
                })""")
                checks = ("levelsReadable", "contained", "separate", "powerFits")
                failures = [slot for slot in slots if not all(slot[key] for key in checks)]
                assert not failures, (case, failures)
                assert await page.locator(".campaign-context .state-available").text_content() == "历史阵容"
                assert await page.locator(".metric-value").text_content() == f"{record.total_combat:,}"
                assert await page.locator(".metric-value").evaluate("""value=>{
                    const range=document.createRange();
                    range.selectNodeContents(value);
                    const lines=[...range.getClientRects()], hero=value.closest('header').getBoundingClientRect();
                    return lines.length===1 && lines.every(r=>r.left>=hero.left && r.right<=hero.right &&
                      r.top>=hero.top && r.bottom<=hero.bottom+1);
                }""")
                assert await page.locator(".placeholder").count() == 2
            else:
                assert await page.locator(".mode").text_content() == "难度待确认"
                assert await page.locator(".metric-value").text_content() == "—"
                assert await page.locator(".empty-state").count() == 1
                label = {"unavailable": "暂无可查询阵容", "rate_limited": "请求过频", "error": "查询不可用"}[case]
                assert await page.locator(".campaign-context .badge").text_content() == label

        for case, count in (("full", 25), ("missing", 1), ("zero", 1)):
            plan = solo_plan(case)
            payload = SoloRaidPayloadBuilder(ExampleArt()).build(plan, boss=Boss("synthetic", "合成首领", ""))
            await renderer.render_view("solo_raid", payload)
            assert await page.locator(".solo-team").count() == 5
            assert await page.locator(".solo-member").count() == 25
            assert await page.locator(".solo-empty").count() == 25-count
            assert await page.locator("[data-gap]").count() == sum(not t.chain_ok for t in plan.teams)
            assert await page.locator(".solo-footer").count() == 0
            damage = await page.locator(".solo-damage").inner_text()
            if case == "zero":
                assert "预估 · 合成模型 0" in damage
            else:
                assert "暂未启用伤害估算" in damage

        for edge in (False, True):
            single, three = arena_dtos(edge)
            for family, result in (("arena_matchup", single), ("arena_three_teams", three)):
                pages = ArenaT2IPayloadBuilder(ExampleArt()).pages(result)
                labels = []
                for payload in pages:
                    await renderer.render_payload(family, payload)
                    assert "mock-arena-fixture · 2026-12-17 · referen" in await page.locator(".source").inner_text()
                    assert await page.locator(".match").count() == len(payload["matches"])
                    labels.extend(await page.locator(".match h2").all_text_contents())
                    assert await page.locator(".match").evaluate_all("""matches=>matches.every(m=>{
                      const enemy=m.querySelectorAll('.enemy .member'), ally=m.querySelectorAll('.ally .member');
                      return ally.length===5 && (!enemy.length || (enemy.length===5 && Array.from(enemy).every((e,i)=>
                        Math.abs(e.getBoundingClientRect().left-ally[i].getBoundingClientRect().left)<1)));
                    })""")
                    assert await page.evaluate("document.body.getBoundingClientRect().height <= innerHeight + 2")
                    assert await page.locator(".match-speed").first.inner_text() == ("数据不足" if edge else "2.5 RL")
                    assert await page.locator(".chain-state").first.inner_text() == ("链有缺口" if edge else "链完整")
                    assert await page.locator(".chain-position").evaluate_all(
                        "(nodes) => nodes.every(n => n.getClientRects().length === 1)"
                    )
                expected = [f"第 {i} 场对位" if family.endswith("teams") else f"推荐 {i}" for i in range(1, 4)]
                assert labels == expected
                if edge:
                    assert len(pages) > 1
        assert not urls
        assert all(raw.startswith(b"\x89PNG") for raw in images)
        await browser.close()
