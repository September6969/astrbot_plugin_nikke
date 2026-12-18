# SPDX-License-Identifier: GPL-3.0-or-later
"""同步器等级计算（12）：按资源到齐天数取最大，给出日期、瓶颈与前哨/资源箱规划。"""

from __future__ import annotations

import math
from dataclasses import dataclass
from datetime import date, datetime, timedelta, timezone
from typing import Any, Mapping, TypedDict

from .cost_table import RESOURCES, RESOURCE_LABELS, SyncCostTable, SyncCostTableError
from .outpost import (
    AccountSyncContext,
    OutpostRateTable,
    calculate_case_yields,
    calculate_daily_production,
    extract_account_sync_context,
    infer_academy_boosts,
)

CST = timezone(timedelta(hours=8))


class SyncLevelInputError(ValueError):
    """同步器计算的用户输入非法。"""


@dataclass(frozen=True, slots=True)
class ResourcePlan:
    """单项资源的库存、产量与到齐天数。"""

    resource: str
    label: str
    required: int
    stock: int
    production: float
    days: int | None
    status: str
    missing: int

    def to_dict(self) -> dict[str, Any]:
        return {
            "resource": self.resource,
            "label": self.label,
            "required": self.required,
            "stock": self.stock,
            "production": self.production,
            "days": self.days,
            "status": self.status,
            "missing": self.missing,
        }


@dataclass(frozen=True, slots=True)
class SyncLevelPlan:
    """一次同步器升级规划。"""

    current: int
    target: int
    required: Mapping[str, int]
    resources: tuple[ResourcePlan, ...]
    overall_days: int | None
    eta: date | None
    bottlenecks: tuple[str, ...]
    table: SyncCostTable | None
    note: str = ""
    cost_source: str = ""
    gainable_levels: int | None = None
    reachable_level: int | None = None
    direct_inventory: Mapping[str, int] | None = None
    case_yields: Mapping[str, int] | None = None
    outpost_level: int | None = None
    wipeout_count: int | None = None
    extra_daily: Mapping[str, float] | None = None
    gainable_without_cases: int | None = None
    reachable_without_cases: int | None = None
    next_level_cost: Mapping[str, int] | None = None
    next_level_missing: Mapping[str, int] | None = None
    rate_note: str = ""

    def to_dict(self) -> dict[str, Any]:
        return {
            "current": self.current,
            "target": self.target,
            "required": dict(self.required),
            "resources": [item.to_dict() for item in self.resources],
            "overall_days": self.overall_days,
            "eta": self.eta.isoformat() if self.eta else None,
            "bottlenecks": list(self.bottlenecks),
            "cost_source": self.cost_source,
            "note": self.note,
            "gainable_levels": self.gainable_levels,
            "reachable_level": self.reachable_level,
            "gainable_without_cases": self.gainable_without_cases,
            "reachable_without_cases": self.reachable_without_cases,
            "direct_inventory": dict(self.direct_inventory) if self.direct_inventory is not None else None,
            "case_yields": dict(self.case_yields) if self.case_yields is not None else None,
            "outpost_level": self.outpost_level,
            "wipeout_count": self.wipeout_count,
            "extra_daily": dict(self.extra_daily) if self.extra_daily is not None else None,
            "next_level_cost": dict(self.next_level_cost) if self.next_level_cost is not None else None,
            "next_level_missing": dict(self.next_level_missing) if self.next_level_missing is not None else None,
            "rate_note": self.rate_note,
        }


@dataclass(frozen=True, slots=True, kw_only=True)
class SyncRequest:
    """前哨/资源箱规划的值对象；字段按原计算顺序校验。"""

    current: object
    target: object
    inventory: Mapping[str, Any] | None
    production: Mapping[str, Any] | None = None
    outpost_level: object = None
    academy_boosts: Mapping[str, Any] | None = None
    academy_class: object = None
    hourly_override: Mapping[str, Any] | None = None
    cases: Mapping[str, Any] | None = None
    wipeout_count: object = 1
    extra_daily: Mapping[str, Any] | None = None
    manual_costs: Mapping[str, Any] | None = None


