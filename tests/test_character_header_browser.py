# SPDX-License-Identifier: GPL-3.0-or-later
"""白底角色卡长名头行在真实浏览器中不能与战力、星级和图标叠在一起。"""
from dataclasses import replace
import os

import pytest
from jinja2 import Environment
from PIL import Image

from astrbot_plugin_nikke.features.character.models import CharacterCardAssets
from astrbot_plugin_nikke.tests.test_character_replica import example_card
from astrbot_plugin_nikke.ui.payloads.character import CharacterT2IPayloadBuilder
from astrbot_plugin_nikke.ui.renderers.t2i import T2IRenderer
from astrbot_plugin_nikke.ui.t2i_assets import T2IAssetResolver


@pytest.mark.asyncio
async def test_long_name_has_a_separate_row_from_existing_readouts():
    pytest.importorskip("playwright.async_api")
    from playwright.async_api import async_playwright

    binary = os.environ.get("PLAYWRIGHT_CHROMIUM_EXECUTABLE_PATH")
    async with async_playwright() as pw:
        browser = await pw.chromium.launch(executable_path=binary, headless=True,
            args=["--disable-background-networking", "--disable-component-update",
                  "--host-resolver-rules=MAP * ~NOTFOUND"])
        try:
            page = await browser.new_page()
            external = []
            async def abort(route):
                external.append(route.request.url)
                await route.abort()
            await page.route("**/*", abort)

            async def native(template, data, *, options):
                assert options["viewport"] == {"width":1600,"height":2400}
                await page.set_viewport_size(options["viewport"])
                await page.set_content(Environment().from_string(template).render(**data), wait_until="load")
                await page.evaluate("document.fonts.ready")
                return "fixture.png"

            renderer = T2IRenderer(native, None)
            builder = CharacterT2IPayloadBuilder(T2IAssetResolver())
            names = ["拉毗", "普丽瓦蒂：不友善的女仆",
                     "白雪公主：重型武装 · 完整角色名称与身份说明",
                     "玛丽安：黑月与白纱 · 合成长名称文字换行边界验证"]
            art = Image.new("RGBA",(100,150),(51,91,140,196))
            for idx,name in enumerate(names):
                card = replace(example_card(), name_cn=name, combat=None if idx == 3 else 987_654_321)
                assets = CharacterCardAssets(art if idx < 3 else None, {}, None, None, None, None, None, None)
                data = builder.build(card, assets)
                assert data["name_fit"] == ("", "mid", "long", "long")[idx]
                await renderer.render_payload("character", data)
                metric = await page.evaluate("""()=>{
                    const rect = s => document.querySelector(s).getBoundingClientRect();
                    const {bottom: titleBottom, height: titleHeight} = rect('.slot-character-name h1');
                    const battle = rect('.slot-battle-power'), stars = rect('.slot-rarity-stars');
                    const firstIcon = rect('.icon-slot-1');
                    const number = document.createRange();
                    number.selectNodeContents(document.querySelector('.slot-battle-power b'));
                    const digits = number.getBoundingClientRect();
                    const readingSlots = ['.slot-battle-power','.slot-rarity-stars','.icon-slot-1'].map(rect);
                    return {
                      titleHeight, titleBottom,
                      minSlotTop: Math.min(...readingSlots.map(b=>b.top)),
                      maxSlotBottom: Math.max(...readingSlots.map(b=>b.bottom)),
                      containerBottom:rect('.identity').bottom,
                      powerWithinItsSlot: digits.left >= battle.left && digits.right <= battle.right,
                      powerStarsGap: stars.left - battle.right,
                      starsFirstIconGap: firstIcon.left - stars.right,
                      battleTop:parseFloat(getComputedStyle(document.querySelector('.slot-battle-power')).top),
                      equipmentTop:rect('.equipment-grid').top,
                      broken:[...document.images].filter(i=>!i.complete||!i.naturalWidth).length
                    };
                }""")
                assert metric["containerBottom"] >= metric["maxSlotBottom"]
                assert metric["powerWithinItsSlot"], (name, metric)
                assert metric["powerStarsGap"] >= 4 and metric["starsFirstIconGap"] >= 4, (name, metric)
                assert metric["minSlotTop"] - metric["titleBottom"] >= 4, (name,data["name_fit"],metric)
                assert metric["broken"] == 0 and not external
                assert (await page.locator("h1").text_content()) == name
                assert (await page.locator(".art-unavailable").count()) == (idx == 3)
                if idx < 2:
                    assert metric["battleTop"] == 144
        finally:
            await browser.close()
