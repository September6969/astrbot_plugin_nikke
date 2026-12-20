# SPDX-License-Identifier: GPL-3.0-or-later
"""用实际仓内图标验收装备冷缓存到角色卡，也固定历史缓存与下载开关。"""

from pathlib import Path
from shutil import copy2
from unittest.mock import patch

import httpx
import pytest
from PIL import Image

from astrbot_plugin_nikke.core.asset_manager import AssetManager
from astrbot_plugin_nikke.features.character.models import EquipmentData
from astrbot_plugin_nikke.tests.test_card_builder import build_card
from astrbot_plugin_nikke.ui.payloads.character import CharacterT2IPayloadBuilder, _normalize_equipment_icon
from astrbot_plugin_nikke.ui.t2i_assets import T2IAssetResolver

ASSETS = Path(__file__).resolve().parents[1] / "assets"
DOWNLOADER_STREAM = "astrbot_plugin_nikke.core.assets.downloader.httpx.stream"


def pixels(image):
    return image.size, image.convert("RGBA").tobytes()


def shipped_icon(resource):
    with Image.open(ASSETS / "blablalink" / "icon" / "equip" / f"{resource}.webp") as image:
        return image.convert("RGBA")


@pytest.mark.parametrize(("item_id", "resource"), [
    (3100901, "icn_equipment_head_attacker_t9_3"),
    ("3131001", "icn_equipment_head_supporter_t9_3"),
])
def test_real_equipment_reaches_cold_role_card(tmp_path, item_id, resource):
    cache = tmp_path / "cold"
    manager = AssetManager(cache, ASSETS, remote=False)
    try:
        with patch(DOWNLOADER_STREAM, side_effect=AssertionError("离线读取不应联网")) as stream:
            expected = shipped_icon(resource)
            actual = manager.get_equipment_icon("head", item_id)
            assert pixels(actual) == pixels(expected)
            assert pixels(actual) != pixels(manager.get_equipment_icon("head", None))

            card = build_card()
            card.equipment["head"] = EquipmentData("head", str(item_id), level=5, equipped=True)
            assets = manager.resolve_character_assets(card, timeout=5)
            assert pixels(assets.equipment["head"]) == pixels(expected)
            encoder = T2IAssetResolver()
            view = CharacterT2IPayloadBuilder(encoder).build(card, assets)
            assert view["equipment"][0]["icon"] == encoder.encode(_normalize_equipment_icon(expected), (180, 180))
            stream.assert_not_called()
        assert not (cache / "equipment").exists()
    finally:
        manager.close()


def test_old_numeric_cache_keeps_priority_and_corruption_falls_through(tmp_path):
    cached = tmp_path / "equipment" / "3100901.png"
    cached.parent.mkdir()
    Image.new("RGBA", (17, 19), "red").save(cached)
    manager = AssetManager(tmp_path, ASSETS, remote=True)
    try:
        with patch(DOWNLOADER_STREAM, side_effect=AssertionError("本地命中不应联网")) as stream:
            actual = manager.get_equipment_icon("head", 3100901)
            assert actual.size == (17, 19)
            assert actual.getpixel((0, 0)) == (255, 0, 0, 255)
            cached.write_bytes(b"not an image")
            assert pixels(manager.get_equipment_icon("head", 3100901)) == pixels(
                shipped_icon("icn_equipment_head_attacker_t9_3")
            )
            stream.assert_not_called()
    finally:
        manager.close()


def test_unknown_id_does_not_use_local_or_remote_guesses(tmp_path):
    cache = tmp_path / "cache"
    for relative in (
        "equipment/3100902.png",
        "icon/equip/3100902.webp",
    ):
        path = cache / relative
        path.parent.mkdir(parents=True, exist_ok=True)
        Image.new("RGBA", (17, 19), "red").save(path)
    manager = AssetManager(cache, ASSETS, remote=True)
    try:
        manager.sources["equipment/3100902.png"] = "https://example.test/unknown"
        with patch(DOWNLOADER_STREAM, side_effect=AssertionError("未知装备不应联网")) as stream:
            assert manager.registry.resolve("equipment", 3100902) is None
            assert pixels(manager.get_equipment_icon("head", 3100902)) == pixels(manager.get_equipment_icon("head", None))
            stream.assert_not_called()
    finally:
        manager.close()


@pytest.mark.parametrize("remote", [False, True])
def test_missing_bundled_file_obeys_existing_remote_policy(tmp_path, remote):
    assets = tmp_path / "assets"
    (assets / "data").mkdir(parents=True)
    for filename in ("registry_manifest.json", "equipment.json", "favorite_items.json", "cubes.json", "costumes.json"):
        copy2(ASSETS / "data" / filename, assets / "data" / filename)

    resource = "icn_equipment_head_attacker_t9_3"
    url = AssetManager.game_resource_url(f"icon/equip/{resource}.webp")
    raw = (ASSETS / "blablalink" / "icon" / "equip" / f"{resource}.webp").read_bytes()
    response = httpx.Response(200, content=raw, request=httpx.Request("GET", url))
    cache = tmp_path / "cache"
    manager = AssetManager(cache, assets, remote=remote)
    try:
        assert manager.registry.resolve("equipment", 3100901) == resource
        manager.sources["equipment/3100901.png"] = "https://example.test/not-the-verified-icon"
        with patch(DOWNLOADER_STREAM) as stream:
            stream.return_value.__enter__.return_value = response
            actual = manager.get_equipment_icon("head", 3100901)
            if remote:
                assert pixels(actual) == pixels(shipped_icon(resource))
                stream.assert_called_once_with("GET", url, timeout=3, follow_redirects=True)
            else:
                assert pixels(actual) == pixels(manager.get_equipment_icon("head", None))
                stream.assert_not_called()
        assert (cache / "equipment" / "3100901.png").is_file() == remote
    finally:
        manager.close()