@dataclass(frozen=True, slots=True, kw_only=True)
class DirectSyncRequest:
    """显式日产模式，不再派生前哨、资源箱与直接库存统计。"""

    current: object
    target: object
    inventory: Mapping[str, Any]
    production: Mapping[str, Any]
    manual_costs: Mapping[str, Any] | None = None


class SyncOutpostDetails(TypedDict):
    outpost_level: int
    hourly: dict[str, float]
    base_daily: dict[str, float]
    academy_boosts: dict[str, float]
    academy_note: str
    estimated_above_400: bool
    rate_note: str
    case_hours: dict[str, int]
    case_yields: dict[str, int]
    wipeout_count: int
    extra_daily: dict[str, float]
    total_daily: dict[str, float]


@dataclass(frozen=True, slots=True)
class SyncResult:
    plan: SyncLevelPlan
    outpost: SyncOutpostDetails | None


def _amount(value: Any, field: str) -> int:
    if isinstance(value, bool):
        raise SyncLevelInputError(f"{field} 必须是非负整数")
    if isinstance(value, str) and value.strip().isascii() and value.strip().isdigit():
        value = int(value.strip())
    if not isinstance(value, int) or value < 0:
        raise SyncLevelInputError(f"{field} 必须是非负整数")
    return value


def _opt_amount(mapping: Mapping[str, Any], key: str, field: str) -> int:
    raw = mapping.get(key, 0)
    if raw is None or raw == "":
        return 0
    return _amount(raw, field)


def _daily(value: Any, field: str) -> float:
    if isinstance(value, bool):
        raise SyncLevelInputError(f"{field} 必须是每天的数量")
    if value is None or value == "":
        return 0.0
    try:
        parsed = float(value)
    except (TypeError, ValueError) as exc:
        raise SyncLevelInputError(f"{field} 必须是每天的数量") from exc
    if not math.isfinite(parsed) or parsed < 0:
        raise SyncLevelInputError(f"{field} 必须是非负有限数")
    return parsed


def _level(value: Any, field: str) -> int:
    if isinstance(value, bool):
        raise SyncLevelInputError(f"{field} 必须是整数等级")
    if isinstance(value, str) and value.strip().isascii() and value.strip().isdigit():
        value = int(value.strip())
    if not isinstance(value, int) or not 1 <= value <= 2000:
        raise SyncLevelInputError(f"{field} 必须是 1–2000 的整数")
    return value


