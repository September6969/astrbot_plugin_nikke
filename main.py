# SPDX-License-Identifier: GPL-3.0-or-later
"""NIKKE 综合助手 AstrBot 插件入口与框架注册。"""

from __future__ import annotations

import sys
from pathlib import Path
from typing import Any

# 确保 AstrBot 从插件目录加载时，包根目录可被导入。
_PACKAGE_DIR = Path(__file__).resolve().parent
_PLUGINS_DIR = str(_PACKAGE_DIR.parent)
if _PLUGINS_DIR not in sys.path:
    sys.path.insert(0, _PLUGINS_DIR)

from astrbot.api.event import AstrMessageEvent, filter
from astrbot.api.star import Context, Star

from ._version import PLUGIN_VERSION
from .adapters.astrbot.assembly import build_astrbot_assembly
from .adapters.astrbot.command_parser import HASH_PREFIX_PATTERN, parse_nikke_message
from .adapters.astrbot.command_runtime import NikkeCommandRuntime, normalize_nikke_prefix
from .adapters.astrbot.compatibility import require_supported_astrbot_version
from .core.assets.portrait_state import describe_character
from .core.config import normalize_runtime_config
from .core.container import create_container

__all__ = ["NikkePlugin", "PLUGIN_VERSION", "normalize_nikke_prefix"]


class NikkePlugin(Star):
    """负责宿主装配、命令注册与生命周期入口的轻量插件外壳。"""

    def __init__(self, context: Context, config=None):
        require_supported_astrbot_version()
        super().__init__(context)
        self.context = context
        # 不修改宿主全局 wake_prefix；#妮姬 / #nikke 由插件级 regex 入口 nikke_hash_prefix 处理。
        self.config = normalize_runtime_config(config)
        self.plugin_dir = _PACKAGE_DIR
        self.data_dir = Path("data") / "nikke"
        self._directory: list[dict[str, Any]] = []
        self.services = create_container(
            self.plugin_dir,
            self.data_dir,
            self.config,
            directory_provider=lambda: self._directory,
        )
        self.public_base_url = str(
            self.config.get("public_base_url", "https://nikke.irises777.xyz")
        ).rstrip("/")
        self.web_host = str(self.config.get("web_host", "0.0.0.0"))
        self.web_port = int(self.config.get("web_port", 6210))
        assembly = build_astrbot_assembly(
            services=self.services, context=context, config=self.config,
            plugin_dir=self.plugin_dir, data_dir=self.data_dir, web_host=self.web_host,
            web_port=self.web_port, public_base_url=self.public_base_url,
            html_render=lambda: getattr(self, "html_render", None),
            directory_provider=lambda: self._directory,
            on_directory_loaded=self._apply_directory,
            asset_diagnostics=lambda value: describe_character(
                self.services.asset_manager, self._directory, value
            ),
        )
        self.adapters = assembly.adapters
        self.presentation = assembly.presentation
        self.runtime = assembly.runtime
        self.handlers = assembly.handlers
        self._command_runtime = NikkeCommandRuntime(
            adapters=self.adapters,
            handlers=self.handlers,
            config=self.config,
        )
        self.runtime.attach_portal_bridge(self.presentation)
        self.runtime.start()

    def _apply_directory(self, directory: list[dict[str, Any]]) -> None:
        self._directory = directory
        self.services.campaign_application.update_directory(directory)

    @property
    def command_runtime(self) -> NikkeCommandRuntime:
        """延迟创建轻量路由器，兼容无需完整初始化的测试夹具。"""
        runtime = self.__dict__.get("_command_runtime")
        if runtime is None:
            runtime = NikkeCommandRuntime(
                adapters=self.adapters,
                handlers=self.handlers,
                config=getattr(self, "config", None),
            )
            self.__dict__["_command_runtime"] = runtime
        return runtime

    @filter.command("妮姬", alias={"nikke", "#妮姬", "#nikke"})
    async def nikke(
        self,
        event: AstrMessageEvent,
        command: str = "",
        arg1: str = "",
        arg2: str = "",
        arg3: str = "",
    ):
        """保留历史统一命令注册并薄委托给命令路由器。

        路由器优先从 event.message_str 还原完整尾参；直接位置传参（如单测）时合并 arg3。
        """
        if arg3:
            arg2 = f"{arg2} {arg3}".strip()
        async for result in self.command_runtime.nikke(event, command, arg1, arg2):
            yield result

    @filter.regex(HASH_PREFIX_PATTERN)
    async def nikke_hash_prefix(self, event: AstrMessageEvent):
        """未唤醒消息中的 #妮姬 / #nikke 入口；已唤醒消息交给 nikke 命令处理器，避免重复回复。"""
        if getattr(event, "is_at_or_wake_command", False):
            return
        parsed = parse_nikke_message(str(getattr(event, "message_str", "") or ""))
        if parsed is None:
            return
        async for result in self.command_runtime.nikke(
            event, parsed.command, parsed.arg1, parsed.tail
        ):
            yield result

    @filter.event_message_type(filter.EventMessageType.ALL)
    async def on_nikke_poke(self, event: AstrMessageEvent):
        """保留全消息事件注册，委托语音戳一戳与纯 @机器人 入口。"""
        closing = getattr(getattr(self, "runtime", None), "closing", False)
        async for result in self.adapters.voice.on_poke(event, closing=closing):
            yield result
        async for result in self.adapters.command.dispatch_pure_mention(
            event, self.handlers.portal, closing=closing
        ):
            yield result

    async def terminate(self):
        await self.close()

    async def close(self):
        runtime = getattr(self, "runtime", None)
        if runtime is not None:
            await runtime.close()
