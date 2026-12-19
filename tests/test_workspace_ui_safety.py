# SPDX-License-Identifier: GPL-3.0-or-later
"""Use the actual workspace templates in Chromium; route every request to local fixtures."""
from __future__ import annotations

import unittest
from collections import defaultdict, deque
from pathlib import Path
from urllib.parse import urlsplit

from portal_browser_runtime import launch, unavailable

try:
    from playwright.sync_api import expect, sync_playwright
except ImportError:
    unavailable("Missing optional Playwright")

STATIC = Path(__file__).resolve().parents[1] / "templates" / "workspace_web"
ORIGIN = "http://workbench.invalid"
HOLD = object()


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
        self.requests[api].append(route.request.post_data_json)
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