def calculate_sync_plan(
    *,
    current: Any,
    target: Any,
    inventory: Mapping[str, Any],
    production: Mapping[str, Any],
    table: SyncCostTable | None,
    manual_costs: Mapping[str, Any] | None = None,
    today: date | datetime | None = None,
    timezone_offset_hours: int = 8,
    direct_inventory: Mapping[str, int] | None = None,
    case_yields: Mapping[str, int] | None = None,
    outpost_level: int | None = None,
    wipeout_count: int | None = None,
    extra_daily: Mapping[str, float] | None = None,
    rate_note: str = "",
) -> SyncLevelPlan:
    """计算升到目标等级所需天数、预计日期与瓶颈资源。

    - 每项资源到齐天数 = ceil(缺口 / 日产量)，库存足够时为 0；
    - 日产量为 0 且有缺口时该资源不可达，整体日期为“无法估算”；
    - 整体天数取各资源的**最大值**，瓶颈为达到最大天数的资源。
    """
    current_level = _level(current, "当前等级")
    target_level = _level(target, "目标等级")
    if target_level <= current_level:
        raise SyncLevelInputError("目标等级必须高于当前等级")
    if not isinstance(inventory, Mapping) or not isinstance(production, Mapping):
        raise SyncLevelInputError("库存与产量必须是资源映射")
    if manual_costs is not None:
        if not isinstance(manual_costs, Mapping):
            raise SyncLevelInputError("手工成本必须是三项资源的累计消耗")
        required = {
            resource: _amount(manual_costs.get(resource), f"{RESOURCE_LABELS[resource]}累计成本")
            for resource in RESOURCES
        }
        cost_source = "手工填写的升级消耗"
        cost_table = None
    else:
        if table is None:
            raise SyncLevelInputError(
                "暂未加载同步器等级表，可改用手工模式计算。"
            )
        try:
            required = table.cost_between(current_level, target_level)
        except SyncCostTableError as exc:
            raise SyncLevelInputError(str(exc)) from exc
        cost_source = table.label
        cost_table = table

    stocks = {resource: _opt_amount(inventory, resource, f"{RESOURCE_LABELS[resource]}库存") for resource in RESOURCES}
    rates = {resource: _daily(production.get(resource, 0), f"{RESOURCE_LABELS[resource]}日产量") for resource in RESOURCES}

    plans: list[ResourcePlan] = []
    for resource in RESOURCES:
        need = required[resource]
        stock = stocks[resource]
        rate = rates[resource]
        missing = max(0, need - stock)
        if missing == 0:
            days: int | None = 0
            status = "已足够"
        elif rate <= 0:
            days = None
            status = "未填日产"
        else:
            days = int(math.ceil(missing / rate))
            status = "需积累"
        plans.append(
            ResourcePlan(
                resource=resource,
                label=RESOURCE_LABELS[resource],
                required=need,
                stock=stock,
                production=rate,
                days=days,
                status=status,
                missing=missing,
            )
        )

    reachable = [item.days for item in plans if item.days is not None]
    if any(item.days is None for item in plans):
        overall: int | None = None
        bottlenecks = tuple(item.label for item in plans if item.days is None)
        note = "有缺口资源未设置日产量，暂时无法估算到达日期。"
    else:
        overall = max(reachable, default=0)
        bottlenecks = tuple(item.label for item in plans if item.days == overall) if overall > 0 else ()
        note = ""

    base = _as_date(today, timezone_offset_hours)
    eta = base + timedelta(days=overall) if overall is not None else None
    gained: int | None = None
    reachable_level: int | None = None
    gained_direct: int | None = None
    reachable_direct: int | None = None
    next_cost: dict[str, int] | None = None
    next_missing: dict[str, int] | None = None
    if cost_table is not None:
        gained, reachable_level, _ = cost_table.gainable_levels(current_level, stocks)
        if direct_inventory is not None:
            direct_stocks = {
                res: _opt_amount(direct_inventory, res, f"{RESOURCE_LABELS[res]}直接库存")
                for res in RESOURCES
            }
            gained_direct, reachable_direct, _ = cost_table.gainable_levels(current_level, direct_stocks)
        next_cost = cost_table.next_level_cost(current_level)
        if next_cost is not None:
            next_missing = {
                res: max(0, next_cost[res] - stocks.get(res, 0))
                for res in RESOURCES
            }
    return SyncLevelPlan(
        current=current_level,
        target=target_level,
        required=dict(required),
        resources=tuple(plans),
        overall_days=overall,
        eta=eta,
        bottlenecks=bottlenecks,
        table=cost_table,
        note=note,
        cost_source=cost_source,
        gainable_levels=gained,
        reachable_level=reachable_level,
        direct_inventory=dict(direct_inventory) if direct_inventory is not None else None,
        case_yields=dict(case_yields) if case_yields is not None else None,
        outpost_level=outpost_level,
        wipeout_count=wipeout_count,
        extra_daily=dict(extra_daily) if extra_daily is not None else None,
        gainable_without_cases=gained_direct,
        reachable_without_cases=reachable_direct,
        next_level_cost=next_cost,
        next_level_missing=next_missing,
        rate_note=rate_note,
    )


