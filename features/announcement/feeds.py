# SPDX-License-Identifier: GPL-3.0-or-later
"""官方新闻、视频、日程订阅：管理指令和持久化投递。"""

from __future__ import annotations

import json
from datetime import datetime, timezone
from typing import Callable, Iterable

from .delivery import AnnouncementDelivery, PlannedPush, aware

# 原入口继续提供这些来源类型和状态常量，已有调用方无需改动。
from .feed_catalog import (
    KINDS,
    AnnouncementCatalog,
    FeedCatalog,
    FeedCatalogPort,
    FeedItem,
    FeedUnavailable,
    ScheduleCatalog,
    VideoCatalog,
    read_snapshot,
)
from .feed_preferences import (
    KIND_STATE_INITIALIZED,
    KIND_STATE_UNAVAILABLE,
    KIND_STATE_UNINITIALIZED,
    VALID_KIND_STATES,
    active_kinds,
    kind_states,
    merge_subscription,
    select_updates,
)


_LABEL_TO_KIND: dict[str, str] = {f"【{label}】": kind for kind, label in KINDS.items()}
KIND_ALIASES = {
    "新闻": "news", "news": "news", "公告": "news",
    "视频": "video", "video": "video", "videos": "video",
    "日程": "schedule", "schedule": "schedule", "calendar": "schedule",
    "全部": "all", "all": "all",
}


_HELP = (
    "可以分别订阅官方新闻、视频和新作活动日程，群里只 @ 你自己。\n"
    "• 开通：/妮姬 新闻 订阅 新闻,日程\n"
    "• 查看：/妮姬 新闻 状态\n"
    "• 取消：/妮姬 新闻 取消订阅 [新闻|视频|日程]"
)


def _parse_kinds(value: str) -> list[str]:
    names: list[str] = []
    for part in str(value or "").replace("，", ",").replace("、", ",").split(","):
        key = part.strip().casefold()
        if not key:
            continue
        kind = KIND_ALIASES.get(key)
        if kind is None:
            raise ValueError(f"未知订阅类型：{part}（可用：新闻、视频、日程）")
        if kind == "all":
            for name in KINDS:
                if name not in names:
                    names.append(name)
            continue
        if kind not in names:
            names.append(kind)
    return names


