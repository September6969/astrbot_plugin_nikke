"""命令分页按索引顺序读取，越界不回退到首图。"""
from plugin_fixtures import make_plugin_shell
import json
import tempfile
from pathlib import Path
from types import SimpleNamespace
from unittest import IsolatedAsyncioTestCase
from astrbot_plugin_nikke.adapters.astrbot.command_adapter import AstrBotCommandAdapter
from astrbot_plugin_nikke.application.commands.guide import GuideCommandHandler
from astrbot_plugin_nikke.features.guide.application import GuideApplication
from astrbot_plugin_nikke.main import NikkePlugin


class GuidePaginationTests(IsolatedAsyncioTestCase):
    @staticmethod
    def _plugin(plugin_dir: Path) -> NikkePlugin:
        plugin = make_plugin_shell()
        plugin.plugin_dir = plugin_dir
        plugin.services.guide_application = GuideApplication(plugin_dir / "assets" / "guides")
        plugin.handlers.guide = GuideCommandHandler(plugin.services.guide_application)
        plugin.adapters.command = AstrBotCommandAdapter()
        return plugin

    async def test_unregistered_directory_is_not_sent(self):
        with tempfile.TemporaryDirectory() as directory:
            plugin = self._plugin(Path(directory))
            root = plugin.plugin_dir / "assets/guides/progression"
            root.mkdir(parents=True)
            (root / "unregistered.png").write_bytes(b"synthetic")
            event = SimpleNamespace(plain_result=lambda x: x, image_result=lambda x: self.fail("不得发送裸目录素材"))
            # G8-main-legacy-e（PR-6C）：遗留未注册平铺方法已删除，改经 /妮姬 统一路由。
            result = [x async for x in plugin.nikke(event, "攻略", "练度")]
            self.assertEqual(len(result), 1)
            self.assertIn("还没有收录【练度】的攻略图", result[0])

    async def test_command_second_page_and_invalid_page(self):
        with tempfile.TemporaryDirectory() as directory:
            plugin = self._plugin(Path(directory))
            root = plugin.plugin_dir / "assets/guides"
            root.mkdir(parents=True)
            (root / "synthetic.png").write_bytes(b"synthetic")
            rows = [dict(id=str(i), category="progression", title=f"fixture-{i}", files=["synthetic.png"],
                source="synthetic", credit="test", license="self", updated_at="2026-09-05", game_version="test") for i in range(4)]
            (root / "registry.json").write_text(json.dumps(rows), encoding="utf-8")
            event = SimpleNamespace(plain_result=lambda x: x, image_result=lambda x: "image")
            result = [x async for x in plugin.nikke(event, "攻略", "练度", "2")]
            self.assertIn("第 2/2 页", result[0])
            self.assertIn("翻页", result[0])
            self.assertTrue(any("fixture-3" in value for value in result))
            self.assertFalse(any("fixture-0" in value for value in result))
            self.assertEqual([x async for x in plugin.nikke(event, "攻略", "练度", "3")], ["该攻略页不存在。"])
            self.assertIn("页码", [x async for x in plugin.nikke(event, "攻略", "练度", "-1")][0])

    async def test_six_categories_and_link_output_order(self):
        with tempfile.TemporaryDirectory() as directory:
            plugin = self._plugin(Path(directory))
            root = plugin.plugin_dir / "assets/guides"
            root.mkdir(parents=True)
            image = root / "one.png"
            image.write_bytes(b"synthetic")
            categories = ["progression", "red_orbs", "favorite", "arena_charge", "overload", "pvp"]
            rows = []
            for category in categories:
                rows.append(dict(id=category, category=category, title=category,
                                 files=[] if category == "red_orbs" else ["one.png"],
                                 links=["https://nikkeoutpost.netlify.app/"] if category == "red_orbs" else [],
                                 source="synthetic", credit="test", license="self",
                                 updated_at="2026-09-08", game_version="test"))
            (root / "registry.json").write_text(json.dumps(rows), encoding="utf-8")
            event = SimpleNamespace(plain_result=lambda x: "text:" + x, image_result=lambda x: "image:" + x)
            aliases = ["练度", "红球", "珍藏品", "充能", "洗词条", "PVP"]
            for alias in aliases:
                # G8-main-legacy-e（PR-6C）：遗留未注册平铺方法已删除，改经 /妮姬 统一路由。
                output = [x async for x in plugin.nikke(event, "攻略", alias)]
                self.assertTrue(output[0].startswith("text:【"))
                self.assertIn("第 1/1 页", output[0])
                self.assertNotIn("翻页", output[0])
                self.assertTrue(output[1].startswith("text:"))
            red = [x async for x in plugin.nikke(event, "攻略", "红球")]
            self.assertEqual(red[-1], "text:https://nikkeoutpost.netlify.app/")