@dataclass(frozen=True, slots=True)
class SyncPlanner:
    """同步规划的单一入口；只持有两张静态表，不负责取账号或投递。"""

    cost_table: SyncCostTable | None
    outpost_table: OutpostRateTable | None

    def plan(
        self, request: SyncRequest, *, today: date | datetime | None = None
    ) -> SyncResult:
        """合并前哨、箱子、直接库存和手工输入后执行规划。"""
        production = request.production
        direct_inv = {
            res: _opt_amount(request.inventory or {}, res, f"{RESOURCE_LABELS[res]}库存")
            for res in RESOURCES
        }
        has_explicit_prod = isinstance(production, Mapping) and any(
            production.get(res) not in (None, "") for res in RESOURCES
        )
        outpost_meta: SyncOutpostDetails | None = None
        case_yields: dict[str, int] | None = None
        wipeout_used: int | None = None
        extra_used: dict[str, float] | None = None
        resolved_outpost_level: int | None = None
        rate_note = ""
        total_inv: dict[str, int] = dict(direct_inv)

        if request.outpost_level not in (None, "") and self.outpost_table is not None:
            try:
                inferred_boosts, academy_note = infer_academy_boosts(request.academy_class)
                rate_result = self.outpost_table.hourly_rates(
                    request.outpost_level,
                    academy_boosts=(
                        request.academy_boosts if request.academy_boosts is not None else inferred_boosts
                    ),
                    academy_note=academy_note,
                    hourly_override=request.hourly_override,
                )
                case_yields, case_hours = calculate_case_yields(
                    request.cases if isinstance(request.cases, Mapping) else None,
                    rate_result.hourly,
                )
                for res in RESOURCES:
                    total_inv[res] = direct_inv[res] + case_yields[res]
                daily_prod, wipeout_used, extra_used = calculate_daily_production(
                    hourly_rates=rate_result.hourly,
                    wipeout_count=request.wipeout_count,
                    extra_daily=request.extra_daily,
                )
            except SyncCostTableError as exc:
                raise SyncLevelInputError(str(exc)) from exc

            resolved_outpost_level = rate_result.outpost_level
            rate_note = rate_result.rate_note
            if not has_explicit_prod:
                production = daily_prod
            outpost_meta = {
                "outpost_level": rate_result.outpost_level,
                "hourly": rate_result.hourly,
                "base_daily": rate_result.base_daily,
                "academy_boosts": rate_result.academy_boosts,
                "academy_note": rate_result.academy_note,
                "estimated_above_400": rate_result.estimated_above_400,
                "rate_note": rate_result.rate_note,
                "case_hours": case_hours,
                "case_yields": case_yields,
                "wipeout_count": wipeout_used,
                "extra_daily": extra_used,
                "total_daily": daily_prod,
            }
        elif isinstance(request.cases, Mapping):
            raise SyncLevelInputError("折算背包资源箱需要提供前哨基地等级与前哨产量表")

        plan = calculate_sync_plan(
            current=request.current,
            target=request.target,
            inventory=total_inv,
            production=production or {res: 0 for res in RESOURCES},
            table=self.cost_table if not request.manual_costs else None,
            manual_costs=request.manual_costs if isinstance(request.manual_costs, Mapping) else None,
            today=today,
            direct_inventory=direct_inv,
            case_yields=case_yields,
            outpost_level=resolved_outpost_level,
            wipeout_count=wipeout_used,
            extra_daily=extra_used,
            rate_note=rate_note,
        )
        return SyncResult(plan, outpost_meta)

    def plan_direct(
        self, request: DirectSyncRequest, *, today: date | datetime | None = None
    ) -> SyncLevelPlan:
        """保持显式生产模式的验证顺序与返回字段。"""
        return calculate_sync_plan(
            current=request.current,
            target=request.target,
            inventory=request.inventory,
            production=request.production,
            table=self.cost_table if request.manual_costs is None else None,
            manual_costs=request.manual_costs,
            today=today,
        )

    def account_context(self, profile: Mapping[str, Any] | None) -> AccountSyncContext:
        return extract_account_sync_context(profile, self.outpost_table, self.cost_table)

    def account_target(
        self, snapshot: AccountSyncContext, target: object, *, today: date | datetime | None = None
    ) -> SyncLevelPlan:
        """已取账号快照的自动目标规划；缺前哨时沿用零日产。"""
        if snapshot.outpost_rates is None:
            return self.plan_direct(
                DirectSyncRequest(
                    current=snapshot.synchro_level,
                    target=target,
                    inventory=snapshot.inventory,
                    production={res: 0 for res in RESOURCES},
                ),
                today=today,
            )
        return self.plan(
            SyncRequest(
                current=snapshot.synchro_level,
                target=target,
                inventory=snapshot.inventory,
                outpost_level=snapshot.outpost_level,
                academy_class=snapshot.academy_class,
            ),
            today=today,
        ).plan


