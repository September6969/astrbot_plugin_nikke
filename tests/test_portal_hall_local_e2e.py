# SPDX-License-Identifier: GPL-3.0-or-later
"""Anonymous /hall → the real local aiohttp routes → a synthetic frozen calendar."""
import unittest
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace
from urllib.parse import urlsplit

from aiohttp import web
from aiohttp.test_utils import TestServer
from portal_browser_runtime import async_launch, unavailable

try:
    from playwright.async_api import async_playwright, expect
except ImportError:
    unavailable("Missing optional Playwright")

from astrbot_plugin_nikke.features.calendar.application import CalendarScheduleSnapshot
from astrbot_plugin_nikke.features.calendar.canonical_models import CanonicalEvent, QueryContext
from astrbot_plugin_nikke.features.web_portal import PortalSessionStore
from astrbot_plugin_nikke.integrations.web.hall_service import HallWebService
from astrbot_plugin_nikke.integrations.web.portal_bridge import PortalHostBridge


class HallLoopbackTest(unittest.IsolatedAsyncioTestCase):
    async def test_read_anonymous_calendar_without_card_renderer_or_external_requests(self):
        app = web.Application()
        service = HallWebService(site_origin="https://hall.invalid", sessions=PortalSessionStore(),
                                 bridge=PortalHostBridge())
        service.mount(app)
        now = datetime(2026, 4, 5, tzinfo=timezone.utc)
        events = (CanonicalEvent(id="known", title="日程样例", event_type="recruit",
                                 start_at=now, end_at=now+timedelta(days=2)),
                  CanonicalEvent(id="unknown", title="待定样例", event_type="event", start_at=None, end_at=None))
        def query(horizon):
            return CalendarScheduleSnapshot(
                context=QueryContext(now, "local", events, {}), horizon_days=int(horizon),
                has_snapshot=True, activity_count=len(events), data_quality="FRESH",
                last_updated_at=None, sync_warning="",
            )

        async with TestServer(app, host="127.0.0.1") as server, async_playwright() as pw:
            target = str(server.make_url("/hall"))
            allowed = {"/hall", "/hall/static/hall.css", "/hall/static/hall.js",
                       "/hall/api/bootstrap", "/hall/api/calendar"}
            requested, unexpected = [], []
            async def gate(route):
                req, url = route.request, urlsplit(route.request.url)
                if (url.netloc == urlsplit(target).netloc and req.method == "GET"
                        and url.path in allowed):
                    requested.append(url.path)
                    await route.continue_()
                else:
                    unexpected.append(req.url)
                    await route.abort()

            browser = await async_launch(pw)
            try:
                context = await browser.new_context(service_workers="block", viewport={"width": 390, "height": 812})
                await context.route("**/*", gate)
                page = await context.new_page()
                resp = await page.goto(target)
                self.assertIn("script-src 'self'", resp.headers["content-security-policy"])
                await expect(page.locator(".feature-card").first).to_be_visible()
                self.assertEqual(0, requested.count("/hall/api/calendar"))
                await page.get_by_role("tab", name="日程与卡池").click()
                out = page.locator("#calendar-items")
                await expect(out).to_contain_text("日程服务尚未就绪")
                self.assertTrue(await page.locator("#btn-push-calendar").is_hidden())
                service.calendar = SimpleNamespace(query_schedule=query)
                await out.get_by_role("button", name="重试").click()
                await expect(out).to_contain_text("日程样例")
                await expect(out).to_contain_text("招募")
                await expect(out).to_contain_text("1 项时间待确认")
                self.assertEqual(2, requested.count("/hall/api/calendar"))
                self.assertEqual([], unexpected)
            finally:
                await browser.close()
