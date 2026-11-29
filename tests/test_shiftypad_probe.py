# SPDX-License-Identifier: GPL-3.0-or-later

from importlib.util import module_from_spec, spec_from_file_location
import json
from pathlib import Path

import httpx
import pytest

from astrbot_plugin_nikke.integrations.blablalink.client import BlaBlaClient

SPEC = spec_from_file_location(
    "research_shiftypad_probe", Path(__file__).resolve().parents[1] / "scripts" / "audit" / "shiftypad_probe.py",
)
assert SPEC is not None and SPEC.loader is not None
probe_module = module_from_spec(SPEC)
SPEC.loader.exec_module(probe_module)

TARGET_UID = "18490000000000000001"
TARGET_COMMUNITY_ID = f"29080-{TARGET_UID}"
VIEWER_COMMUNITY_ID = "29080-18490000000000000002"


@pytest.mark.asyncio
@pytest.mark.parametrize("changes_before_return", [False, True])
async def test_probe_keeps_viewer_separate_and_rechecks_visibility(monkeypatch, changes_before_return):
    observed = []
    checks = 0
    viewer_session = "game_token=fixture"
    game_route = {"intl_open_id": TARGET_UID, "nikke_area_id": 81}

    def answer(request):
        nonlocal checks
        path = request.url.path.rsplit("/", 1)[-1]
        body = json.loads(request.content)
        cookie = request.headers.get("Cookie")
        observed.append(path)
        if path == "GetUserProfile":
            assert cookie is None
            assert body == {"intl_openid": TARGET_COMMUNITY_ID}
            data = {"info": {"intl_openid": TARGET_COMMUNITY_ID, "username": "样本", "remark": ""}}
        elif path == "GetUserPrivacySetting":
            assert cookie is None
            assert body == {"intl_openid": TARGET_COMMUNITY_ID}
            checks += 1
            data = {
                "show_my_game_card": 1, "show_nikke_info": int(checks == 1 or not changes_before_return),
                "show_outpost_info": 0,
            }
        elif path == "GetUserInfoNew":
            assert cookie == viewer_session
            assert body == {}
            data = {"info": {"intl_openid": VIEWER_COMMUNITY_ID}}
        elif path == "GetUserGamePlayerInfo":
            assert cookie == viewer_session
            assert body == {"intl_open_id": TARGET_UID}
            data = {"area_id": "81", "role_name": "目标角色"}
        elif path == "GetUserProfileBasicInfo":
            assert cookie == viewer_session
            assert body == game_route
            data = {"basic_info": {"lv": 100, "character_count": 1}}
        elif path == "GetUserCharacters":
            assert cookie == viewer_session
            assert body == game_route
            data = {"characters": [{"name_code": 471, "lv": 99, "core": 0}]}
        elif path == "GetUserCharacterDetails":
            assert cookie == viewer_session
            assert body == {**game_route, "name_codes": [471]}
            data = {
                "character_details": [{"name_code": 471, "skill1_lv": 2, "head_equip_option1_id": 21}],
                "state_effects": [{"id": 21, "function_details": [{"function_value": 123}]}],
            }
        else:
            pytest.fail(f"原型调用了非预期接口 {path}")
        return httpx.Response(200, json={"code": 0, "data": data})

    monkeypatch.setattr(probe_module, "BlaBlaClient", lambda: BlaBlaClient(transport=httpx.MockTransport(answer)))
    result = await probe_module.probe(
        TARGET_UID, viewer_session, 1, expected_role="目标角色", expected_area=81, expected_roster_count=1,
    )
    assert observed[-1] == "GetUserPrivacySetting"
    assert "GetUserProfileOutpostInfo" not in observed
    if changes_before_return:
        assert result["status"] == "visibility_changed_or_unknown"
        assert "roster" not in result and "details" not in result
    else:
        assert result["status"] == "authenticated_observed"
        assert result["roster"]["fields"] == {"grade": 0, "core": 1, "lv": 1, "combat": 0}
        assert result["roster"]["field_states"]["grade"] == {"missing": 1, "null": 0, "integer_zero": 0}
        assert result["roster"]["field_states"]["core"] == {"missing": 0, "null": 0, "integer_zero": 1}
        assert result["roster"]["matches_official_count"]
        assert result["details"]["overload_option_ids_with_real_values"] == 1
