# SPDX-License-Identifier: GPL-3.0-or-later
"""在隔离研究环境内只读验证一名获授权的 ShiftyPad 目标。"""

from __future__ import annotations

import argparse
import asyncio
from getpass import GetPassWarning, getpass
import importlib.util
import json
from pathlib import Path
import sys
import time
import tracemalloc
from typing import Any
import warnings

ROOT = Path(__file__).resolve().parents[2]
PACKAGE = "astrbot_plugin_nikke"
if PACKAGE not in sys.modules:
    spec = importlib.util.spec_from_file_location(
        PACKAGE, ROOT / "__init__.py", submodule_search_locations=[str(ROOT)],
    )
    assert spec is not None and spec.loader is not None
    package = importlib.util.module_from_spec(spec)
    sys.modules[PACKAGE] = package
    spec.loader.exec_module(package)

from astrbot_plugin_nikke.features.shiftypad.fetcher import parse_public_profile
from astrbot_plugin_nikke.features.shiftypad.identity import OPENID_RE, parse_public_reference
from astrbot_plugin_nikke.features.shiftypad.models import ShiftypadPrivateError, ShiftypadUpstreamError
from astrbot_plugin_nikke.integrations.blablalink.client import (
    CHARACTER_DETAILS, CHARACTERS, OUTPOST, PLAYER_INFO, PRIVACY_SETTING,
    PROFILE, USER_INFO_NEW, BlaBlaClient,
)
from astrbot_plugin_nikke.integrations.blablalink.errors import BlaBlaError
from astrbot_plugin_nikke.integrations.shiftypad.official import ENDPOINT

COMMUNITY_PROFILE = ENDPOINT.removeprefix("https://api.blablalink.com")
ALLOWED_PATHS = frozenset((
    COMMUNITY_PROFILE, PRIVACY_SETTING, USER_INFO_NEW, PLAYER_INFO, PROFILE,
    CHARACTERS, OUTPOST, CHARACTER_DETAILS,
))
DETAIL_BATCH = 20
SLOTS = ("head", "torso", "arm", "leg")
PUBLIC_FLAGS = ("show_my_game_card", "show_nikke_info", "show_outpost_info")


def coverage(rows: list[dict[str, Any]], fields: tuple[str, ...]) -> dict[str, int]:
    return {key: sum(row.get(key) is not None for row in rows) for key in fields}


def field_states(rows: list[dict[str, Any]], fields: tuple[str, ...]) -> dict[str, dict[str, int]]:
    return {
        key: {
            "missing": sum(key not in row for row in rows),
            "null": sum(key in row and row[key] is None for row in rows),
            "integer_zero": sum(type(row.get(key)) is int and row[key] == 0 for row in rows),
        }
        for key in fields
    }


def safe_summary(value: object, fields: tuple[str, ...]) -> dict[str, int | str]:
    if not isinstance(value, dict):
        return {}
    return {
        key: value[key] for key in fields
        if type(value.get(key)) in (int, str)
    }


