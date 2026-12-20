# SPDX-License-Identifier: GPL-3.0-or-later
"""Roster through the actual workspace web routes, with loopback and in-memory stand-ins only."""

from __future__ import annotations

import asyncio
import unittest
from types import SimpleNamespace
from urllib.parse import urlsplit

from aiohttp import web
from aiohttp.test_utils import TestServer

from astrbot_plugin_nikke.features.web_portal import PortalSessionStore
from astrbot_plugin_nikke.integrations.web.portal_bridge import PortalHostBridge
from astrbot_plugin_nikke.integrations.web.portal_security import PORTAL_CSP
from astrbot_plugin_nikke.integrations.web.workspace_service import WORKSPACE_COOKIE, WorkspaceWebService

from portal_browser_runtime import async_launch, unavailable

try:
    from playwright.async_api import async_playwright, expect
except ImportError:
    unavailable("Missing optional Playwright")


def rows(n):
    # Deliberately reverse the user-visible ranking; production load_roster must sort it.
    return [
        dict(name_code=f"C{i:03}", name_zh_cn=f"演示角色{i:03}", combat=1000-i, grade=0,
             burst=("Step1", "Step2", "Step3", "AllStep", "NewStage", "")[(i-1) % 6],
             element="Iron", skill1_level=0, skill2_level=None, ulti_skill_level=7)
        for i in range(n, 0, -1)
    ]


