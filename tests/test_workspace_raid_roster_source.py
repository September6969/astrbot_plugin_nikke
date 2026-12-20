# SPDX-License-Identifier: GPL-3.0-or-later
"""通过实际工作台 HTTP 路由和隔离 SQLite 验证两种单突名单，不接真实账号。"""

from contextlib import asynccontextmanager

import pytest
from aiohttp.test_utils import TestClient, TestServer

from astrbot_plugin_nikke.core.storage import NikkeStore
from astrbot_plugin_nikke.features.solo_raid.plans import SoloRaidPlanStore
from astrbot_plugin_nikke.tests.test_portal_workspace import (
    SITE_ORIGIN, WORKSPACE_COOKIE, WORKSPACE_CSRF_HEADER, _make_workspace,
)


@asynccontextmanager
async def workspace(tmp_path, actor="1008611"):
    service, app, store, _, toolbox = _make_workspace(tmp_path)
    ticket = service.create_link(actor).rsplit("/", 1)[-1]
    async with TestClient(TestServer(app)) as client:
        async with client.post(
            "/workspace/api/claim", data={"token": ticket},
            headers={"Origin": SITE_ORIGIN, "Accept": "application/json"},
        ) as claim:
            assert claim.status == 200
            cookies = {WORKSPACE_COOKIE: claim.cookies[WORKSPACE_COOKIE].value}
        async with client.get("/workspace/api/bootstrap", cookies=cookies) as response:
            csrf = (await response.json())["csrf"]

        async def build(**payload):
            async with client.post(
                "/workspace/api/solo-raid/build", json=payload, cookies=cookies,
                headers={"Origin": SITE_ORIGIN, WORKSPACE_CSRF_HEADER: csrf},
            ) as response:
                return response.status, await response.json()

        async def saved_context():
            async with client.get("/workspace/api/solo-raid/context", cookies=cookies) as response:
                return (await response.json())["saved_plan"]

        yield build, saved_context, toolbox, store


@pytest.mark.asyncio
@pytest.mark.parametrize(("request_data", "source", "expected", "reads"), [
    ({"source": "account", "members": "手填甲:B1"}, "account", {"丽塔", "桑迪", "红莲"}, 1),
    ({"source": "manual", "members": "手填甲:B1"}, "manual", {"手填甲"}, 0),
    ({"members": "手填甲:B1"}, "manual", {"手填甲"}, 0),
    ({"members": "  "}, "account", {"丽塔", "桑迪", "红莲"}, 1),
    ({}, "account", {"丽塔", "桑迪", "红莲"}, 1),
])
async def test_build_and_saved_context_agree_after_reopening_db(tmp_path, request_data, source, expected, reads):
    async with workspace(tmp_path) as (build, saved_context, toolbox, _store):
        status, result = await build(**request_data, save=True)
        assert status == 200 and result["saved"] is True
        rows = [[m["name"] for m in t["members"]] for t in result["plan"]["teams"]]
        assert len(rows) == 5 and {name for row in rows for name in row} == expected
        assert result["source"] == source and toolbox.calls == reads
        # 换一个存储实例，核对真实落库：不把响应中的 saved 标记当作证据。
        reopened = SoloRaidPlanStore(NikkeStore(tmp_path / "data")).load("1008611")
        assert reopened.source == source
        assert [[m.name for m in t.members] for t in reopened.teams] == rows
        context = await saved_context()
        assert context["source"] == source and [t["members"] for t in context["teams"]] == rows


@pytest.mark.asyncio
@pytest.mark.parametrize(("request_data", "code"), [
    ({"source": "other", "members": "甲"}, "INVALID_ROSTER_SOURCE"),
    ({"source": None}, "INVALID_ROSTER_SOURCE"),
    ({"source": "manual", "members": ["甲"]}, "INVALID_MEMBERS"),
    ({"members": ["甲"]}, "INVALID_MEMBERS"),
    ({"source": "manual", "members": " , / "}, "MISSING_MEMBERS"),
    ({"source": "manual", "members": "甲,甲"}, "INVALID_MEMBERS"),
    ({"source": "manual"}, "MISSING_MEMBERS"),
])
async def test_invalid_source_or_manual_input_preserves_last_plan(tmp_path, request_data, code):
    async with workspace(tmp_path) as (build, saved_context, toolbox, _store):
        assert (await build(source="manual", members="原名单:B1", save=True))[0] == 200
        before = await saved_context()
        status, result = await build(**request_data, save=True)
        assert status == 400 and result["code"] == code
        assert toolbox.calls == 0 and await saved_context() == before