def plan_sync_from_inputs(
    *,
    current: Any,
    target: Any,
    inventory: Mapping[str, Any] | None,
    production: Mapping[str, Any] | None = None,
    outpost_level: Any = None,
    academy_boosts: Mapping[str, Any] | None = None,
    academy_class: Any = None,
    hourly_override: Mapping[str, Any] | None = None,
    cases: Mapping[str, Any] | None = None,
    wipeout_count: Any = 1,
    extra_daily: Mapping[str, Any] | None = None,
    manual_costs: Mapping[str, Any] | None = None,
    table: SyncCostTable | None,
    outpost_table: OutpostRateTable | None,
    today: date | datetime | None = None,
) -> tuple[SyncLevelPlan, dict[str, Any] | None]:
    """统一执行网页端与机器人的高级同步器计算（支持前哨基地、资源箱与额外日收益）。"""
    result = SyncPlanner(table, outpost_table).plan(
        SyncRequest(
            current=current,
            target=target,
            inventory=inventory,
            production=production,
            outpost_level=outpost_level,
            academy_boosts=academy_boosts,
            academy_class=academy_class,
            hourly_override=hourly_override,
            cases=cases,
            wipeout_count=wipeout_count,
            extra_daily=extra_daily,
            manual_costs=manual_costs,
        ),
        today=today,
    )
    return result.plan, dict(result.outpost) if result.outpost is not None else None


def _as_date(value: date | datetime | None, offset_hours: int) -> date:
    if value is None:
        return datetime.now(timezone(timedelta(hours=offset_hours))).date()
    if isinstance(value, datetime):
        if value.tzinfo is None:
            raise SyncLevelInputError("当前时间必须包含明确时区")
        return value.astimezone(timezone(timedelta(hours=offset_hours))).date()
    if isinstance(value, date):
        return value
    raise SyncLevelInputError("当前日期格式无效")


def _format_num(value: float | int) -> str:
    """格式化数量/日产量：大数一律千分位整数，绝不输出科学计数法。"""
    if isinstance(value, int):
        return f"{value:,}"
    if not math.isfinite(value):
        return "0"
    if abs(value) >= 1000 or value.is_integer():
        return f"{int(round(value)):,}"
    return f"{value:,.1f}"