async def probe(
    reference: str, viewer_cookie: str, detail_limit: int, *,
    expected_role: str = "", expected_area: int | None = None, expected_roster_count: int | None = None,
) -> dict[str, Any]:
    identity = parse_public_reference(reference)
    community_body = {"intl_openid": identity.community_id}
    requests: list[dict[str, Any]] = []
    result: dict[str, Any] = {
        "input_kind": identity.source,
        "target_openid_digits": len(identity.intl_open_id),
        "authenticated_requested": bool(viewer_cookie),
        "requests": requests,
        "status": "incomplete",
    }
    started = time.perf_counter()
    async with BlaBlaClient() as client:
        async def read(path: str, body: dict[str, Any], *, authenticated: bool = False) -> dict[str, Any]:
            assert path in ALLOWED_PATHS
            entry: dict[str, Any] = {"endpoint": path.rsplit("/", 1)[1], "authenticated": authenticated}
            requests.append(entry)
            start = time.perf_counter()
            start_bytes = tracemalloc.get_traced_memory()[0] if tracemalloc.is_tracing() else None
            try:
                envelope = await client._post(path, viewer_cookie if authenticated else "", body)
                entry["code"] = str(envelope.get("code", "missing"))
                if type(envelope.get("code")) is not int or envelope["code"] != 0:
                    raise ValueError("business_status")
                return envelope
            except BlaBlaError as exc:
                entry["code"] = str(exc.code or "unavailable")
                raise
            finally:
                entry["ms"] = round((time.perf_counter() - start) * 1000)
                if start_bytes is not None:
                    entry["python_heap_delta_bytes"] = tracemalloc.get_traced_memory()[0] - start_bytes

        try:
            profile = parse_public_profile(await read(COMMUNITY_PROFILE, community_body), identity)
            settings = (await read(PRIVACY_SETTING, community_body))["data"]
            if not isinstance(settings, dict):
                raise ValueError("privacy_contract")
            flags = {key: settings.get(key) if type(settings.get(key)) is int else None for key in PUBLIC_FLAGS}
            result.update(community_identity_match=True, signature_readable=profile.signature is not None, public_flags=flags)
            if not viewer_cookie:
                result["status"] = "community_verified"
                return result
            if flags["show_my_game_card"] != 1:
                result["status"] = "game_card_not_public"
                return result

            viewer = (await read(USER_INFO_NEW, {}, authenticated=True))["data"]["info"]["intl_openid"]
            if not isinstance(viewer, str) or not OPENID_RE.fullmatch(viewer):
                raise ValueError("viewer_identity")
            if viewer == identity.community_id or viewer.partition("-")[2] == identity.intl_open_id:
                raise ValueError("viewer_is_target")
            result["independent_viewer_verified"] = True
            player = (await read(
                PLAYER_INFO, {"intl_open_id": identity.intl_open_id}, authenticated=True,
            ))["data"]
            area = player.get("area_id")
            if not ((type(area) is int and area > 0) or
                    (isinstance(area, str) and area.isascii() and area.isdecimal() and int(area) > 0)):
                raise ValueError("target_area")
            if player.get("role_name") != expected_role or int(area) != expected_area:
                raise ValueError("target_role_does_not_match_official_page")
            result["target_role_matches_official_page"] = True
            result["target_area"] = int(area)
            result["game_uid_status"] = "not_verified"
            game_body = {"intl_open_id": identity.intl_open_id, "nikke_area_id": int(area)}

            basic = (await read(PROFILE, game_body, authenticated=True))["data"]["basic_info"]
            result["basic"] = safe_summary(basic, (
                "lv", "team_combat", "character_count", "character_costume_count",
                "progress_normal_campaign", "progress_hard_campaign", "progress_tribe_tower",
            ))
            if flags["show_outpost_info"] == 1:
                outpost = (await read(OUTPOST, game_body, authenticated=True))["data"]["outpost_info"]
                if not isinstance(outpost, dict) or outpost.get("is_hide") in (True, 1):
                    result["outpost"] = None
                else:
                    result["outpost"] = safe_summary(outpost, (
                        "infra_core_level", "outpost_battle_level", "synchro_level", "synchro_nonempty_slot_count",
                    ))
            if flags["show_nikke_info"] == 1:
                raw_roster = (await read(CHARACTERS, game_body, authenticated=True))["data"]["characters"]
                if not isinstance(raw_roster, list) or any(
                    not isinstance(row, dict) or type(row.get("name_code")) not in (int, str)
                    for row in raw_roster
                ):
                    raise ValueError("roster_contract")
                roster = {str(row["name_code"]): row for row in raw_roster}
                if len(roster) != len(raw_roster):
                    raise ValueError("duplicate_roster_identity")
                result["roster"] = {
                    "count": len(roster),
                    "fields": coverage(raw_roster, ("grade", "core", "lv", "combat")),
                    "field_states": field_states(raw_roster, ("grade", "core", "lv", "combat")),
                    "matches_official_count": len(roster) == expected_roster_count if expected_roster_count is not None else None,
                }
                requested = list(roster)[:detail_limit]
                details: dict[str, dict[str, Any]] = {}
                effects_with_values: set[str] = set()
                for offset in range(0, len(requested), DETAIL_BATCH):
                    batch = requested[offset:offset + DETAIL_BATCH]
                    body = {**game_body, "name_codes": [roster[code]["name_code"] for code in batch]}
                    returned = (await read(CHARACTER_DETAILS, body, authenticated=True))["data"]
                    for detail in returned["character_details"]:
                        code = str(detail["name_code"])
                        if code in batch:
                            details[code] = detail
                    for effect in returned.get("state_effects", []) or []:
                        if not isinstance(effect, dict) or effect.get("id") is None:
                            continue
                        if any(isinstance(item, dict) and item.get("function_value") is not None
                               for item in effect.get("function_details", []) or []):
                            effects_with_values.add(str(effect["id"]))
                slots = tuple(f"{slot}_equip_tid" for slot in SLOTS)
                effects = tuple(f"{slot}_equip_option{index}_id" for slot in SLOTS for index in (1, 2, 3))
                detail_fields = (
                    "skill1_lv", "skill2_lv", "ulti_skill_lv", "favorite_item_tid", "favorite_item_lv",
                    "harmony_cube_tid", "harmony_cube_lv", "arena_harmony_cube_tid", "arena_harmony_cube_lv",
                    *slots, *effects,
                )
                observed_options = {str(row[key]) for row in details.values() for key in effects if row.get(key)}
                result["details"] = {
                    "requested": len(requested), "returned": len(details),
                    "fields": coverage(list(details.values()), detail_fields),
                    "field_states": field_states(list(details.values()), detail_fields),
                    "overload_option_ids": len(observed_options),
                    "overload_option_ids_with_real_values": len(observed_options & effects_with_values),
                    "sample": [
                        {**safe_summary(roster[code], ("name_code", "lv", "grade", "core", "combat")),
                         **safe_summary(details[code], detail_fields)}
                        for code in requested[:3] if code in details
                    ],
                }
            current = (await read(PRIVACY_SETTING, community_body))["data"]
            if not isinstance(current, dict) or any(type(current.get(key)) is not int or current[key] != flags[key] for key in PUBLIC_FLAGS):
                for key in ("basic", "outpost", "roster", "details", "target_area"):
                    result.pop(key, None)
                result["status"] = "visibility_changed_or_unknown"
            else:
                result["status"] = "authenticated_observed"
        except (BlaBlaError, ShiftypadPrivateError, ShiftypadUpstreamError, KeyError, ValueError, TypeError, AttributeError) as exc:
            for key in ("basic", "outpost", "roster", "details", "target_area"):
                result.pop(key, None)
            result["error"] = str(exc) if type(exc) is ValueError and str(exc) in {
                "business_status", "privacy_contract", "viewer_identity", "viewer_is_target",
                "target_area", "target_role_does_not_match_official_page", "roster_contract",
                "duplicate_roster_identity",
            } else type(exc).__name__
        finally:
            result["request_count"] = len(requests)
            result["elapsed_ms"] = round((time.perf_counter() - started) * 1000)
    return result


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("target", help="获授权目标的官方分享链接或社区 UID")
    parser.add_argument("--authorized-test", action="store_true", help="仅用于明确授权的独立测试会话")
    parser.add_argument("--detail-limit", type=int, default=3, choices=range(0, 21), metavar="0..20")
    parser.add_argument("--expected-role", help="官网目标游戏卡显示的角色名")
    parser.add_argument("--expected-area", type=int, help="已知目标区服路由值")
    parser.add_argument("--expected-roster-count", type=int, help="官网目标卡显示的持有角色数")
    parser.add_argument("--measure-memory", action="store_true", help="附上 Python 堆峰值；正式计时单独运行")
    args = parser.parse_args()
    cookie = ""
    if args.authorized_test:
        if not args.expected_role or args.expected_area is None or args.expected_area <= 0:
            parser.error("认证测试要求提供官网目标角色名及已经核对的目标区服")
        if not sys.stdin.isatty():
            parser.error("认证测试需要可隐藏输入的本地终端")
        with warnings.catch_warnings():
            warnings.simplefilter("error", GetPassWarning)
            try:
                cookie = getpass("独立测试会话（隐藏输入，仅本进程）: ").strip()
            except (EOFError, GetPassWarning):
                parser.error("无法安全读取测试会话")
        if not cookie or "\r" in cookie or "\n" in cookie:
            parser.error("缺少有效测试会话输入")
    if args.measure_memory:
        tracemalloc.start()
    try:
        report = asyncio.run(probe(
            args.target, cookie, args.detail_limit, expected_role=args.expected_role or "",
            expected_area=args.expected_area, expected_roster_count=args.expected_roster_count,
        ))
    except ValueError:
        parser.error("目标身份无法解析，请使用官方分享链接")
    finally:
        if args.measure_memory:
            _, peak = tracemalloc.get_traced_memory()
            tracemalloc.stop()
    if args.measure_memory:
        report["python_heap_peak_bytes"] = peak
    print(json.dumps(report, ensure_ascii=False, indent=2))
    return 0 if report["status"] in ("community_verified", "authenticated_observed") else 1


if __name__ == "__main__":
    raise SystemExit(main())