@pytest.mark.asyncio
async def test_manual_works_without_binding_but_account_never_falls_back(tmp_path):
    async with workspace(tmp_path, "未绑定的测试者") as (build, saved_context, toolbox, _store):
        status, result = await build(source="manual", members="甲", save=False)
        assert status == 200 and result["source"] == "manual" and result["saved"] is False
        status, result = await build(source="account", members="残留名单", save=True)
        assert status == 400 and result["code"] == "NOT_BOUND"
        assert await saved_context() is None and toolbox.calls == 0


@pytest.mark.asyncio
async def test_empty_account_roster_and_non_boolean_save_do_not_write(tmp_path):
    async with workspace(tmp_path) as (build, saved_context, toolbox, _store):
        async def empty_account(_account):
            return []
        toolbox.roster_loader = empty_account
        status, result = await build(source="account", members="残留名单", save=True)
        assert status == 422 and result["code"] == "ROSTER_EMPTY"
        status, result = await build(source="manual", members="甲", save="false")
        assert status == 400 and result["code"] == "INVALID_SAVE"
        assert await saved_context() is None


@pytest.mark.asyncio
async def test_legacy_plan_has_no_inferred_source(tmp_path):
    async with workspace(tmp_path) as (build, saved_context, _toolbox, store):
        assert (await build(source="manual", members="甲", save=True))[0] == 200
        key = SoloRaidPlanStore.KEY_PREFIX + "1008611"
        old = store.get_setting(key)
        old.pop("source")
        store.set_setting(key, old)
        context = await saved_context()
        assert context["source"] is None and len(context["teams"]) == 5


@pytest.mark.asyncio
async def test_phone_buttons_reach_backend_and_save_the_selected_pool(tmp_path):
    """浏览器进工作台：先保存手工池，再保留输入框内容点账号池，核对实际回读。"""
    from portal_browser_runtime import async_launch, unavailable
    try:
        from playwright.async_api import async_playwright, expect
    except ImportError:
        unavailable("Missing optional Playwright")

    service, app, _, _, toolbox = _make_workspace(tmp_path)
    async with TestServer(app, host="127.0.0.1") as server, async_playwright() as driver:
        origin = service.site_origin = str(server.make_url("/")).rstrip("/")
        browser = await async_launch(driver)
        try:
            page = await browser.new_page(viewport={"width": 390, "height": 844})
            outside, errors = [], []
            async def only_local(route):
                if not route.request.url.startswith(origin + "/"):
                    outside.append(route.request.url)
                    return await route.abort()
                await route.continue_()
            await page.route("**/*", only_local)
            page.on("pageerror", lambda err: errors.append(str(err)))
            await page.goto(service.create_link("1008611"))
            await page.get_by_role("button", name="进入个人工作台").click()
            await page.get_by_role("tab", name="单人突袭五队").click()
            await page.locator("#sr-manual-pool").fill("手填甲:B1")
            await page.locator("#sr-save-plan").check()
            await page.locator("#btn-sr-manual").click()
            output = page.locator("#sr-output")
            await expect(output).to_contain_text("工作台手工角色池")
            await expect(page.locator("#sr-teams")).to_contain_text("手填甲")
            assert toolbox.solo_plans.load("1008611").source == "manual" and toolbox.calls == 0
            await page.locator("#btn-sr-account").click()
            await expect(output).to_contain_text("已绑定账号角色库")
            await expect(page.locator("#sr-teams")).to_contain_text("丽塔")
            await expect(page.locator("#sr-teams")).not_to_contain_text("手填甲")
            await expect(page.locator("#sr-manual-pool")).to_have_value("手填甲:B1")
            saved = toolbox.solo_plans.load("1008611")
            assert saved.source == "account" and toolbox.calls == 1
            assert {m.name for team in saved.teams for m in team.members} == {"丽塔", "桑迪", "红莲"}
            assert not outside and not errors
        finally:
            await browser.close()
