# SPDX-License-Identifier: GPL-3.0-or-later
"""同一份 Web 同步器请求映射，不参与鉴权或账号读取。"""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any

from ...features.sync.calculator import SyncPlanner, SyncRequest, SyncResult, render_sync_plan
from ...features.sync.outpost import AccountSyncContext


def sync_tables_from(toolbox: Any) -> SyncPlanner:
    """保留未注入规划器的旧装配入口；只投影两张静态表。"""
    return SyncPlanner(getattr(toolbox, "sync_table", None), getattr(toolbox, "outpost_table", None))


def sync_request_from_body(
    body: Mapping[str, Any],
    *,
    allow_academy_class: bool = False,
    account: AccountSyncContext | None = None,
) -> SyncRequest:
    def mapping(key: str) -> Mapping[str, Any] | None:
        value = body.get(key)
        return value if isinstance(value, Mapping) else None

    current = body.get("current", "")
    inventory = body.get("inventory")
    outpost_level = body.get("outpost_level")
    academy_class = body.get("academy_class") if allow_academy_class else None
    if account is not None:
        if current in (None, "") and account.synchro_level is not None:
            current = account.synchro_level
        if not inventory:
            inventory = account.inventory
        if outpost_level in (None, "") and account.outpost_level is not None:
            outpost_level = account.outpost_level
        if body.get("academy_boosts") is None and academy_class in (None, ""):
            academy_class = account.academy_class

    # 与原端点一致：先判断原始值再过滤。比如 truthy 的非对象库存不读取默认，
    # 显式 {} 可补库存，非法但非 None 的 boosts 也不触发课堂默认补值。
    return SyncRequest(
        current=current,
        target=body.get("target", ""),
        inventory=inventory if isinstance(inventory, Mapping) else {},
        production=mapping("production"),
        outpost_level=outpost_level,
        academy_boosts=mapping("academy_boosts"),
        academy_class=academy_class,
        hourly_override=mapping("hourly_override"),
        cases=mapping("cases"),
        wipeout_count=body.get("wipeout_count", 1),
        extra_daily=mapping("extra_daily"),
        manual_costs=mapping("manual_costs"),
    )


def sync_response_payload(result: SyncResult) -> dict[str, Any]:
    return {
        "ok": True,
        "plan": result.plan.to_dict(),
        "outpost": result.outpost,
        "text": render_sync_plan(result.plan),
    }