class WorkspaceRosterBrowser(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.apis, self.outside, self.errors, self.cards = [], [], [], []
        self.items = rows(85)
        self.block_first = None
        self.roster_fails = False
        self.roster_hold = None
        self.profile_calls = 0

        async def load_roster(_):
            if self.roster_hold is not None:
                await self.roster_hold.wait()
            if self.roster_fails:
                raise RuntimeError("fixture")
            return self.items

        async def card(_, query, _directory):
            self.cards.append(query)
            if self.block_first is not None and len(self.cards) == 1:
                await self.block_first.wait()
            opt = SimpleNamespace(display_name=f"{query} 装备", tier=1)
            return SimpleNamespace(name_cn=f"单卡 {query}", level=1, combat=0, skill1_level=0,
                                   skill2_level=2, burst_skill_level=3,
                                   equipment={"head": SimpleNamespace(options=(opt,))})

        async def profile(_):
            self.profile_calls += 1
            return SimpleNamespace(commander_name="演示档案", commander_level=123)

        sessions = PortalSessionStore()
        service = WorkspaceWebService(
            site_origin="", sessions=sessions, bridge=PortalHostBridge(),
            store=SimpleNamespace(get_account=lambda *_, **__: {"nickname": "演示"}),
            profile_application=SimpleNamespace(build_dashboard=profile),
            toolbox=SimpleNamespace(roster_loader=load_roster),
            character_application=SimpleNamespace(character_card=card),
        )
        app = web.Application()
        service.mount(app)
        server = TestServer(app, host="127.0.0.1")
        await server.start_server()
        self.addAsyncCleanup(server.close)
        self.origin = service.site_origin = str(server.make_url("/")).rstrip("/")
        self.cookie = sessions.claim_workspace(sessions.create_workspace_link("fixture"))
        driver = await async_playwright().start()
        self.addAsyncCleanup(driver.stop)
        self.browser = await async_launch(driver)
        self.addAsyncCleanup(self.browser.close)

    async def open_workspace(self, width):
        context = await self.browser.new_context(viewport={"width": width, "height": 720})
        self.addAsyncCleanup(context.close)
        await context.add_cookies([dict(name=WORKSPACE_COOKIE, value=self.cookie, domain="127.0.0.1",
                                        path="/workspace", secure=True, httpOnly=True)])
        async def local_only(route):
            url = route.request.url
            if not url.startswith(self.origin + "/"):
                self.outside.append(url)
                await route.abort()
                return
            path = urlsplit(url).path
            if path.startswith("/workspace/api/"):
                self.apis.append(path.removeprefix("/workspace/api/"))
            await route.continue_()
        await context.route("**/*", local_only)
        page = await context.new_page()
        page.on("pageerror", lambda error: self.errors.append(str(error)))
        page.set_default_timeout(4000)
        response = await page.goto(self.origin + "/workspace")
        self.assertEqual(response.status, 200)
        self.assertEqual(response.headers["content-security-policy"], PORTAL_CSP)
        await expect(page.locator("#bind-summary")).to_contain_text("已绑定")
        await page.get_by_role("tab", name="角色练度").click()
        return page

    async def assertFits(self, page):
        self.assertTrue(await page.evaluate(
            "() => document.documentElement.scrollWidth <= document.documentElement.clientWidth"
        ))
        if await page.locator("#roster-detail").evaluate("(d) => d.open"):
            self.assertTrue(await page.locator("#roster-detail").evaluate("(d) => d.scrollWidth <= d.clientWidth"))

    async def asyncTearDown(self):
        self.assertEqual(self.outside, [])
        self.assertEqual(self.errors, [])

    async def test_whole_list_search_paging_and_return_at_three_widths(self):
        for width in (320, 390, 1366):
            with self.subTest(width=width):
                self.apis.clear()
                self.cards.clear()
                p = await self.open_workspace(width)
                loc = p.locator
                self.assertEqual(self.apis, ["bootstrap"])
                await loc("#btn-load-roster").click()
                await expect(loc("#roster-count")).to_contain_text("共 85 名角色，匹配 85 名。第 1 / 6 页")
                await expect(loc("#roster-list li")).to_have_count(15)
                await expect(loc("#roster-list strong").first).to_have_text("演示角色001")
                await loc("#roster-next").click()
                await expect(loc("#roster-list strong").first).to_have_text("演示角色016")
                await loc("#roster-prev").click()
                await loc("#roster-last").click()
                await expect(loc("#roster-list li")).to_have_count(10)
                await expect(loc("#roster-count")).to_be_focused()
                await expect(loc("#roster-list strong").last).to_have_text("演示角色085")
                self.assertEqual(self.apis, ["bootstrap", "roster/load"])
                button = loc("#roster-list button").last
                await button.scroll_into_view_if_needed()
                y = await p.evaluate("scrollY")
                await button.click()
                await expect(loc("#roster-detail-name")).to_have_text("演示角色085")
                await expect(loc("#roster-detail-skills")).to_have_text("技能一 0 · 技能二 暂无 · 爆裂技能 7")
                self.assertEqual(self.cards, [])
                await self.assertFits(p)
                await loc("#roster-gear").click()
                await expect(loc("#roster-gear-output")).to_contain_text("C085 装备")
                await p.keyboard.press("Escape")
                await expect(button).to_be_focused()
                await expect(loc("#roster-next")).to_be_disabled()
                self.assertAlmostEqual(await p.evaluate("scrollY"), y, delta=2)
                await loc("#roster-query").fill("演示角色085")
                await expect(loc("#roster-list li")).to_have_count(1)
                await loc("#roster-query").fill(" ｃ０８５ ")
                await loc("#roster-burst").select_option("B1")
                await loc("#roster-list button").click()
                await expect(loc("#roster-detail-name")).to_have_text("演示角色085")
                await loc("#roster-close").click()
                await expect(loc("#roster-list button")).to_be_focused()
                self.assertEqual(await loc("#roster-query").input_value(), " ｃ０８５ ")
                self.assertEqual(await loc("#roster-burst").input_value(), "B1")
                await loc("#roster-burst").select_option("B2")
                await expect(loc("#roster-count")).to_contain_text("匹配 0 名")
                await expect(loc("#roster-pages")).to_be_hidden()
                await loc("#roster-query").fill("")
                await loc("#roster-burst").select_option("unknown")
                await expect(loc("#roster-count")).to_contain_text("匹配 28 名")
                await loc("#roster-burst").select_option("all")
                await expect(loc("#roster-count")).to_contain_text("匹配 14 名")
                self.assertEqual(self.cards, ["C085"])
                self.assertEqual(self.apis, ["bootstrap", "roster/load", "character/load"])
                await self.assertFits(p)
                await p.context.close()

    async def test_sizes_and_refresh_failure_recovery(self):
        p = await self.open_workspace(390)
        for n in (0, 1, 60, 61, 85):
            with self.subTest(n=n):
                self.items = rows(n)
                await p.locator("#btn-load-roster").click()
                await expect(p.locator("#roster-count")).to_contain_text(f"共 {n} 名角色")
                await expect(p.locator("#roster-list li")).to_have_count(min(n, 15))
                if n > 15:
                    await p.locator("#roster-last").click()
                    await expect(p.locator("#roster-list strong").last).to_have_text(f"演示角色{n:03}")
                else:
                    await expect(p.locator("#roster-pages")).to_be_hidden()
        self.roster_fails = True
        await p.locator("#btn-load-roster").click()
        await expect(p.locator("#roster-count")).to_contain_text("未能读取")
        await expect(p.locator("#roster-list li")).to_have_count(0)
        self.roster_fails = False
        await p.locator("#btn-load-roster").click()
        await expect(p.locator("#roster-count")).to_contain_text("共 85 名角色")
        self.assertEqual(self.cards, [])

    async def test_successful_refresh_keeps_filters_and_clamps_the_current_page(self):
        for width in (320, 390, 1366):
            with self.subTest(width=width):
                self.apis.clear()
                self.items = rows(127)
                p = await self.open_workspace(width)
                loc = p.locator
                await loc("#btn-load-roster").click()
                await expect(loc("#roster-count")).to_contain_text("第 1 / 9 页")
                await loc("#roster-query").fill("演示")
                await loc("#roster-burst").select_option("B1")
                await loc("#roster-last").click()
                await expect(loc("#roster-count")).to_contain_text("第 2 / 2 页")
                await expect(loc("#roster-list strong").last).to_have_text("演示角色127")
                self.roster_hold = asyncio.Event()
                async with p.expect_request("**/workspace/api/roster/load"):
                    await loc("#btn-load-roster").click()
                try:
                    await expect(loc("#roster-count")).to_contain_text("正在读取")
                    await expect(loc("#roster-list li")).to_have_count(0)
                finally:
                    self.roster_hold.set()
                    self.roster_hold = None
                await expect(loc("#roster-count")).to_contain_text("第 2 / 2 页")
                await expect(loc("#roster-list strong").last).to_have_text("演示角色127")
                self.assertEqual(await loc("#roster-query").input_value(), "演示")
                self.assertEqual(await loc("#roster-burst").input_value(), "B1")
                await self.assertFits(p)
                await p.context.close()

        p = await self.open_workspace(390)
        loc = p.locator
        await loc("#btn-load-roster").click()
        await loc("#roster-last").click()
        await expect(loc("#roster-count")).to_contain_text("第 9 / 9 页")
        self.items = rows(61)
        await loc("#btn-load-roster").click()
        await expect(loc("#roster-count")).to_contain_text("第 5 / 5 页")
        await expect(loc("#roster-list li")).to_have_count(1)
        await expect(loc("#roster-list strong")).to_have_text("演示角色061")
        await loc("#roster-list button").click()
        await expect(loc("#roster-detail-name")).to_have_text("演示角色061")
        await loc("#roster-close").click()
        await expect(loc("#roster-list button")).to_be_focused()

    async def test_empty_response_or_failed_refresh_resets_pager_and_keeps_no_old_rows(self):
        p = await self.open_workspace(390)
        loc = p.locator
        for empty in (False, True):
            with self.subTest(empty=empty):
                self.items = rows(85)
                self.roster_fails = False
                await loc("#btn-load-roster").click()
                await expect(loc("#roster-count")).to_contain_text("第 1 / 6 页")
                await loc("#roster-last").click()
                await expect(loc("#roster-list strong").last).to_have_text("演示角色085")

                self.items = []
                self.roster_fails = not empty
                await loc("#btn-load-roster").click()
                await expect(loc("#roster-count")).to_contain_text("共 0 名角色" if empty else "未能读取角色库")
                await expect(loc("#roster-list li")).to_have_count(0)
                await expect(loc("#roster-pages")).to_be_hidden()

        self.items = rows(61)
        await loc("#btn-load-roster").click()
        await expect(loc("#roster-count")).to_contain_text("第 1 / 5 页")
        self.assertEqual(self.apis, ["bootstrap"] + ["roster/load"] * 5)
        self.assertEqual(self.cards, [])

    async def test_late_gear_cannot_replace_next_character_or_restore_wrong_row(self):
        p = await self.open_workspace(320)
        self.items = rows(2)
        # Identical names but different codes ensure rows never send an ambiguous name.
        for char in self.items:
            char["name_zh_cn"] = "同名"
        await p.locator("#btn-load-roster").click()
        btns = p.locator("#roster-list button")
        await btns.first.click()
        self.block_first = asyncio.Event()
        async with p.expect_request("**/workspace/api/character/load"):
            await p.locator("#roster-gear").click()
        await p.locator("#roster-close").click()
        await btns.last.click()
        await p.locator("#roster-gear").click()
        await expect(p.locator("#roster-gear-output")).to_contain_text("C002 装备")
        async with p.expect_request_finished(lambda req: req.url.endswith("/character/load")):
            self.block_first.set()
        await expect(p.locator("#roster-gear-output")).to_contain_text("C002 装备")
        self.assertEqual(self.cards, ["C001", "C002"])
        await p.keyboard.press("Escape")
        await expect(btns.last).to_be_focused()

    async def test_unknown_metadata_and_long_name_without_equipment_key(self):
        for width in (320, 390, 1366):
            with self.subTest(width=width):
                self.items = [dict(name_code="", name_zh_cn="VeryLongName" * 15, burst="Future",
                                   grade=0, combat=0, skill1_level=0)]
                p = await self.open_workspace(width)
                await p.locator("#btn-load-roster").click()
                await p.locator("#roster-burst").select_option("unknown")
                await expect(p.locator("#roster-list li")).to_have_count(1)
                await self.assertFits(p)
                await p.locator("#roster-list button").click()
                await expect(p.locator("#roster-gear")).to_be_disabled()
                await expect(p.locator("#roster-detail-meta")).to_contain_text("战力 0 · 突破 0")
                await self.assertFits(p)
                await p.locator("#roster-close").click()
                self.assertEqual(self.cards, [])
                await p.context.close()

    async def test_keyboard_manual_lookup_ignores_result_of_edited_input(self):
        p = await self.open_workspace(320)
        q = p.locator("#char-card-q")
        self.block_first = asyncio.Event()
        await q.fill("First")
        async with p.expect_request("**/workspace/api/character/load"):
            await q.press("Enter")
        await q.fill("Second")
        await q.press("Enter")
        await expect(p.locator("#card-output")).to_contain_text("单卡 Second")
        async with p.expect_request_finished(lambda req: req.url.endswith("/character/load")):
            self.block_first.set()
        await expect(p.locator("#card-output")).to_contain_text("单卡 Second")
        self.assertEqual(self.cards, ["First", "Second"])
        self.assertNotIn("roster/load", self.apis)

    async def test_manual_card_and_profile_remain_lazy_independent(self):
        p = await self.open_workspace(390)
        await p.locator("#btn-load-card").click()
        await expect(p.locator("#card-output")).to_contain_text("请先填写")
        await p.locator("#char-card-q").fill("测试")
        await p.locator("#btn-load-card").click()
        await expect(p.locator("#card-output")).to_contain_text("单卡 测试")
        await p.get_by_role("tab", name="绑定与档案").click()
        await p.locator("#btn-load-profile").click()
        await expect(p.locator("#profile-output")).to_contain_text("演示档案")
        self.assertEqual(self.apis, ["bootstrap", "character/load", "profile/load"])
        self.assertEqual(self.profile_calls, 1)


if __name__ == "__main__":
    unittest.main()
