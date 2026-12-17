# SPDX-License-Identifier: GPL-3.0-or-later
"""将应用服务接入 AstrBot，并把任务与清理交给统一运行时。"""

from __future__ import annotations

import asyncio
import json
import logging
import time
import zipfile
from collections.abc import Awaitable, Callable, Sequence
from pathlib import Path
from typing import Any

from astrbot.api.event import MessageChain
from astrbot.api.message_components import At, Image, Plain

from ..._version import PLUGIN_VERSION
from ...application.commands.account import RuntimeHealthDetails
from ...application.commands.contracts import CommandContext
from ...core.lifecycle.coordinator import RuntimeCoordinator
from ...core.lifecycle.scheduler import RuntimeScheduler
from ...core.health import collect_runtime_health, format_runtime_health
from ...core.privacy import safe_exception_message

logger = logging.getLogger("astrbot_plugin_nikke.runtime")


class AstrBotRuntimeAdapter:
    """宿主生命周期、启动预热与周期任务的唯一 AstrBot 接入点。"""

    def __init__(
        self,
        *,
        coordinator: RuntimeCoordinator,
        services: Any,
        context: Any,
        plugin_dir: Path,
        data_dir: Path | None = None,
        config: dict[str, Any],
        web_host: str,
        web_port: int,
        run_daily: Callable[..., Awaitable[Any]],
        send_summary: Callable[[str], Awaitable[Any]],
        on_directory_loaded: Callable[[list[dict[str, Any]]], Any],
    ) -> None:
        self._coordinator = coordinator
        self._services = services
        self._context = context
        self._plugin_dir = plugin_dir
        self._data_dir = data_dir or plugin_dir
        self._config = config
        self._web_host = web_host
        self._web_port = web_port
        self._on_directory_loaded = on_directory_loaded
        self._register_cleanup()
        self.scheduler = RuntimeScheduler(
            coordinator=coordinator,
            store=services.store,
            config=config,
            run_daily=run_daily,
            send_summary=send_summary,
            sync_announcements=self._sync_announcements,
            sync_calendar=self._sync_calendar,
            sync_character_data=self._sync_character_data,
            retry_pending_metadata=services.asset_manager.nikke_db.retry_pending_metadata,
            dispatch_announcements=self._dispatch_announcements,
            dispatch_calendar=self._dispatch_calendar,
            dispatch_feeds=self._dispatch_feeds,
        )

    @property
    def closing(self) -> bool:
        return self._coordinator.closing

    def start(self) -> asyncio.Task:
        """委托协调器只启动一次初始化与调度循环。"""
        return self._coordinator.start(self._initialize_services, self.scheduler.run)

    async def close(self) -> None:
        """委托协调器取消后台工作并逆序关闭依赖。"""
        await self._coordinator.close()

    def request_calendar_refresh(self) -> asyncio.Task | None:
        """通过协调器登记命令触发的日程刷新。"""
        return self._coordinator.create_task(self._sync_calendar())

    async def send_delayed_notice(self, event: Any, text: str) -> None:
        """在宿主边界发送延迟提示，不向应用层泄漏 AstrBot 消息类型。"""
        try:
            target = (
                event
                if isinstance(event, str)
                else getattr(event, "unified_msg_origin", None)
            )
            sender = getattr(self._context, "send_message", None)
            if not self.closing and target and callable(sender):
                await sender(target, MessageChain([Plain(text)]))
        except Exception as exc:
            logger.debug("[NIKKE] 延迟提示发送跳过: %s", safe_exception_message(exc))

    def start_delayed_feedback(
        self, command: CommandContext, message: str
    ) -> Any:
        """按当前会话创建反馈任务；其所有权仍归共享 FeedbackManager。"""
        feedback_manager = getattr(self._services, "feedback_manager", None)
        if feedback_manager is None or not command.conversation_id:
            return None
        return feedback_manager.start_delayed_feedback(
            lambda: self.send_delayed_notice(command.conversation_id, message)
        )

    def health_details(self, directory_count: int) -> RuntimeHealthDetails:
        """为 Account 命令提供只读宿主健康信息。"""
        return RuntimeHealthDetails(
            plugin_version=PLUGIN_VERSION,
            directory_count=directory_count,
            web_host=self._web_host,
            web_port=self._web_port,
            daily_actions_enabled=bool(
                self._config.get("enable_daily_actions", False)
            ),
            cdk_redemption_enabled=bool(
                self._config.get("enable_cdk_redemption", False)
            ),
            diagnostics=format_runtime_health(
                collect_runtime_health(self._data_dir)
            ) + "\n" + self._services.asset_manager.nikke_db.metadata_health(),
        )

    def _register_cleanup(self) -> None:
        """按依赖从底到顶登记；协调器逆序执行，因此最先停止对外入口 web、最后关闭 client。"""
        client = getattr(self._services, "client", None)
        if client and hasattr(client, "aclose"):
            self._coordinator.register_cleanup("client", client.aclose)
        calendar = getattr(self._services, "calendar", None)
        if calendar and hasattr(calendar, "aclose"):
            self._coordinator.register_cleanup("calendar", calendar.aclose)
        self._coordinator.register_cleanup(
            "feedback", self._services.feedback_manager.close
        )
        self._coordinator.register_cleanup(
            "voice", self._services.voice_application.close
        )
        self._coordinator.register_cleanup("assets", self._services.asset_manager.close)
        solo_engine = getattr(getattr(self._services, "toolbox", None), "solo_engine", None)
        if solo_engine and hasattr(solo_engine, "aclose"):
            self._coordinator.register_cleanup("solo_engine", solo_engine.aclose)
        portal = getattr(self._services, "portal", None)
        if portal is not None:
            self._coordinator.register_cleanup("portal_sessions", portal.sessions.clear)
        self._coordinator.register_cleanup("web", self._services.web.stop)

    def attach_portal_bridge(self, presentation: Any) -> None:
        """向双入口 Web 服务注入宿主 T2I 渲染与 QQ 消息发送能力。"""
        portal = getattr(self._services, "portal", None)
        if portal is None:
            return
        portal.bridge.attach(
            send_to_qq=self._send_portal_message,
            render_t2i=presentation.try_t2i,
            build_calendar_payload=presentation.calendar_payload_builder.build,
            render_favorite_grid=presentation.render_favorite_grid,
            render_solo_raid=presentation.render_solo_raid,
        )

    async def _send_portal_message(
        self, target: str, text: str, image_paths: Sequence[str] = ()
    ) -> str:
        """从双入口网页回推 QQ 会话消息；超时或状态不确定返回 unknown 防止自动重发。"""
        if self.closing or not target:
            return "failed"
        components: list[Any] = [Image.fromFileSystem(path) for path in image_paths if path]
        if text:
            components.append(Plain(text))
        if not components:
            return "failed"
        try:
            res = await asyncio.wait_for(
                self._context.send_message(target, MessageChain(components)),
                timeout=12.0,
            )
            return "unknown" if res is False else "sent"
        except (asyncio.TimeoutError, TimeoutError):
            return "unknown"

    async def _initialize_services(self) -> None:
        await self._best_effort(
            "浏览器扩展打包跳过",
            self._coordinator.run_blocking("extension_pack", self._pack_extension),
            level="warning",
        )
        await self._best_effort(
            "塔层静态资料预热失败", self._services.tower_application.preload()
        )
        try:
            await self._services.web.start(self._web_host, self._web_port)
            logger.info(
                "[NIKKE] 绑定服务已监听 %s:%s", self._web_host, self._web_port
            )
        except Exception as exc:
            logger.error(
                "[NIKKE] 绑定服务启动失败: %s", safe_exception_message(exc)
            )
        await self._sync_character_data()
        try:
            await self._services.character_application.preload_stat_resources()
            logger.info("[NIKKE] Exia/NIKKE 静态属性表已载入并缓存")
        except Exception as exc:
            logger.warning(
                "[NIKKE] 静态属性表预热失败，角色卡将保留 —：%s",
                safe_exception_message(exc),
            )

    async def _sync_character_data(self) -> None:
        """名称从官方目录更新，GitHub 素材各自遵守缓存有效期。"""
        db = self._services.asset_manager.nikke_db
        await asyncio.gather(
            self._sync_character_directory(),
            self._best_effort(
                "L2D 索引同步失败",
                self._coordinator.run_blocking("l2d_index", db.get_l2d_index, allow_remote=True),
            ),
            self._best_effort(
                "L2D 文件树同步失败",
                self._coordinator.run_blocking(
                    "l2d_file_tree", db.get_l2d_file_tree,
                    allow_remote=True, deadline=time.monotonic() + 20,
                ),
            ),
        )

    async def _sync_character_directory(self) -> None:
        try:
            directory = await self._services.client.get_directory()
            if not directory:
                raise ValueError("官方角色目录为空")
            self._on_directory_loaded(directory)
            self._services.asset_manager.nikke_db.note_official_directory(directory)
            logger.info("[NIKKE] 已载入 %s 条妮姬目录", len(directory))
        except Exception as exc:
            logger.warning("[NIKKE] 妮姬目录载入失败: %s", safe_exception_message(exc))

    async def _best_effort(
        self,
        message: str,
        operation: Awaitable[Any],
        *,
        level: str = "warning",
    ) -> None:
        try:
            await operation
        except Exception as exc:
            log = getattr(logger, level)
            log("[NIKKE] %s: %s", message, safe_exception_message(exc))

    async def _sync_announcements(self) -> None:
        try:
            await self._services.announcement_application.sync_announcements()
        except Exception as exc:
            logger.debug(
                "[NIKKE] 后台公告同步跳过: %s", safe_exception_message(exc)
            )

    async def _sync_calendar(self) -> None:
        try:
            application = self._services.calendar_application
            if application is not None:
                await application.refresh_schedule()
        except Exception as exc:
            logger.debug("[NIKKE] 后台日程同步跳过: %s", safe_exception_message(exc))

    async def _dispatch_announcements(self) -> None:
        """沿用默认关闭及订阅目标限制，仅由周期调度器触发。"""
        if self.closing or not self._config.get("enable_announcement_push", False):
            return

        async def sender(target: str, text: str) -> bool:
            await asyncio.wait_for(
                self._context.send_message(target, MessageChain([Plain(text)])),
                timeout=10,
            )
            return True

        await self._services.announcement_application.dispatch_pushes(sender)

    async def _dispatch_feeds(self) -> None:
        """只向订阅者本人发送新闻/视频/日程；群内仅 @ 本人。"""
        if self.closing:
            return
        toolbox = getattr(self._services, "toolbox", None)
        feeds = getattr(toolbox, "feeds", None) if toolbox is not None else None
        if feeds is None:
            return

        async def sender(target, actor, private, text):
            parts = [] if private else [At(qq=actor)]
            parts.append(Plain(text))
            result = await asyncio.wait_for(
                self._context.send_message(target, MessageChain(parts)), timeout=10
            )
            return False if result is False else True

        await feeds.dispatch_due(sender)

    async def _dispatch_calendar(self) -> None:
        """只向显式订阅的本人发送截止提醒，不使用全体艾特。"""
        if self.closing:
            return
        application = getattr(self._services, "calendar_application", None)
        subscriptions = getattr(application, "subscriptions", None)
        if subscriptions is None:
            return
        async def sender(target, actor, private, text):
            parts = [] if private else [At(qq=actor)]
            parts.append(Plain(text))
            result = await asyncio.wait_for(self._context.send_message(target, MessageChain(parts)), timeout=10)
            return False if result is False else True
        await subscriptions.dispatch_due(sender)

    def _pack_extension(self) -> None:
        """构建本地绑定扩展包，保留原有宿主权限策略。"""
        extension_dir = self._plugin_dir / "extension"
        with zipfile.ZipFile(
            self._services.extension_zip, "w", zipfile.ZIP_DEFLATED
        ) as archive:
            for path in extension_dir.rglob("*"):
                if not path.is_file():
                    continue
                if path.name == "manifest.json":
                    manifest = json.loads(path.read_text(encoding="utf-8"))
                    manifest["host_permissions"] = [
                        "https://*.blablalink.com/*",
                        self._services.web.site_origin + "/*",
                    ]
                    archive.writestr(
                        "manifest.json",
                        json.dumps(manifest, ensure_ascii=False, indent=2),
                    )
                else:
                    archive.write(path, path.relative_to(extension_dir))
