# SPDX-License-Identifier: GPL-3.0-or-later
"""只处理本地合成角色卡，比较立绘显示与隐藏时的最终像素；不登录宿主。"""
from __future__ import annotations

import argparse
import json
from pathlib import Path

from PIL import Image, ImageChops
from playwright.sync_api import sync_playwright


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("html", type=Path, help="专项测试生成的 fresh-character.html")
    parser.add_argument("output", type=Path, help="验收结果目录")
    parser.add_argument("--chromium", type=Path, help="可选：本机无头 Chromium 路径")
    args = parser.parse_args()
    args.output.mkdir(parents=True, exist_ok=True)
    blocked = []
    with sync_playwright() as runtime:
        options = {"executable_path": str(args.chromium)} if args.chromium else {}
        browser = runtime.chromium.launch(
            **options,
            headless=True,
            args=["--disable-background-networking", "--disable-component-update", "--disable-extensions",
                  "--host-resolver-rules=MAP * ~NOTFOUND"],
        )
        page = browser.new_page(viewport={"width": 1600, "height": 2400}, device_scale_factor=1)
        def block(route):
            blocked.append(True)
            route.abort()
        page.route("http://**/*", block)
        page.route("https://**/*", block)
        page.set_content(args.html.read_text(encoding="utf-8"), wait_until="load")
        art = page.locator("img.art")
        source = art.evaluate("(e)=>({width:e.naturalWidth,height:e.naturalHeight,loaded:e.complete})")
        if not source["loaded"] or source["width"] == 0:
            raise ValueError("没有读到立绘")
        page.screenshot(path=str(args.output / "fresh-character-painted.png"))
        art.evaluate("(e)=>e.style.visibility='hidden'")
        page.screenshot(path=str(args.output / "fresh-character-hidden.png"))
        browser.close()
    with Image.open(args.output / "fresh-character-painted.png") as visible, Image.open(args.output / "fresh-character-hidden.png") as hidden:
        diff = ImageChops.difference(visible.convert("RGB"), hidden.convert("RGB"))
    count = diff.convert("L").point(lambda v: 255 if v else 0).histogram()[255]
    if count <= 100 or not diff.getbbox():
        raise ValueError("立绘未形成足够的可见像素变化")
    report = {"viewport": list(diff.size), "source_image": source,
              "pixels_changed_by_hiding_only_character": count, "bounds": diff.getbbox(),
              "blocked_external_page_requests": len(blocked)}
    (args.output / "paint-check.json").write_text(json.dumps(report, indent=2), encoding="utf-8")


if __name__ == "__main__":
    main()
