# SPDX-License-Identifier: GPL-3.0-or-later
"""订阅基线、恢复状态与投递资格；不直接查询来源或写入存储。"""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
from typing import Any, Iterable, Mapping

from .delivery import aware
from .feed_catalog import KINDS, FeedItem, FeedSnapshot

KIND_STATE_UNINITIALIZED = "uninitialized"
KIND_STATE_INITIALIZED = "initialized"
KIND_STATE_UNAVAILABLE = "initialized_unavailable"
VALID_KIND_STATES = frozenset(
    {KIND_STATE_UNINITIALIZED, KIND_STATE_INITIALIZED, KIND_STATE_UNAVAILABLE}
)
_HISTORY_RECOVERY_DAYS = 14


def active_kinds(preference: Mapping[str, Any]) -> list[str]:
    return [kind for kind in preference.get("kinds", []) if kind in KINDS]


def kind_states(preference: Mapping[str, Any], kinds: Iterable[str]) -> dict[str, str]:
    """已开通但没有 kind_states 的 v1 记录沿用已初始化语义。"""
    raw = _mapping(preference.get("kind_states"))
    result: dict[str, str] = {}
    for kind in kinds:
        state = raw.get(kind)
        result[kind] = state if isinstance(state, str) and state in VALID_KIND_STATES else KIND_STATE_INITIALIZED
    return result


def _mapping(value: Any) -> Mapping[Any, Any]:
    return value if isinstance(value, Mapping) else {}


def _observed_state(previous: str, unavailable: bool) -> str:
    if not unavailable:
        return KIND_STATE_INITIALIZED
    if previous == KIND_STATE_UNINITIALIZED:
        return KIND_STATE_UNINITIALIZED
    return KIND_STATE_UNAVAILABLE


def _seed_baseline(baseline: dict[str, int], items: Iterable[FeedItem]) -> None:
    for item in items:
        key = item.baseline_key
        if item.version > int(baseline.get(key, 0) or 0):
            baseline[key] = item.version


def merge_subscription(
    existing: Mapping[str, Any],
    selected: Iterable[str],
    snapshot: FeedSnapshot,
    *,
    now: datetime,
) -> tuple[dict[str, Any], tuple[str, ...]]:
    """激活选择的类型；已激活类型仅更新来源状态，不抬高通知基线。"""
    now_iso = now.astimezone(timezone.utc).isoformat()
    active = active_kinds(existing) if existing.get("enabled") else []
    merged = list(dict.fromkeys([*active, *selected]))
    previous_states = kind_states(existing, active)
    previous_times = _mapping(existing.get("kind_subscribed_at"))
    baseline = {
        str(key): version
        for key, version in _mapping(existing.get("baseline")).items()
        if str(key).split(":", 1)[0] in merged and isinstance(version, int) and not isinstance(version, bool)
    }
    states: dict[str, str] = {}
    times: dict[str, str] = {}
    pending: list[str] = []
    for kind in merged:
        times[kind] = (
            str(previous_times.get(kind) or existing.get("subscribed_at") or now_iso)
            if kind in previous_states else now_iso
        )
        # 已退订类型即使还留有版本记录，也要从重新订阅时的快照开始。
        previous = previous_states.get(kind, KIND_STATE_UNINITIALIZED)
        current = _observed_state(previous, kind in snapshot.unavailable)
        states[kind] = current
        if current == KIND_STATE_UNINITIALIZED:
            pending.append(kind)
        elif current == KIND_STATE_INITIALIZED and previous == KIND_STATE_UNINITIALIZED:
            _seed_baseline(baseline, snapshot.items_by_kind.get(kind, ()))

    return {
        "enabled": True,
        "kinds": merged,
        "subscribed_at": str(existing.get("subscribed_at") or now_iso),
        "kind_subscribed_at": times,
        "kind_states": states,
        "baseline": baseline,
    }, tuple(pending)


def select_updates(
    preference: dict[str, Any],
    snapshot: FeedSnapshot,
    *,
    now: datetime,
) -> tuple[list[FeedItem], bool]:
    """维护当前目标的来源状态，返回候选；发送时才由投递层去重和记账。"""
    kinds = active_kinds(preference)
    states = kind_states(preference, kinds)
    baseline = preference.setdefault("baseline", {})
    if not isinstance(baseline, dict):
        baseline = {}
        preference["baseline"] = baseline
    times = _mapping(preference.get("kind_subscribed_at"))
    default_start = aware(preference.get("subscribed_at") or now.isoformat())
    archive_floor = now - timedelta(days=_HISTORY_RECOVERY_DAYS)
    updates: list[FeedItem] = []
    for kind in kinds:
        previous = states[kind]
        current = _observed_state(previous, kind in snapshot.unavailable)
        states[kind] = current
        if current != KIND_STATE_INITIALIZED:
            continue
        entries = snapshot.items_by_kind.get(kind, ())
        if previous == KIND_STATE_UNINITIALIZED:
            # 首次获得快照只建基线；恢复一个已初始化来源时则保留原基线并继续投递。
            _seed_baseline(baseline, entries)
            continue
        floor = max(archive_floor, aware(times.get(kind) or default_start))
        for item in entries:
            known = baseline.get(item.baseline_key)
            if known is not None:
                if item.version <= known:
                    continue
            elif aware(item.published_at) < floor:
                continue
            updates.append(item)

    changed = preference.get("kind_states") != states
    if changed:
        preference["kind_states"] = states
    return updates, changed