def render_sync_plan(plan: SyncLevelPlan) -> str:
    """渲染清晰易读的同步器升级规划文本（结论前置、无科学计数法与审计术语）。"""
    lines = [f"【同步器规划】Lv.{plan.current} → Lv.{plan.target}"]
    if plan.overall_days is None:
        lines.append(f"预计耗时：暂无法估算（{'、'.join(plan.bottlenecks)} 未填日产）")
    elif plan.overall_days == 0:
        lines.append("预计耗时：资源已够，现在就能直接升！")
    else:
        eta_text = plan.eta.isoformat() if plan.eta else ""
        lines.append(f"预计耗时：约 {plan.overall_days} 天（预计 {eta_text} 达成）")
        if plan.bottlenecks:
            lines.append("卡点资源：" + "、".join(plan.bottlenecks))

    if plan.reachable_level is not None and plan.gainable_levels is not None:
        extra = ""
        if (
            plan.gainable_without_cases is not None
            and plan.reachable_without_cases is not None
            and plan.gainable_without_cases != plan.gainable_levels
        ):
            extra = f"（不开箱子可到 Lv.{plan.reachable_without_cases}）"
        lines.append(
            f"当前库存可立即升至：Lv.{plan.reachable_level}（+{plan.gainable_levels} 级）{extra}"
        )

    if plan.table is None:
        lines.append("（按手工填写的升级消耗计算）")
    if plan.rate_note:
        lines.append(f"说明：{plan.rate_note}")

    lines.append("")
    if plan.outpost_level is not None:
        wipe = f" · 含每日 {plan.wipeout_count} 次歼灭" if plan.wipeout_count is not None else ""
        lines.append(f"资源明细（前哨 Lv.{plan.outpost_level}{wipe}）：")
    else:
        lines.append("资源明细：")

    for item in plan.resources:
        stock_detail = f"现有 {item.stock:,}"
        if plan.case_yields and plan.direct_inventory is not None:
            c_val = plan.case_yields.get(item.resource, 0)
            d_val = plan.direct_inventory.get(item.resource, 0)
            if c_val > 0:
                stock_detail = f"现有 {item.stock:,}（直存 {d_val:,} + 箱子 {c_val:,}）"
        if item.missing == 0:
            lines.append(f"• {item.label}：需 {item.required:,}｜{stock_detail}（已足够）")
        elif item.days is None:
            lines.append(f"• {item.label}：需 {item.required:,}｜{stock_detail}｜还差 {item.missing:,}（未填日产）")
        else:
            lines.append(
                f"• {item.label}：需 {item.required:,}｜{stock_detail}｜"
                f"还差 {item.missing:,}｜日产 {_format_num(item.production)}（约 {item.days} 天）"
            )

    if plan.note:
        lines.extend(("", plan.note))
    return "\n".join(lines)


