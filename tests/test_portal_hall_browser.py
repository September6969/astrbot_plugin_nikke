# SPDX-License-Identifier: GPL-3.0-or-later
"""Exercise the shipped /hall DOM in Chromium; all browser requests are intercepted."""
import json
import unittest
from pathlib import Path
from urllib.parse import parse_qs, urlsplit

from portal_browser_runtime import launch, unavailable

try:
    from playwright.sync_api import expect, sync_playwright
except ImportError:
    unavailable("Missing optional Playwright")

TEMPLATES = Path(__file__).resolve().parents[1] / "templates" / "hall_web"
ORIGIN = "https://hall.invalid"
COMMAND = "/妮姬 日程 14"
FEATURE = {"name": "日程工具", "summary": "活动、招募", "entry_mode": "both", "category": "日程",
           "example_command": COMMAND, "web_tab": "calendar"}
BOOT = {"ok": True, "catalog": {"features": [FEATURE]}, "flags": {}, "group_context": {"active": False}}


class HallBrowserTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.pw = sync_playwright().start()
        cls.addClassCleanup(cls.pw.stop)
        cls.browser = launch(cls.pw)
        cls.addClassCleanup(cls.browser.close)

    def setUp(self):
        self.ctx = self.browser.new_context(service_workers="block", viewport={"width": 390, "height": 812})
        self.addCleanup(self.ctx.close)
        self.page = self.ctx.new_page()
        self.page.set_default_timeout(5000)
        self.handlers = {"/hall/api/bootstrap": lambda r: r.fulfill(json=BOOT)}
        self.errors, self.unexpected, self.calls = [], [], []
        self.page.on("pageerror", lambda error: self.errors.append(str(error)))
        self.ctx.route("**/*", self.route)
        # Never read/write an actual clipboard.
        self.ctx.add_init_script("""Object.defineProperty(navigator, 'clipboard', { value: { writeText: async s => {
            if (window.denyCopy) throw new Error('permission denied');
            window.copiedText = s;
        }}});""")

    def route(self, route):
        req = route.request
        url = urlsplit(req.url)
        self.calls.append((req.method, url.path, parse_qs(url.query)))
        files = {"/hall": ("index.html", "text/html"), "/hall/static/hall.js": ("hall.js", "text/javascript"),
                 "/hall/static/hall.css": ("hall.css", "text/css")}
        if url.netloc == "hall.invalid" and url.path in files:
            file, mime = files[url.path]
            route.fulfill(content_type=mime, body=(TEMPLATES / file).read_text(encoding="utf-8"),
                          headers={"Content-Security-Policy": "default-src 'self'; script-src 'self'; style-src 'self'"})
        elif url.netloc == "hall.invalid" and url.path in self.handlers:
            self.handlers[url.path](route)
        else:
            self.unexpected.append(req.url)
            route.abort()

    def tearDown(self):
        self.assertEqual([], self.errors)
        self.assertEqual([], self.unexpected)
        self.assertFalse(any("/feedback/" in path for _, path, _ in self.calls), "No QQ send, even mocked")

    def data(self, path, payload, status=200):
        self.handlers["/hall/api/" + path] = lambda r: r.fulfill(
            status=status, content_type="application/json", body=json.dumps(payload))

    def open(self):
        self.page.goto(ORIGIN+"/hall")
        expect(self.page.locator(".feature-card code").first).to_be_visible()

    def test_calendar_service_missing_snapshot_empty_partial_and_ready(self):
        self.data("calendar", {"ok": True, "available": False, "text": "日程服务尚未就绪。"})
        self.open()
        self.page.get_by_role("tab", name="日程与卡池").click()
        out = self.page.locator("#calendar-items")
        expect(out).to_contain_text("日程服务尚未就绪")
        self.data("calendar", {"available": False, "snapshot_state": "no_snapshot", "fallback_text": "尚未同步"})
        out.get_by_role("button", name="重试").click()
        expect(out).to_contain_text("还没有日程快照")
        self.data("calendar", {"available": True, "items": [], "coverage": "COMPLETE"})
        out.get_by_role("button", name="重试").click()
        expect(out).to_contain_text("没有已记录的活动")
        expect(out.get_by_role("button")).to_have_count(0)
        self.data("calendar", {"available": True, "items": [], "coverage": "PARTIAL", "freshness": "STALE"})
        self.page.locator("#calendar-horizon").select_option("7")
        expect(out).to_contain_text("暂不能确认没有活动")
        expect(out).to_contain_text("可能已变动")
        self.assertEqual(["7"], self.calls[-1][2]["horizon"])
        self.data("calendar", {"available": True, "items": [{"title": "待定活动", "category": "招募", "bucket": "进行中"}]})
        self.page.locator("#btn-load-calendar").click()
        expect(out).to_contain_text("待定活动")
        expect(out).to_contain_text("招募 · 时间待确认")
        expect(out).not_to_contain_text("undefined")

    def test_legacy_calendar_fallback_not_lost(self):
        self.data("calendar", {"ok": True, "available": False, "fallback_text": "本地快照维护中"})
        self.open()
        self.page.get_by_role("tab", name="日程与卡池").click()
        out = self.page.locator("#calendar-items")
        expect(out).to_contain_text("本地快照维护中")
        self.data("calendar", {"available": True, "items": [], "fallback_text": "旧格式的日程说明"})
        self.page.locator("#btn-load-calendar").click()
        expect(out).to_contain_text("旧格式的日程说明")

    def test_calendar_shortcut_lazily_loads_and_supports_keyboard(self):
        self.data("calendar", {"available": True, "items": [{"title": "目录入口测试"}]})
        self.open()
        self.assertEqual(["/hall/api/bootstrap"], [p for _, p, _ in self.calls if "/api/" in p])
        self.page.get_by_role("button", name="在当前大厅打开").press("Enter")
        calendar = self.page.get_by_role("tab", name="日程与卡池")
        expect(calendar).to_be_focused()
        expect(self.page.locator("#calendar-items")).to_contain_text("目录入口测试")
        calendar.press("Home")
        first = self.page.get_by_role("tab", name="功能目录与口令")
        expect(first).to_be_focused()
        expect(first).to_have_attribute("aria-selected", "true")
        first.press("ArrowRight")
        expect(calendar).to_be_focused()
        self.assertEqual(1, sum(p == "/hall/api/calendar" for _, p, _ in self.calls))

    def test_tower_query_enter_failure_then_manual_retry_preserves_input(self):
        self.data("guides", {"categories": [], "entries": []})
        self.handlers["/hall/api/tower"] = lambda r: r.abort("internetdisconnected")
        self.open()
        self.page.get_by_role("tab", name="攻略与塔层").click()
        inp = self.page.locator("#tower-floor")
        inp.fill("178")
        inp.press("Enter")
        out = self.page.locator("#tower-output")
        expect(out).to_contain_text("无法连接")
        expect(inp).to_have_value("178")
        self.data("tower", {"ok": True, "text": "178 层资料"})
        out.get_by_role("button", name="重试").click()
        expect(out).to_have_text("178 层资料")
        self.assertEqual([["178"], ["178"]], [q["floor"] for _, p, q in self.calls if p == "/hall/api/tower"])

    def test_gacha_failed_request_never_looks_like_old_success_and_can_retry(self):
        self.data("calendar", {"available": True, "items": []})
        self.data("gacha", {"ok": True, "text": "旧分类结果"})
        self.open()
        self.page.get_by_role("tab", name="日程与卡池").click()
        btn = self.page.locator("#btn-load-gacha")
        out = self.page.locator("#gacha-output")
        btn.click()
        expect(out).to_have_text("旧分类结果")
        self.data("gacha", {"ok": False, "message": "正在维护"}, 503)
        self.page.locator("#gacha-group").select_option("突袭")
        btn.click()
        expect(out).to_contain_text("正在维护")
        expect(out).not_to_contain_text("旧分类结果")
        expect(self.page.locator("#gacha-group")).to_have_value("突袭")
        self.handlers["/hall/api/gacha"] = lambda r: r.fulfill(status=200, content_type="application/json", body="{")
        out.get_by_role("button", name="重试").click()
        expect(out).to_contain_text("有效的大厅数据")
        self.data("gacha", {"ok": True, "text": "突袭分类结果"})
        out.get_by_role("button", name="重试").click()
        expect(out).to_have_text("突袭分类结果")

    def test_slow_first_search_cannot_overwrite_new_success(self):
        held = []
        self.handlers["/hall/api/announcements"] = lambda r: held.append(r)
        self.open()
        self.page.get_by_role("tab", name="官方公告").click()
        q = self.page.locator("#ann-query")
        q.fill("旧词")
        with self.page.expect_request("**/hall/api/announcements?**"):
            self.page.locator("#btn-load-ann").click()
        self.data("announcements", {"ok": True, "text": "新结果"})
        q.fill("新词")
        self.page.locator("#btn-load-ann").click()
        out = self.page.locator("#ann-output")
        expect(out).to_have_text("新结果")
        with self.page.expect_response("**/hall/api/announcements?**"):
            held[0].fulfill(json={"ok": True, "text": "旧结果"})
        self.page.evaluate("() => new Promise(resolve => requestAnimationFrame(() => requestAnimationFrame(resolve)))")
        expect(out).to_have_text("新结果")
        expect(q).to_have_value("新词")

    def test_copy_success_denied_selection_and_no_send(self):
        self.open()
        btn = self.page.get_by_role("button", name="复制口令", exact=False)
        btn.press("Enter")
        expect(self.page.locator("#toast")).to_contain_text("已复制，请到 QQ 发送")
        self.assertEqual(COMMAND, self.page.evaluate("window.copiedText"))
        self.page.evaluate("window.denyCopy = true")
        btn.press("Enter")
        field = self.page.locator(".copy-manual input")
        expect(field).to_be_focused()
        expect(field).to_have_value(COMMAND)
        self.assertEqual([0, len(COMMAND)], field.evaluate("(el) => [el.selectionStart, el.selectionEnd]"))
        self.assertEqual(["/hall/api/bootstrap"], [p for _, p, _ in self.calls if "/api/" in p])

    def test_clipboard_failure_does_not_leave_previous_success_message_visible(self):
        self.open()
        btn = self.page.get_by_role("button", name="复制口令", exact=False)
        btn.click()
        expect(self.page.locator("#toast")).to_be_visible()
        self.page.evaluate("window.denyCopy = true")
        btn.click()
        expect(self.page.locator(".copy-manual input")).to_be_focused()
        self.assertTrue(self.page.locator("#toast").is_hidden(), "Must not say copied on denial")

    def test_undated_items_are_not_reported_as_no_activities(self):
        self.data("calendar", {"available": True, "items": [], "coverage": "COMPLETE", "unconfirmed_time_count": 2})
        self.open()
        self.page.get_by_role("tab", name="日程与卡池").click()
        out = self.page.locator("#calendar-items")
        expect(out).to_contain_text("2 项时间待确认")
        expect(out).not_to_contain_text("没有已记录的活动")

    def test_failed_redraw_does_not_show_or_enable_previous_group_reading(self):
        self.data("bootstrap", {**BOOT, "group_context": {"active": True, "label": "模拟群", "csrf": "mock"}})
        self.data("tarot", {"ok": True, "mode": "single", "text": "模拟旧结果", "cards": [
            {"name_zh": "模拟牌", "orientation": "upright", "orientation_label": "正位"}]})
        self.open()
        self.page.get_by_role("tab", name="塔罗占卜").click()
        self.page.locator("#btn-tarot-single").click()
        expect(self.page.locator("#tarot-output")).to_have_text("模拟旧结果")
        share = self.page.locator("#btn-push-tarot")
        expect(share).to_be_enabled()
        self.data("tarot", {"ok": False, "message": "牌库暂不可用"}, 503)
        self.page.locator("#btn-tarot-three").click()
        expect(self.page.locator("#tarot-output")).to_contain_text("牌库暂不可用")
        expect(share).to_be_disabled()
        expect(self.page.locator(".tarot-card")).to_have_count(0)

    def test_malformed_calendar_is_a_failed_read_not_a_service_outage(self):
        self.data("calendar", {"ok": True, "items": []})  # Required availability flag omitted.
        self.open()
        self.page.get_by_role("tab", name="日程与卡池").click()
        out = self.page.locator("#calendar-items")
        expect(out).to_contain_text("读取失败")
        expect(out).not_to_contain_text("日程暂不可用")
        self.data("calendar", {"available": True, "items": []})
        out.get_by_role("button", name="重试").click()
        expect(out).to_contain_text("没有已记录的活动")

    def test_incomplete_bootstrap_is_retryable_and_keeps_search(self):
        self.data("bootstrap", {"ok": True})  # Valid JSON is not a directory.
        self.page.goto(ORIGIN+"/hall")
        catalog = self.page.locator("#catalog-list")
        expect(catalog).to_contain_text("读取失败")
        self.page.locator("#catalog-search").fill("活动")
        expect(catalog.get_by_role("button", name="重试")).to_be_visible()
        self.data("bootstrap", BOOT)
        catalog.get_by_role("button", name="重试").click()
        expect(catalog.locator(".feature-card code")).to_have_text(COMMAND)
        expect(self.page.locator("#catalog-search")).to_have_value("活动")

    def test_phone_keeps_short_countdown_together_next_to_title(self):
        self.data("calendar", {"available": True, "items": [{
            "title": "离线招募活动", "category": "招募", "bucket": "进行中",
            "time_range": "04.04 → 04.07 · UTC+8", "remaining": "剩余 2 天",
        }]})
        self.open()
        self.page.get_by_role("tab", name="日程与卡池").click()
        for width in (320, 390):
            self.page.set_viewport_size({"width": width, "height": 800})
            countdown = self.page.get_by_text("剩余 2 天", exact=True)
            title = self.page.get_by_text("离线招募活动", exact=True)
            expect(countdown).to_be_visible()
            box = countdown.bounding_box()
            self.assertLessEqual(abs(title.bounding_box()["y"] - box["y"]), 1)
            self.assertLessEqual(box["height"], countdown.evaluate("el => parseFloat(getComputedStyle(el).lineHeight)") + 1)

    def test_all_tabs_fit_at_320_390_and_1366(self):
        self.data("bootstrap", {**BOOT, "catalog": {"features": [{**FEATURE, "example_command": "/妮姬 "+"X"*90}]}})
        self.data("calendar", {"available": True, "items": [{"title": "X"*100}]})
        self.data("guides", {"categories": [], "entries": []})
        self.open()
        for width in (320, 390, 1366):
            self.page.set_viewport_size({"width": width, "height": 800})
            for tab in self.page.get_by_role("tab").all():
                with self.subTest(width=width, tab=tab.inner_text()):
                    tab.click()
                    self.assertLessEqual(self.page.evaluate("document.documentElement.scrollWidth"), width)
                    self.assertGreaterEqual(tab.bounding_box()["height"], 44)
                    for button in self.page.locator(".tab-panel.active .btn:visible").all():
                        self.assertGreaterEqual(button.bounding_box()["height"], 44)
