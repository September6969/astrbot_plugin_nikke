# SPDX-License-Identifier: GPL-3.0-or-later
"""验证官方社区档案的脱敏实测结构和访问边界。"""

from __future__ import annotations

import secrets

import httpx
import pytest

from astrbot_plugin_nikke.features.shiftypad.fetcher import parse_public_profile
from astrbot_plugin_nikke.features.shiftypad.models import (
    ShiftypadCommunityProfile,
    ShiftypadIdentity,
    ShiftypadPrivateError,
    ShiftypadUpstreamError,
)
from astrbot_plugin_nikke.integrations.shiftypad.official import (
    ENDPOINT,
    OfficialPublicProfileFetcher,
)

OPENID = "29080-1849000000000000001"


def community_payload() -> dict:
    # 保留实测响应中用到的字段及类型，替换账号标识和社区资料。
    return {
        "code": 0,
        "code_type": 0,
        "msg": "ok",
        "data": {
            "info": {
                "intl_openid": OPENID,
                "area_id": "",
                "remark": "",
                "audit_remark": "",
                "is_audit_remark": False,
                "username": "  社区昵称  ",
                "role_name": "游戏角色名",
                "avatar": "",
            },
        },
    }


def test_parse_keeps_community_fields_separate_from_game_data() -> None:
    identity = ShiftypadIdentity(openid=OPENID, uid="123456789", server="jp")
    response = community_payload()
    response["data"]["shiftyspad_settings"] = {"show_nikke_info": 1, "show_outpost_info": 1}
    response["data"]["characters"] = [{"name_code": 1001, "grade": 3}]

    profile = parse_public_profile(response, identity)

    assert isinstance(profile, ShiftypadCommunityProfile)
    assert profile == ShiftypadCommunityProfile(username="社区昵称", signature="")
    assert not hasattr(profile, "characters")


def test_signature_challenge_uses_only_exact_published_remark_for_the_target() -> None:
    challenge = secrets.token_hex(16)
    identity = ShiftypadIdentity(openid=OPENID)
    payload = community_payload()
    info = payload["data"]["info"]

    assert not parse_public_profile(payload, identity).matches_signature(challenge)
    info.update(audit_remark=challenge, is_audit_remark=True)
    assert not parse_public_profile(payload, identity).matches_signature(challenge)

    info["remark"] = f"我的签名 {challenge}"
    assert not parse_public_profile(payload, identity).matches_signature(challenge)
    info["remark"] = challenge
    assert parse_public_profile(payload, identity).matches_signature(challenge)
    assert not parse_public_profile(payload, identity).matches_signature("")
    assert not parse_public_profile(payload, identity).matches_signature(challenge + "0")

    with pytest.raises(ShiftypadUpstreamError, match="身份"):
        parse_public_profile(payload, ShiftypadIdentity(openid="29080-1849000000000000002"))

    del info["remark"]
    assert parse_public_profile(payload, identity).signature is None
    assert not parse_public_profile(payload, identity).matches_signature(challenge)


@pytest.mark.parametrize("returned_id", [None, "29080-1849000000000000002", "1849000000000000001"])
def test_parse_rejects_missing_or_different_community_identity(returned_id: str | None) -> None:
    response = community_payload()
    response["data"]["info"]["intl_openid"] = returned_id

    with pytest.raises(ShiftypadUpstreamError, match="身份"):
        parse_public_profile(response, ShiftypadIdentity(openid=OPENID))


def test_parse_rejects_unverified_payload_even_if_it_looks_like_a_roster() -> None:
    response = {"code": 0, "data": {"nickname": "测试", "characters": [{"name_code": 1001}]}}
    with pytest.raises(ShiftypadUpstreamError, match="缺少社区资料"):
        parse_public_profile(response, ShiftypadIdentity(openid=OPENID))


@pytest.mark.parametrize("code", [None, False, 1200103, 300001])
def test_parse_requires_a_success_business_code(code: int | None) -> None:
    response = community_payload()
    response["code"] = code

    with pytest.raises(ShiftypadUpstreamError, match="接口返回失败"):
        parse_public_profile(response, ShiftypadIdentity(openid=OPENID))


@pytest.mark.asyncio
async def test_fetcher_parses_real_response_shape_without_credentials() -> None:
    requests: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        requests.append(request)
        return httpx.Response(
            200, json=community_payload(), headers={"Content-Type": "text/plain; charset=utf-8"}
        )

    fetcher = OfficialPublicProfileFetcher(transport=httpx.MockTransport(handler))
    profile = await fetcher.fetch(ShiftypadIdentity(openid=OPENID))

    assert profile.username == "社区昵称"
    assert requests[0].url == ENDPOINT
    assert "Cookie" not in requests[0].headers
    assert "Authorization" not in requests[0].headers
    assert requests[0].content == b'{"intl_openid":"29080-1849000000000000001"}'


def test_explicit_private_business_response_remains_distinct_from_http_denial() -> None:
    with pytest.raises(ShiftypadPrivateError):
        parse_public_profile({"code": 1301002, "msg": "profile is private"}, ShiftypadIdentity(openid=OPENID))


@pytest.mark.parametrize("status", [401, 403, 404])
@pytest.mark.asyncio
async def test_fetcher_does_not_treat_http_failure_as_confirmed_privacy(status: int) -> None:
    transport = httpx.MockTransport(lambda request: httpx.Response(status))
    with pytest.raises(ShiftypadUpstreamError):
        await OfficialPublicProfileFetcher(transport=transport).fetch(ShiftypadIdentity(openid=OPENID))