def render_sync_overview(ctx: AccountSyncContext, table: SyncCostTable | None) -> str:
    """渲染 `/妮姬 同步器` 账号概览。"""
    if ctx.synchro_level is None:
        return "暂时没读到你的同步器等级，请稍后再试，或发送 /妮姬 同步器 计算 <当前> <目标> 手动查看消耗。"
    lines = [f"【同步器概览】当前 Lv.{ctx.synchro_level}"]
    if ctx.outpost_level is not None:
        lines.append(f"前哨基地：Lv.{ctx.outpost_level}（{ctx.academy_note}）")
    lines.append(
        "当前直存："
        + "｜".join(f"{RESOURCE_LABELS[r]} {ctx.inventory.get(r, 0):,}" for r in RESOURCES)
    )
    if ctx.outpost_rates is not None:
        daily = {
            r: ctx.outpost_rates.hourly[r] * 26.0
            for r in RESOURCES
        }
        lines.append(
            "预估日产："
            + "｜".join(f"{RESOURCE_LABELS[r]} {_format_num(round(daily[r]))}" for r in RESOURCES)
            + "（含每日 1 次免费歼灭）"
        )
        if ctx.outpost_rates.estimated_above_400 and ctx.outpost_rates.rate_note:
            lines.append(f"说明：{ctx.outpost_rates.rate_note}")
    if table is not None and ctx.gainable_levels is not None and ctx.reachable_level is not None:
        lines.append(f"现在就能升：+{ctx.gainable_levels} 级（可升到 Lv.{ctx.reachable_level}）")
        if ctx.next_level_cost is not None:
            lines.append(
                f"升至 Lv.{ctx.synchro_level + 1} 还需："
                + "｜".join(f"{RESOURCE_LABELS[r]} {ctx.next_level_cost[r]:,}" for r in RESOURCES)
            )
    suggested = ((ctx.synchro_level // 10) + 1) * 10
    if suggested <= ctx.synchro_level:
        suggested = ctx.synchro_level + 10
    lines.extend(
        (
            "",
            f"试试发送：/妮姬 同步器 计算 {suggested} ｜ /妮姬 同步器 可升",
            "💡 想算背包资源箱或调整每日歼灭次数，请用 /妮姬 工作台。",
        )
    )
    return "\n".join(lines)


def render_gainable_report(ctx: AccountSyncContext, table: SyncCostTable) -> str:
    """渲染 `/妮姬 同步器 可升` 即时可升级分析报告。"""
    if ctx.synchro_level is None:
        return "暂时没读到你的同步器等级，暂时无法计算当前可升几级。"
    gained = ctx.gainable_levels or 0
    reachable = ctx.reachable_level or ctx.synchro_level
    remaining = ctx.remaining_inventory or ctx.inventory
    lines = [
        f"【同步器即时可升】当前 Lv.{ctx.synchro_level}",
        "当前直存："
        + "｜".join(f"{RESOURCE_LABELS[r]} {ctx.inventory.get(r, 0):,}" for r in RESOURCES),
        f"立即能升：+{gained} 级（可升到 Lv.{reachable}）",
    ]
    if gained > 0:
        lines.append(
            "升完还剩："
            + "｜".join(f"{RESOURCE_LABELS[r]} {remaining.get(r, 0):,}" for r in RESOURCES)
        )
    nxt_cost = table.next_level_cost(reachable)
    if nxt_cost is not None:
        shortfall = {
            r: max(0, nxt_cost[r] - remaining.get(r, 0))
            for r in RESOURCES
        }
        lines.append(
            f"再往后升 1 级（Lv.{reachable} → {reachable + 1}）还差："
            + "｜".join(f"{RESOURCE_LABELS[r]} {shortfall[r]:,}" for r in RESOURCES)
        )
    lines.append("💡 以上只算了直接库存；想把背包资源箱也算上，请发 /妮姬 工作台。")
    return "\n".join(lines)


def render_cost_lookup(
    current: int,
    target: int,
    table: SyncCostTable,
    inventory: Mapping[str, int] | None = None,
) -> str:
    """渲染双等级区间查询结果（`/妮姬 同步器 计算 <当前> <目标>`）。"""
    required = table.cost_between(current, target)
    lines = [f"【同步器升级消耗】Lv.{current} → Lv.{target}", ""]
    for res in RESOURCES:
        need = required[res]
        if inventory is not None:
            stock = int(inventory.get(res, 0) or 0)
            missing = max(0, need - stock)
            if missing == 0:
                lines.append(f"• {RESOURCE_LABELS[res]}：需 {need:,}｜现有 {stock:,}（已足够）")
            else:
                lines.append(f"• {RESOURCE_LABELS[res]}：需 {need:,}｜现有 {stock:,}｜还差 {missing:,}")
        else:
            lines.append(f"• {RESOURCE_LABELS[res]}：需 {need:,}")
    lines.extend(("", "💡 绑定账号后直接发 /妮姬 同步器 计算 <目标等级>，就会自动帮你算还要几天。"))
    return "\n".join(lines)


__all__ = [
    "DirectSyncRequest",
    "ResourcePlan",
    "SyncLevelInputError",
    "SyncLevelPlan",
    "SyncPlanner",
    "SyncRequest",
    "SyncResult",
    "calculate_sync_plan",
    "plan_sync_from_inputs",
    "render_cost_lookup",
    "render_gainable_report",
    "render_sync_overview",
    "render_sync_plan",
]
