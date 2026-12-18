from __future__ import annotations

from dataclasses import replace
from datetime import date
from pathlib import Path

import pytest

from astrbot_plugin_nikke.features.sync.calculator import (
    DirectSyncRequest,
    SyncLevelInputError,
    SyncPlanner,
    SyncRequest,
    render_sync_plan,
)
from astrbot_plugin_nikke.features.sync.cost_table import RESOURCES, SyncCostTable
from astrbot_plugin_nikke.features.sync.outpost import OutpostRateTable
from astrbot_plugin_nikke.integrations.web.sync_api import sync_request_from_body, sync_response_payload


NOW = date(2026, 12, 18)
DATA = Path(__file__).resolve().parents[1] / "assets" / "data"


@pytest.fixture
def planner() -> SyncPlanner:
    return SyncPlanner(
        SyncCostTable.from_file(DATA / "sync_level_costs.json"),
        OutpostRateTable.from_file(DATA / "outpost_rates.json"),
    )


def test_explicit_daily_production_even_zero_takes_precedence(planner: SyncPlanner) -> None:
    request = SyncRequest(
        current=228, target=230, inventory={}, outpost_level=220,
        cases={"core_dust": {"2H": "1"}}, wipeout_count=0,
    )
    default = planner.plan(request, today=NOW)
    explicit = planner.plan(replace(request, production={"core_dust": 0}), today=NOW)
    assert default.outpost and default.plan.case_yields
    assert default.outpost["case_hours"]["core_dust"] == 2
    assert default.outpost["case_yields"]["core_dust"] > 0
    assert explicit.outpost == default.outpost
    assert all(item.production == 0 for item in explicit.plan.resources)
    assert list(sync_response_payload(explicit)) == ["ok", "plan", "outpost", "text"]


def test_direct_manual_uses_own_field_validation_and_result_shape(planner: SyncPlanner) -> None:
    args = {"current": "xx", "target": "230", "inventory": {"core_dust": False}}
    with pytest.raises(SyncLevelInputError, match="当前等级"):
        planner.plan_direct(DirectSyncRequest(**args, production={}), today=NOW)
    with pytest.raises(SyncLevelInputError, match="芯尘库存"):
        planner.plan(SyncRequest(**args), today=NOW)
    plan = planner.plan_direct(
        DirectSyncRequest(current=228, target=230, inventory={}, production=dict.fromkeys(RESOURCES, 10),
                          manual_costs=dict.fromkeys(RESOURCES, 30)),
        today=NOW,
    )
    assert plan.table is None
    assert plan.direct_inventory is None
    assert plan.overall_days == 3 and plan.eta == date(2026, 12, 21)
    assert "手工填写的升级消耗" in render_sync_plan(plan)


def test_workspace_defaults_keep_original_raw_field_distinctions(planner: SyncPlanner) -> None:
    snapshot = planner.account_context({
        "outpost": {
            "synchro_level": 228, "outpost_battle_level": 220, "tactic_academy_class": 8000,
        },
        "basic": {"currencies": [{"type": 3000, "value": 31}]},
    })
    body = {"current": None, "target": 230, "inventory": {}, "outpost_level": "", "academy_boosts": None}
    parsed = sync_request_from_body(body, allow_academy_class=True, account=snapshot)
    assert (parsed.current, parsed.outpost_level, parsed.academy_class) == (228, 220, 8000)
    assert parsed.inventory == snapshot.inventory
    assert body["inventory"] == {}

    overridden = sync_request_from_body(
        dict(body, inventory=["truthy but not a mapping"], outpost_level=0,
             current=0, academy_boosts="invalid but present", use_account=True),
        allow_academy_class=True, account=snapshot,
    )
    assert overridden.inventory == {}
    assert overridden.current == overridden.outpost_level == 0
    assert overridden.academy_class is None and overridden.academy_boosts is None

    public = sync_request_from_body({"academy_class": 4100, "use_account": True})
    assert public.academy_class is None and public.inventory == {}


def test_account_snapshot_without_outpost_stays_direct_zero(planner: SyncPlanner) -> None:
    snapshot = planner.account_context({
        "outpost": {"synchro_level": 228},
        "basic": {"currencies": [{"type": 2000, "value": 31}]},
    })
    plan = planner.account_target(snapshot, 230, today=NOW)
    assert plan.outpost_level is None and plan.direct_inventory is None
    assert all(item.production == 0 for item in plan.resources)
    assert plan.resources[1].stock == 31
