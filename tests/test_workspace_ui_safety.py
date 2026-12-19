# SPDX-License-Identifier: GPL-3.0-or-later
"""Use the actual workspace templates in Chromium; route every request to local fixtures."""
from __future__ import annotations

import unittest
from collections import defaultdict, deque
from pathlib import Path
from urllib.parse import parse_qs, urlsplit

from portal_browser_runtime import launch, unavailable

try:
    from playwright.sync_api import expect, sync_playwright
except ImportError:
    unavailable("Missing optional Playwright")

STATIC = Path(__file__).resolve().parents[1] / "templates" / "workspace_web"
ORIGIN = "http://workbench.invalid"
HOLD = object()
TOKEN_A = 'a' * 43
TOKEN_B = 'b' * 43


class WorkspaceBrowserSafety(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.driver = sync_playwright().start()
        cls.addClassCleanup(cls.driver.stop)
        cls.browser = launch(cls.driver)
        cls.addClassCleanup(cls.browser.close)

    def setUp(self):
        self.context = self.browser.new_context(service_workers="block", viewport={"width": 390, "height": 800})
        self.addCleanup(self.context.close)
        self.page = self.context.new_page()
        self.page.set_default_timeout(4500)
        self.requests = defaultdict(list)
        self.responses = defaultdict(deque)
        self.held = {}
        self.expired = False
        self.unexpected, self.errors = [], []
        self.page.on("pageerror", lambda exc: self.errors.append(str(exc)))
        self.context.route("**/*", self.route)

    def tearDown(self):
        self.assertEqual(self.unexpected, [])
        self.assertEqual(self.errors, [])

    def route(self, route):
        url = urlsplit(route.request.url)
        path = url.path
        if url.netloc != "workbench.invalid":
            self.unexpected.append(path)
            return route.abort()
        if path == "/workspace":
            if self.expired:
                return route.fulfill(status=401, content_type="text/html; charset=utf-8",
                                     body="<main><h1>工作台会话已过期</h1><p>请回 QQ 私聊获取新链接。</p></main>")
            return route.fulfill(path=STATIC / "index.html", content_type="text/html; charset=utf-8")
        if path.startswith("/workspace/static/") and path.rsplit("/", 1)[1] in {"workspace.js", "workspace.css", "roster.js"}:
            name = path.rsplit("/", 1)[1]
            return route.fulfill(path=STATIC / name, content_type="text/css" if name.endswith("css") else "application/javascript")
        if not path.startswith("/workspace/api/"):
            self.unexpected.append(path)
            return route.abort()
        api = path.removeprefix("/workspace/api/")
        self.requests[api].append(parse_qs(url.query) if url.query else route.request.post_data_json)
        if api == "bootstrap" and not self.responses[api]:
            return route.fulfill(json={"ok": True, "csrf": "test", "actor_label": "样例", "share_target": {"available": True, "label": "测试"},
                                       "binding": {"bound": True, "nickname": "样例", "push_enabled": False}})
        if api == "solo-raid/context":
            return route.fulfill(json={"ok": True})
        if not self.responses[api]:
            self.unexpected.append(api)
            return route.abort()
        answer = self.responses[api].popleft()
        if answer is HOLD:
            self.held[api] = route
            return
        if answer == "timeout":
            return route.abort("timedout")
        status, data = answer
        return route.fulfill(status=status, json=data)

    def start(self):
        self.page.goto(ORIGIN + "/workspace")
        expect(self.loc("#session-meta")).to_contain_text("样例")
        self.assertEqual(list(self.requests), ["bootstrap"])

    def loc(self, query):
        return self.page.locator(query)

    def click(self, query):
        self.loc(query).click()

    def tab(self, tab):
        self.click(f"[data-tab={tab}]")

    def answer(self, api, data, status=200):
        self.responses[api].append((status, data))

    def await_hold(self, api):
        # A browser-side microtask/protocol turn pumps Playwright's route callbacks.
        for _ in range(100):
            if api in self.held:
                return self.held.pop(api)
            self.page.evaluate("new Promise(resolve => requestAnimationFrame(resolve))")
        self.fail(f"request did not reach mocked route: {api}")

    def profile(self, name="模拟档案"):
        self.answer("profile/load", {"ok": True, "profile": {"commander_name": name}})
        self.click("#btn-load-profile")
        expect(self.loc("#btn-share-profile")).to_be_enabled()

    def test_clear_cancel_escape_focus_and_double_confirm(self):
        self.start()
        self.tab("settings")
        for width in (320, 390, 1366):
            with self.subTest(width=width):
                self.page.set_viewport_size({"width": width, "height": 800})
                self.click("#btn-clear-growth")
                expect(self.loc("#clear-growth-dialog")).to_be_visible()
                expect(self.loc("#clear-growth-dialog")).to_contain_text("所有游戏身份")
                expect(self.loc("#clear-growth-dialog")).to_contain_text("不可撤销")
                expect(self.loc("#btn-clear-cancel")).to_be_focused()
                box = self.loc("#clear-growth-dialog").bounding_box()
                for button in ["#btn-clear-cancel", "#btn-clear-confirm"]:
                    self.assertGreaterEqual(self.loc(button).bounding_box()["height"], 44)
                self.assertGreaterEqual(box["x"], 0)
                self.assertLessEqual(box["x"] + box["width"], width + 1)
                self.page.keyboard.press("Escape")
                expect(self.loc("#clear-growth-dialog")).not_to_be_visible()
                self.click("#btn-clear-growth")
                self.click("#btn-clear-cancel")
                self.assertEqual(self.requests["settings"], [])
        self.responses["settings"].append(HOLD)
        self.click("#btn-clear-growth")
        self.loc("#btn-clear-confirm").evaluate("(b) => { b.click(); b.dispatchEvent(new Event('click')); }")
        pending = self.await_hold("settings")
        expect(self.loc("#btn-clear-growth")).to_be_disabled()
        self.assertEqual(self.requests["settings"], [{"action": "clear_growth", "confirm_all": True}])
        pending.fulfill(status=500, json={"ok": False, "message": "角色历史未全部确认清空"})
        expect(self.loc("#clear-growth-status")).to_contain_text("不会自动重试")
        expect(self.loc("#btn-clear-growth")).to_be_enabled()
        self.assertEqual(len(self.requests["settings"]), 1)

    def test_settings_only_committed_response_changes_last_known_value(self):
        self.start()
        self.tab("settings")
        for reply, status in [({"ok": True, "updated": False}, 200), ({"ok": False, "message": "未保存：无绑定"}, 409)]:
            self.answer("settings", reply, status)
            self.click("#btn-toggle-push-on")
            expect(self.loc("#settings-output")).to_contain_text("未保存")
            expect(self.loc("#push-current")).to_contain_text("关闭")
        self.responses["settings"].append("timeout")
        self.click("#btn-toggle-push-on")
        expect(self.loc("#settings-output")).to_contain_text("未确认")
        expect(self.loc("#btn-check-binding")).to_be_visible()
        expect(self.loc("#push-current")).to_contain_text("关闭")
        for enabled, label in [(True, "开启"), (False, "关闭")]:
            self.responses["settings"].append(HOLD)
            selector = "#btn-toggle-push-" + ("on" if enabled else "off")
            self.loc(selector).evaluate("(b) => { b.click(); b.dispatchEvent(new Event('click')); }")
            pending = self.await_hold("settings")
            expect(self.loc("#btn-toggle-push-on")).to_be_disabled()
            expect(self.loc("#btn-toggle-push-off")).to_be_disabled()
            pending.fulfill(json={"ok": True, "updated": True, "push_enabled": enabled})
            expect(self.loc("#settings-output")).to_contain_text("已保存")
            expect(self.loc("#push-current")).to_contain_text(label)
            expect(self.loc("#bind-summary")).to_contain_text("每日汇总：" + label)
        self.assertEqual([p["enabled"] for p in self.requests["settings"]], [True, True, True, True, False])

    def test_refresh_disables_all_four_shares_while_loading_and_after_error(self):
        self.start()
        for tab, api, load, share, output, wire in [
            ("binding", "profile/load", "btn-load-profile", "btn-share-profile", "profile-output", "profile"),
            ("solo-raid", "solo-raid/build", "btn-sr-manual", "btn-sr-share", "sr-output", "solo_raid"),
            ("arena", "arena/analyze", "btn-arena-analyze", "btn-arena-share", "arena-output", "arena"),
            ("tools", "tools/sync", "btn-ws-sync", "btn-ws-sync-share", "ws-sync-output", "custom"),
        ]:
            with self.subTest(view=tab):
                self.tab(tab)
                self.answer(api, {"ok": True, "text": "先前结果", "profile": {"commander_name": "模拟"}})
                self.click("#" + load)
                expect(self.loc("#" + share)).to_be_enabled()
                self.answer("share/preview", {"confirm_token": "mock", "target_label": "测试", "preview_text": "模拟"})
                self.click("#" + share)
                expect(self.loc("#share-dialog")).to_be_visible()
                self.assertEqual(self.requests["share/preview"][-1]["kind"], wire)
                self.click("#btn-share-cancel")
                self.responses[api].append(HOLD)
                self.click("#" + load)
                pending = self.await_hold(api)
                expect(self.loc("#" + share)).to_be_disabled()
                pending.fulfill(status=503, json={"ok": False, "message": "模拟失败"})
                expect(self.loc("#" + output)).to_contain_text("模拟失败")
                expect(self.loc("#" + share)).to_be_disabled()
        self.assertEqual(self.requests["share/confirm"], [])

    def test_late_success_or_preview_cannot_resurrect_an_old_result(self):
        self.start()
        self.responses["profile/load"].append(HOLD)
        self.click("#btn-load-profile")
        slower = self.await_hold("profile/load")
        self.answer("profile/load", {"ok": False, "message": "最新查询失败"}, 503)
        self.click("#btn-load-profile")
        expect(self.loc("#profile-output")).to_contain_text("最新查询失败")
        with self.page.expect_response(lambda resp: resp.url.endswith("profile/load") and resp.status == 200):
            slower.fulfill(json={"ok": True, "profile": {"commander_name": "过期档案"}})
        self.page.evaluate("new Promise(resolve => requestAnimationFrame(resolve))")
        expect(self.loc("#profile-output")).to_contain_text("最新查询失败")
        expect(self.loc("#btn-share-profile")).to_be_disabled()
        self.profile()
        self.responses["share/preview"].append(HOLD)
        self.click("#btn-share-profile")
        old_preview = self.await_hold("share/preview")
        self.profile("最新档案")
        with self.page.expect_response(lambda resp: resp.url.endswith("share/preview")):
            old_preview.fulfill(json={"confirm_token": "expired", "target_label": "旧目标", "preview_text": "过期档案"})
        self.page.evaluate("new Promise(resolve => requestAnimationFrame(resolve))")
        expect(self.loc("#share-dialog")).not_to_be_visible()
        expect(self.loc("#share-preview-box")).to_be_empty()
        self.assertEqual(self.requests["share/confirm"], [])

    def test_expired_session_discards_previous_data_and_opens_existing_recovery_page(self):
        self.start()
        self.profile("本次会话的测试资料")
        self.tab("settings")
        self.expired = True
        self.answer("settings", {"ok": False, "code": "UNAUTHORIZED", "message": "会话已过期"}, 401)
        self.click("#btn-toggle-push-on")
        expect(self.loc("h1")).to_contain_text("会话已过期")
        expect(self.loc("#btn-share-profile")).to_have_count(0)
        expect(self.loc("body")).not_to_contain_text("本次会话的测试资料")
        self.assertEqual(len(self.requests["settings"]), 1)
        self.assertEqual(self.requests["share/confirm"], [])

    def test_older_binding_recheck_cannot_overwrite_a_newer_successful_setting(self):
        self.start()
        self.tab("settings")
        self.answer("settings", {"ok": True, "updated": False})
        self.click("#btn-toggle-push-on")
        expect(self.loc("#btn-check-binding")).to_be_visible()
        self.responses["bootstrap"].append(HOLD)
        self.click("#btn-check-binding")
        pending = self.await_hold("bootstrap")
        self.tab("settings")
        self.answer("settings", {"ok": True, "updated": True, "push_enabled": True})
        self.click("#btn-toggle-push-on")
        expect(self.loc("#push-current")).to_contain_text("开启")
        with self.page.expect_response(lambda r: r.url.endswith("/bootstrap")):
            pending.fulfill(json={"csrf": "test", "actor_label": "样例", "share_target": {"available": True},
                                  "binding": {"bound": True, "nickname": "样例", "push_enabled": False}})
        self.page.evaluate("new Promise(resolve => requestAnimationFrame(resolve))")
        expect(self.loc("#push-current")).to_contain_text("开启")
        expect(self.loc("#bind-summary")).to_contain_text("每日汇总：开启")

    def test_missing_destination_never_starts_preview(self):
        self.answer("bootstrap", {"csrf": "test", "actor_label": "样例", "share_target": {"available": False},
                                  "binding": {"bound": True, "nickname": "样例", "push_enabled": True}})
        self.start()
        self.answer("profile/load", {"ok": True, "profile": {"commander_name": "没有投递目标"}})
        self.click("#btn-load-profile")
        expect(self.loc("#profile-output")).to_contain_text("没有投递目标")
        expect(self.loc("#btn-share-profile")).to_be_disabled()
        self.loc("#btn-share-profile").dispatch_event("click")
        self.assertEqual(self.requests["share/preview"], [])

    def test_known_nonsends_are_not_mislabeled_unknown_or_reported_as_sent(self):
        self.start()
        self.profile()
        for status, failure in [
            (503, {"ok": False, "code": "SENDER_UNAVAILABLE", "message": "宿主 QQ 发送通道尚未连接"}),
            (200, {"ok": True, "deduplicated": True, "delivery_status": "failed", "target_label": "测试"}),
        ]:
            with self.subTest(status=status):
                self.answer("share/preview", {"confirm_token": "mock", "target_label": "测试目标", "preview_text": "预览"})
                self.click("#btn-share-profile")
                self.answer("share/confirm", failure, status)
                self.click("#btn-share-confirm")
                expect(self.loc("#share-confirm-status")).to_contain_text("未发送")
                expect(self.loc("#btn-share-confirm")).to_be_disabled()
                self.click("#btn-share-cancel")
                expect(self.loc("#btn-share-profile")).to_be_enabled()
        self.assertEqual(len(self.requests["share/confirm"]), 2)
        self.assertNotEqual(*[body["idempotency_key"] for body in self.requests["share/confirm"]])

    def new_bind_link(self, token=TOKEN_A, expires=600, url=None):
        self.answer("bind/start", {"ok": True, "token": token, "expires_in": expires,
                                  "bind_url": url or f"{ORIGIN}/bind/{token}", "download_url": ORIGIN + "/download"})
        self.click("#btn-start-bind")

    def bound_result(self, nickname, **extra):
        return {"ok": True, "status": "success", "binding": {
            "bound": True, "nickname": nickname, "cookie_valid": True, **extra}}

    def test_bind_status_is_manual_and_only_completed_status_updates_summary(self):
        self.answer("bootstrap", {"csrf": "test", "actor_label": "样例", "share_target": {"available": False},
                                  "binding": {"bound": False}})
        self.start()
        check = self.loc("#btn-bind-status")
        expect(check).to_be_hidden()
        check.dispatch_event("click")
        self.assertEqual(self.requests["bind/status"], [])
        self.new_bind_link()
        expect(check).to_be_visible()
        expect(self.loc("#bind-link")).to_have_attribute("href", ORIGIN + "/bind/" + TOKEN_A)
        self.tab("settings")
        self.tab("binding")
        self.assertEqual(self.requests["bind/status"], [])
        self.responses["bind/status"].append(HOLD)
        check.evaluate("(b) => { b.click(); b.dispatchEvent(new Event('click')); }")
        held = self.await_hold("bind/status")
        expect(check).to_be_disabled()
        held.fulfill(json={"ok": True, "status": "pending", "binding": {"bound": True, "nickname": "不应应用"}})
        expect(self.loc("#bind-poll-status")).to_contain_text("尚未完成")
        expect(self.loc("#bind-summary")).to_contain_text("尚未绑定")
        self.answer("bind/status", {"ok": True, "status": "failed", "error": "测试校验失败"})
        check.click()
        expect(self.loc("#bind-poll-status")).to_contain_text("测试校验失败")
        expect(check).to_be_enabled()
        self.answer("bind/status", self.bound_result("新档案", masked_uid="***8888", push_enabled=True))
        check.click()
        expect(self.loc("#bind-summary")).to_contain_text("新档案")
        expect(self.loc("#bind-summary")).to_contain_text("***8888")
        expect(self.loc("#bind-poll-status")).to_contain_text("绑定已完成")
        expect(self.loc("#bind-link")).to_be_hidden()
        expect(check).to_be_hidden()
        self.assertEqual(self.requests["bind/status"], [{"token": [TOKEN_A]}] * 3)
        self.assertEqual(len(self.requests["bootstrap"]), 1)
        self.assertEqual(self.requests["profile/load"], [])
        self.assertEqual(self.requests["roster/load"], [])

    def test_refresh_retires_old_bind_token_and_ignores_late_success(self):
        self.start()
        self.new_bind_link()
        check = self.loc("#btn-bind-status")
        self.responses["bind/status"].append(HOLD)
        check.click()
        old = self.await_hold("bind/status")
        self.responses["bind/start"].append(HOLD)
        self.click("#btn-start-bind")
        replacement = self.await_hold("bind/start")
        expect(check).to_be_hidden()
        expect(self.loc("#bind-link")).to_be_hidden()
        old.fulfill(json=self.bound_result("过期绑定"))
        replacement.fulfill(json={"ok": True, "token": TOKEN_B, "expires_in": 600,
                                  "bind_url": f"{ORIGIN}/bind/{TOKEN_B}", "download_url": ORIGIN + "/download"})
        expect(self.loc("#bind-link")).to_have_attribute("href", ORIGIN + "/bind/" + TOKEN_B)
        expect(self.loc("#bind-summary")).not_to_contain_text("过期绑定")
        self.answer("bind/status", {"ok": False, "code": "BIND_SESSION_MISSING", "message": "未找到该绑定会话"}, 404)
        check.click()
        expect(self.loc("#bind-poll-status")).to_contain_text("失效")
        expect(check).to_be_hidden()
        check.dispatch_event("click")
        self.assertEqual(self.requests["bind/status"], [{"token": [TOKEN_A]}, {"token": [TOKEN_B]}])

    def test_bind_expiry_does_not_query_or_accept_late_status(self):
        self.page.clock.install()
        self.start()
        self.new_bind_link(expires=4)
        check = self.loc("#btn-bind-status")
        self.responses["bind/status"].append(HOLD)
        check.click()
        held = self.await_hold("bind/status")
        self.page.clock.fast_forward(6000)
        expect(self.loc("#bind-poll-status")).to_contain_text("已过期")
        expect(check).to_be_hidden()
        held.fulfill(json=self.bound_result("迟到"))
        check.dispatch_event("click")
        expect(self.loc("#bind-summary")).not_to_contain_text("迟到")
        self.assertEqual(self.requests["bind/status"], [{"token": [TOKEN_A]}])

    def test_binding_start_does_not_use_mismatched_links_and_can_retry(self):
        self.start()
        self.new_bind_link(url=f"{ORIGIN}/bind/{TOKEN_B}")
        expect(self.loc("#bind-poll-status")).to_contain_text("有效的绑定链接")
        expect(self.loc("#btn-bind-status")).to_be_hidden()
        self.responses["bind/start"].append("timeout")
        self.click("#btn-start-bind")
        expect(self.loc("#bind-poll-status")).to_contain_text("请重试")
        self.assertEqual(self.requests["bind/status"], [])
        self.new_bind_link(TOKEN_B)
        expect(self.loc("#btn-bind-status")).to_be_enabled()

    def test_completed_rebind_clears_older_profile_and_blocks_its_late_response(self):
        self.start()
        self.profile("旧绑定私有档案")
        self.new_bind_link()
        self.answer("bind/status", self.bound_result("新账号"))
        self.click("#btn-bind-status")
        expect(self.loc("#bind-poll-status")).to_contain_text("绑定已完成")
        expect(self.loc("#profile-output")).not_to_contain_text("旧绑定私有档案")
        expect(self.loc("#btn-share-profile")).to_be_disabled()
        self.responses["profile/load"].append(HOLD)
        self.click("#btn-load-profile")
        prior = self.await_hold("profile/load")
        self.new_bind_link(TOKEN_B)
        self.answer("bind/status", self.bound_result("第三次绑定"))
        self.click("#btn-bind-status")
        expect(self.loc("#bind-summary")).to_contain_text("第三次绑定")
        prior.fulfill(json={"ok": True, "profile": {"commander_name": "迟到的旧账号档案"}})
        self.page.evaluate("new Promise(resolve => requestAnimationFrame(resolve))")
        expect(self.loc("#profile-output")).not_to_contain_text("迟到的旧账号档案")
        expect(self.loc("#btn-share-profile")).to_be_disabled()
        self.assertEqual(len(self.requests["profile/load"]), 2)
        self.assertEqual(self.requests["share/preview"], [])

    def test_status_result_preserves_newer_persisted_push_setting(self):
        self.start()
        self.new_bind_link()
        self.responses["bind/status"].append(HOLD)
        self.click("#btn-bind-status")
        status = self.await_hold("bind/status")
        self.tab("settings")
        self.answer("settings", {"ok": True, "updated": True, "push_enabled": True})
        self.click("#btn-toggle-push-on")
        expect(self.loc("#push-current")).to_contain_text("开启")
        status.fulfill(json=self.bound_result("新摘要", push_enabled=False, cookie_valid=False))
        self.tab("binding")
        expect(self.loc("#bind-summary")).to_contain_text("新摘要")
        expect(self.loc("#bind-summary")).to_contain_text("每日汇总：开启")
        expect(self.loc("#bind-poll-status")).to_contain_text("凭据不可用")

    def test_structured_five_team_display_keeps_raw_output_and_missing_values(self):
        self.start()
        self.tab("solo-raid")
        members = [{"name": name, "burst": burst} for name, burst in [
            ("先行者", "Step1"), ("全阶角色", "AllStep"), ("测试输出", "Step3"),
            ("<em>文本角色</em>", ""), ("很长的名称" * 20, "Step2"),
        ]]
        self.answer("solo-raid/build", {"ok": True, "version_ok": False, "saved": False,
                    "text": "服务端原文，不参与页面估算", "plan": {"damage_total": None, "issues": ["第 2 队仍缺 3 人"],
                        "teams": [{"index": 2, "members": members[:2], "chain_ok": False,
                                   "issues": ["缺少 B3 定位"], "damage": 987654},
                                  {"index": 1, "members": members, "chain_ok": True, "damage": None},
                                  {"index": 5, "members": [], "chain_ok": False, "issues": ["队伍为空"]}]}})
        self.click("#btn-sr-manual")
        expect(self.loc("#sr-plan")).to_be_visible()
        expect(self.loc("#sr-teams > details")).to_have_count(5)
        expect(self.loc("#sr-team-1 summary")).to_contain_text("5/5 人")
        expect(self.loc("#sr-team-2")).to_have_attribute("open", "")
        expect(self.loc("#sr-team-2")).to_contain_text("缺少 B3 定位")
        expect(self.loc("#sr-team-2 .sr-empty")).to_have_count(3)
        expect(self.loc("#sr-team-2 .sr-damage")).to_contain_text("未核验")
        expect(self.loc("#sr-team-2")).not_to_contain_text("987,654")
        expect(self.loc("#sr-team-3")).to_contain_text("队伍资料未返回")
        expect(self.loc("#sr-team-5 .sr-empty")).to_have_count(5)
        expect(self.loc("#sr-issues")).to_contain_text("第 2 队仍缺 3 人")
        expect(self.loc("#sr-plan-meta")).to_contain_text("未保存")
        expect(self.loc("#sr-plan-meta")).to_contain_text("未知")
        expect(self.loc("#sr-team-1 .sr-damage")).to_contain_text("未知")
        expect(self.loc("#sr-team-1 em")).to_have_count(0)
        expect(self.loc("#sr-team-1")).to_contain_text("<em>文本角色</em>")
        expect(self.loc("#sr-team-1")).to_contain_text("全阶")
        self.loc("#sr-team-1 summary").focus()
        self.page.keyboard.press("Enter")
        expect(self.loc("#sr-team-1")).to_have_attribute("open", "")
        for width in (320, 390, 1366):
            with self.subTest(width=width):
                self.page.set_viewport_size({"width": width, "height": 800})
                self.assertLessEqual(self.page.evaluate("document.documentElement.scrollWidth"), width + 1)
                notes, teams = [self.loc(i).bounding_box() for i in ("#sr-notes", "#sr-teams")]
                if width < 760:
                    self.assertLessEqual(notes["y"] + notes["height"], teams["y"] + 1)
                else:
                    self.assertLessEqual(teams["x"] + teams["width"], notes["x"] + 1)
        self.click("#sr-text > summary")
        expect(self.loc("#sr-output")).to_be_visible()
        expect(self.loc("#sr-output")).to_have_text("服务端原文，不参与页面估算")
        self.assertEqual(self.requests["solo-raid/build"], [
            {"source": "manual", "members": "", "boss_element": "", "save": False}])
        self.assertEqual(self.requests["share/preview"], [])
        self.assertEqual(self.requests["share/confirm"], [])

    def test_account_team_button_does_not_submit_the_previous_manual_pool(self):
        self.start()
        self.tab("solo-raid")
        pool = "丽塔:B1,桑迪:B2,红莲:B3"
        self.loc("#sr-manual-pool").fill(pool)
        self.loc("#sr-boss-element").select_option("Iron")

        self.answer("solo-raid/build", {"ok": True, "text": "手工五队"})
        self.click("#btn-sr-manual")
        expect(self.loc("#sr-output")).to_have_text("手工五队")

        self.loc("#sr-save-plan").check()
        self.answer("solo-raid/build", {"ok": True, "text": "账号五队", "saved": True})
        self.click("#btn-sr-account")
        expect(self.loc("#sr-output")).to_have_text("账号五队")
        expect(self.loc("#sr-manual-pool")).to_have_value(pool)
        self.assertEqual(self.requests["solo-raid/build"], [
            {"source": "manual", "members": pool, "boss_element": "Iron", "save": False},
            {"source": "account", "members": "", "boss_element": "Iron", "save": True},
        ])
        self.assertEqual(self.requests["share/preview"], [])
        self.assertEqual(self.requests["share/confirm"], [])

    def test_five_team_rebuild_clears_old_details_and_falls_back_to_text(self):
        self.start()
        self.tab("solo-raid")
        self.answer("solo-raid/build", {"ok": True, "version_ok": True, "saved": True, "text": "版本一",
                    "plan": {"damage_total": 0, "damage_model_label": "测试模型",
                             "teams": [{"index": 1, "members": [{"name": "版本一成员"}], "damage": 0}]}})
        self.click("#btn-sr-manual")
        expect(self.loc("#sr-team-1")).to_contain_text("版本一成员")
        expect(self.loc("#sr-team-1 .sr-damage")).to_contain_text("0（模型参考）")
        expect(self.loc("#sr-plan-meta")).to_contain_text("已保存")
        self.responses["solo-raid/build"].append(HOLD)
        self.click("#btn-sr-manual")
        old = self.await_hold("solo-raid/build")
        expect(self.loc("#sr-plan")).to_be_hidden()
        expect(self.loc("#sr-teams")).to_be_empty()
        expect(self.loc("#btn-sr-share")).to_be_disabled()
        self.answer("solo-raid/build", {"ok": False, "message": "本次编组失败"}, 503)
        self.click("#btn-sr-manual")
        expect(self.loc("#sr-output")).to_be_visible()
        expect(self.loc("#sr-output")).to_have_text("本次编组失败")
        old.fulfill(json={"ok": True, "text": "迟到的旧队", "plan": {"teams": [{"index": 1}]}})
        self.page.evaluate("new Promise(resolve => requestAnimationFrame(resolve))")
        expect(self.loc("#sr-plan")).to_be_hidden()
        expect(self.loc("#sr-output")).to_have_text("本次编组失败")
        self.answer("solo-raid/build", {"ok": True, "text": "仅文本旧版回包", "plan": {"teams": [{"index": 8}]}})
        self.click("#btn-sr-manual")
        expect(self.loc("#sr-plan")).to_be_hidden()
        expect(self.loc("#sr-output")).to_be_visible()
        expect(self.loc("#sr-output")).to_have_text("仅文本旧版回包")
        expect(self.loc("#btn-sr-share")).to_be_enabled()

    def test_narrow_layout_can_jump_to_specific_team_with_keyboard(self):
        self.page.set_viewport_size({"width": 320, "height": 760})
        self.start()
        self.tab("solo-raid")
        self.answer("solo-raid/build", {"ok": True, "text": "问题汇总",
                    "plan": {"teams": [{"index": 1, "members": [], "issues": ["没角色"]},
                                      {"index": 5, "members": [{"name": "保留原编号"}], "issues": ["缺四位"]}]}})
        self.click("#btn-sr-manual")
        expect(self.loc("#sr-team-1")).to_have_attribute("open", "")
        self.loc("#sr-jumps").get_by_role("link", name="第 5 队").focus()
        self.page.keyboard.press("Enter")
        expect(self.loc("#sr-team-5")).to_have_attribute("open", "")
        expect(self.loc("#sr-team-5 > summary")).to_be_focused()
        self.assertEqual(len(self.requests["solo-raid/build"]), 1)

    def test_rebind_invalidates_earlier_account_teams_but_keeps_manual_team(self):
        self.start()
        self.tab("solo-raid")
        self.answer("solo-raid/build", {"ok": True, "text": "旧账号五队",
                    "plan": {"teams": [{"index": 1, "members": [{"name": "旧队员"}]}]}})
        self.click("#btn-sr-account")
        expect(self.loc("#sr-team-1")).to_contain_text("旧队员")
        self.tab("binding")
        self.new_bind_link()
        self.answer("bind/status", self.bound_result("新绑定"))
        self.click("#btn-bind-status")
        expect(self.loc("#bind-summary")).to_contain_text("新绑定")
        self.tab("solo-raid")
        expect(self.loc("#sr-plan")).to_be_hidden()
        expect(self.loc("#sr-output")).to_contain_text("请重新编组")
        expect(self.loc("#btn-sr-share")).to_be_disabled()
        self.answer("solo-raid/build", {"ok": True, "text": "手工五队",
                    "plan": {"teams": [{"index": 1, "members": [{"name": "不关联账号的角色"}]}]}})
        self.click("#btn-sr-manual")
        expect(self.loc("#sr-team-1")).to_contain_text("不关联账号的角色")
        self.tab("binding")
        self.new_bind_link(TOKEN_B)
        self.answer("bind/status", self.bound_result("再绑定"))
        self.click("#btn-bind-status")
        expect(self.loc("#bind-summary")).to_contain_text("再绑定")
        self.tab("solo-raid")
        expect(self.loc("#sr-team-1")).to_contain_text("不关联账号的角色")
        expect(self.loc("#btn-sr-share")).to_be_enabled()
        self.assertEqual(len(self.requests["solo-raid/build"]), 2)

    def test_double_submit_consumes_one_token_unknown_blocks_another_preview(self):
        self.start()
        self.profile()
        self.answer("share/preview", {"confirm_token": "test-token", "target_label": "测试目标", "preview_text": "预览"})
        self.click("#btn-share-profile")
        expect(self.loc("#btn-share-cancel")).to_be_focused()
        self.responses["share/confirm"].append(HOLD)
        self.loc("#btn-share-confirm").evaluate("(b) => { b.click(); b.dispatchEvent(new Event('click')); }")
        held = self.await_hold("share/confirm")
        expect(self.loc("#btn-share-confirm")).to_be_disabled()
        self.assertEqual(len(self.requests["share/confirm"]), 1)
        body = self.requests["share/confirm"][0]
        self.assertEqual(body["confirm_token"], "test-token")
        self.assertTrue(body["idempotency_key"])
        held.fulfill(status=504, json={"ok": False, "delivery_status": "unknown", "message": "超时"})
        expect(self.loc("#share-confirm-status")).to_contain_text("先到 QQ 核实")
        self.click("#btn-share-cancel")
        expect(self.loc("#btn-share-profile")).to_be_disabled()
        self.assertEqual(len(self.requests["share/confirm"]), 1)


if __name__ == "__main__":
    unittest.main()