class FeedSubscriptions(AnnouncementDelivery):
    """三类订阅的持久化状态与去重投递；只向订阅者本人发送。"""

    SETTING = "feed_subscriptions_v1"
    _VERSIONED_RECEIPT_TYPES = AnnouncementDelivery._VERSIONED_RECEIPT_TYPES | {"feed"}

    def __init__(self, store, catalog: FeedCatalog, *, clock: Callable[[], datetime] | None = None) -> None:
        super().__init__(store)
        self.catalog = catalog
        self._clock = clock or (lambda: datetime.now(timezone.utc))

    @staticmethod
    def target_key(conversation_id: str, actor_id: str, private: bool) -> str:
        if not conversation_id or not actor_id:
            raise ValueError("当前会话无法保存订阅，请在支持主动消息的会话内重试。")
        return json.dumps([conversation_id, actor_id, bool(private)], ensure_ascii=False)

    def command(self, target: str, action: str, value: str = "") -> str:
        action_key = str(action or "").strip().casefold()
        if action_key in {"取消订阅", "unsubscribe", "取消"}:
            kinds = _parse_kinds(value) if value.strip() else []
            return self._unsubscribe(target, kinds)
        if action_key in {"状态", "status"}:
            return self._status(target)
        if not value.strip():
            return _HELP
        kinds = _parse_kinds(value)
        if not kinds:
            raise ValueError("请至少选择一个订阅类型")
        return self._subscribe(target, kinds)

    def _subscribe(self, target: str, kinds: Iterable[str]) -> str:
        now = self._clock()
        if not isinstance(now, datetime) or now.tzinfo is None:
            raise ValueError("订阅时钟必须包含明确时区")
        snapshot = read_snapshot(self.catalog, now=now)
        state = self._state()
        preference, pending = merge_subscription(
            state["targets"].get(target, {}), kinds, snapshot, now=now,
        )
        state["targets"][target] = preference
        self.store.set_setting(self.SETTING, state)
        msg = (
            "已为你开启订阅："
            + "、".join(KINDS[kind] for kind in preference["kinds"])
            + "（有更新时会在当前会话通知你）"
        )
        if pending:
            msg += (
                f"\n提示：{'、'.join(KINDS[kind] for kind in pending)} 暂时连不上官方接口，"
                "恢复后会自动从当时起同步最新内容，不会把旧消息全发一遍。"
            )
        msg += "\n💡 如需活动结束前 24 小时到期提醒，可用 /妮姬 日程 订阅。"
        return msg

    def _unsubscribe(self, target: str, kinds: Iterable[str]) -> str:
        state = self._state()
        preference = state["targets"].get(target)
        if not preference or not preference.get("enabled"):
            return "你在当前会话尚未开通订阅。\n" + _HELP
        selected = list(kinds)
        if not selected:
            preference["enabled"] = False
            preference["kinds"] = []
            self.store.set_setting(self.SETTING, state)
            return "已取消你在当前会话的全部订阅。"
        remaining = [kind for kind in preference.get("kinds", []) if kind not in selected]
        preference["kinds"] = remaining
        if isinstance(preference.get("kind_states"), dict):
            for kind in selected:
                preference["kind_states"].pop(kind, None)
        if not remaining:
            preference["enabled"] = False
        self.store.set_setting(self.SETTING, state)
        removed = "、".join(KINDS[kind] for kind in selected)
        return f"已取消：{removed}。剩余：" + ("、".join(KINDS[kind] for kind in remaining) or "无")

    def _status(self, target: str) -> str:
        state = self._state()
        preference = state["targets"].get(target, {})
        if not preference.get("enabled"):
            return "你在当前会话尚未开通订阅。\n" + _HELP
        kinds = active_kinds(preference)
        statuses = kind_states(preference, kinds)
        delivered = sum(1 for record in state["delivered"].values() if record.get("target") == target)
        lines = [
            f"已订阅更新通知：{'、'.join(KINDS[kind] for kind in kinds)}（已推送 {delivered} 条）",
            "💡 活动到期前 24 小时提醒请用 /妮姬 日程 订阅；取消请发 /妮姬 新闻 取消订阅 [类型]。",
        ]
        for kind in kinds:
            k_state = statuses[kind]
            reason = self.catalog.last_unavailable.get(kind, "")
            if k_state == KIND_STATE_UNINITIALIZED:
                lines.append(f"{KINDS[kind]}暂未获取到最新列表，恢复后只通知之后的新内容。")
            elif reason or k_state == KIND_STATE_UNAVAILABLE:
                lines.append(f"{KINDS[kind]}目前暂不可用，稍后恢复后会继续推送更新。")
        return "\n".join(lines)

    def plan(self, records=(), deadlines=(), *, now=None) -> list[PlannedPush]:
        current = aware(now or self._clock())
        state = self._state()
        enabled = {
            target: preference
            for target, preference in state["targets"].items()
            if preference.get("enabled") and preference.get("kinds")
        }
        if not enabled:
            return []
        snapshot = read_snapshot(self.catalog, now=current)
        pushes: list[PlannedPush] = []
        state_dirty = False
        for target, preference in enabled.items():
            updates, changed = select_updates(preference, snapshot, now=current)
            state_dirty |= changed
            for item in updates:
                push = PlannedPush(
                    target=target,
                    entity_id=item.baseline_key,
                    version=item.version,
                    push_type="feed",
                    text=f"【{KINDS[item.kind]}】{item.title}\n{item.url}",
                    reminder_hour=None,
                )
                if push.key not in state["delivered"] and push.key not in state["dispatch_intents"]:
                    pushes.append(push)

        if state_dirty:
            self.store.set_setting(self.SETTING, state)
        return pushes

    async def dispatch_due(self, sender, *, now=None) -> dict[str, int]:
        """仅当存在订阅时才读取来源并发送；发送器逐条标记结果。"""
        if not any(
            item.get("enabled") and item.get("kinds")
            for item in self._state()["targets"].values()
        ):
            return {"succeeded": 0, "failed": 0, "unknown": 0}

        current = aware(now or self._clock())
        await self.catalog.refresh(now=current)

        async def send(target: str, text: str) -> bool:
            preference = self._state()["targets"].get(target, {})
            if not preference.get("enabled"):
                return False
            prefix = text.split("\n", 1)[0]
            for label, kind in _LABEL_TO_KIND.items():
                if prefix.startswith(label) and kind not in (preference.get("kinds") or ()):
                    return False
            try:
                conversation, actor, private = json.loads(target)
            except (TypeError, ValueError):
                return False
            return await sender(conversation, actor, bool(private), text)

        return await self.dispatch((), (), send, now=current)


__all__ = [
    "AnnouncementCatalog",
    "FeedCatalog",
    "FeedItem",
    "FeedSubscriptions",
    "FeedUnavailable",
    "KIND_STATE_INITIALIZED",
    "KIND_STATE_UNAVAILABLE",
    "KIND_STATE_UNINITIALIZED",
    "KINDS",
    "ScheduleCatalog",
    "VideoCatalog",
]
