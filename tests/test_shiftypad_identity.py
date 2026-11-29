# SPDX-License-Identifier: GPL-3.0-or-later
"""ShiftyPad UID/公开身份解析：数字 UID 不冒充 OpenID，精确映射与公开链接。"""

from __future__ import annotations

import base64
from urllib.parse import quote

import pytest

from astrbot_plugin_nikke.features.shiftypad.identity import (
    UidMappingResolver,
    encode_shiftypad_uid,
    normalize_server,
    normalize_uid,
    official_share_url,
    parse_public_reference,
)
from astrbot_plugin_nikke.features.shiftypad.models import ShiftypadInputError

OPENID = "12345-1234567890"
SOURCE = "https://example.invalid/shiftypad-map.json"


def mapping_payload() -> dict:
    return {
        "schema_version": 1,
        "status": "OPERATOR_VERIFIED",
        "source_url": SOURCE,
        "checked_at": "2026-11-23",
        "entries": [
            {"uid": "123456789", "server": "na", "openid": OPENID, "area_id": "83"},
            {"uid": "222222222", "server": "jp", "openid": "54321-0987654321", "area_id": "82"},
        ],
    }


def test_numeric_uid_alone_is_not_claimed_to_be_a_shiftypad_id() -> None:
    resolver = UidMappingResolver()
    result = resolver.resolve("123456789", "na")
    assert result.status == "uid_unresolved"
    assert result.identity is None
    assert result.uid_standalone is False
    assert "不能直接查询所有" in result.reason
    assert result.fallback_url.startswith("https://www.blablalink.com/shiftyspad")


def test_trusted_mapping_requires_exact_uid_and_server_and_can_cover_multiple_servers() -> None:
    resolver = UidMappingResolver.from_payload(mapping_payload())
    na = resolver.resolve("123456789", "北美服")
    jp = resolver.resolve("222222222", "jp")
    assert na.status == "resolved"
    assert na.identity.community_id == OPENID
    assert na.identity.game_uid == "123456789"
    assert na.identity.intl_open_id == "1234567890"
    assert na.identity.community_uid == ""
    assert na.identity.area_id == "83"
    assert na.uid_standalone is True
    assert na.identity.source == "trusted_mapping"
    assert jp.identity.openid == "54321-0987654321"

    mismatch = resolver.resolve("123456789", "jp")
    assert mismatch.status == "uid_unresolved"

    invalid = resolver.resolve("123", "na")
    assert invalid.status == "invalid_uid"


def test_official_public_link_openid_and_encoded_uid_are_supported() -> None:
    encoded = encode_shiftypad_uid(OPENID)
    assert base64.b64decode(encoded + "=" * (-len(encoded) % 4)).decode("utf-8") == OPENID

    from_uid = parse_public_reference(
        f"https://www.blablalink.com/shiftyspad/home?uid={encoded}&area_id=83"
    )
    assert from_uid.openid == OPENID
    assert from_uid.area_id == "83"
    assert from_uid.source == "public_reference"

    from_openid = parse_public_reference(
        f"https://www.blablalink.com/shiftyspad/nikke-list/player?openid={OPENID}&server=jp"
    )
    assert from_openid.openid == OPENID
    assert from_openid.server == "jp"

    assert parse_public_reference(OPENID).openid == OPENID
    share_url = official_share_url(OPENID)
    assert share_url.endswith("uid=" + quote(encode_shiftypad_uid(OPENID), safe=""))
    assert parse_public_reference(share_url).openid == OPENID


def test_both_observed_official_share_forms_resolve_to_one_community_identity() -> None:
    community_uid = "1849000000000000001"
    community_id = f"29080-{community_uid}"
    encoded = quote(base64.b64encode(community_id.encode("utf-8")).decode("ascii"), safe="")
    from_community = parse_public_reference(f"https://www.blablalink.com/user?openid={encoded}")
    from_shiftypad = parse_public_reference(f"https://www.blablalink.com/shiftyspad?uid={encoded}")

    assert from_community == from_shiftypad
    assert from_community.community_id == community_id
    assert from_community.community_uid == community_uid
    assert from_community.intl_open_id == community_uid
    assert from_community.game_uid == ""
    assert from_community.area_id == ""

    direct = parse_public_reference(community_uid)
    assert direct.community_id == from_community.community_id
    assert direct.source == "community_uid"
    assert direct.game_uid == ""
    with pytest.raises(ShiftypadInputError, match="文本"):
        parse_public_reference(int(community_uid))
    with pytest.raises(ShiftypadInputError, match="缺少"):
        parse_public_reference(f"https://www.blablalink.com/user?uid={encoded}")


def test_share_link_preserves_twenty_digit_suffix_as_a_string() -> None:
    target = "18490000000000000001"
    community_id = f"29080-{target}"
    encoded = quote(base64.b64encode(community_id.encode("utf-8")).decode("ascii"), safe="")

    identity = parse_public_reference(f"https://www.blablalink.com/shiftyspad?uid={encoded}")

    assert identity.community_id == community_id
    assert identity.intl_open_id == target
    assert identity.community_uid == target
    assert parse_public_reference(target).community_id == community_id
    assert identity.game_uid == ""
    assert parse_public_reference(f"https://www.blablalink.com/user?openid={encoded}") == identity


def test_public_link_rejects_disagreeing_identity_parameters() -> None:
    other = "12345-1234567891"
    for query in (f"openid={OPENID}&uid={other}", f"openid={OPENID}&openid={other}"):
        with pytest.raises(ShiftypadInputError, match="冲突"):
            parse_public_reference(f"https://www.blablalink.com/shiftyspad?{query}")


def test_public_link_rejects_untrusted_hosts_urls_and_numeric_uid() -> None:
    with pytest.raises(ShiftypadInputError, match="blablalink"):
        parse_public_reference(f"https://example.com/shiftyspad?openid={OPENID}")
    with pytest.raises(ShiftypadInputError, match="HTTPS"):
        parse_public_reference(f"http://www.blablalink.com/shiftyspad?openid={OPENID}")
    with pytest.raises(ShiftypadInputError, match="不是有效编码 ID"):
        parse_public_reference("https://www.blablalink.com/shiftyspad/home?uid=123456789")
    with pytest.raises(ShiftypadInputError, match="不是 BlaBlaLink"):
        parse_public_reference(f"https://www.blablalink.com/user/settings?openid={OPENID}")
    with pytest.raises(ShiftypadInputError, match="不是 BlaBlaLink"):
        parse_public_reference(f"https://www.blablalink.com/shiftyspad-imposter?openid={OPENID}")


def test_public_reference_takes_precedence_and_mapping_file_errors_are_explicit() -> None:
    resolver = UidMappingResolver.from_payload(mapping_payload())
    result = resolver.resolve("123456789", "na", public_reference=official_share_url(OPENID))
    assert result.status == "resolved"
    assert result.identity.source == "public_reference"
    assert result.uid_standalone is False

    missing = UidMappingResolver.from_file("does-not-exist.json")
    assert missing.available is False
    unresolved = missing.resolve("123456789", "na")
    assert "未配置可信 UID 映射" in unresolved.reason

    with pytest.raises(ValueError):
        UidMappingResolver.from_payload(
            {**mapping_payload(), "entries": [{"uid": "123456789", "server": "na", "openid": "bad"}]}
        )


def test_uid_and_server_normalization() -> None:
    assert normalize_uid(" 123456789 ") == "123456789"
    assert normalize_server("北美服") == "na"
    assert normalize_server("93") == "93"
    with pytest.raises(ShiftypadInputError):
        normalize_uid("123")
    with pytest.raises(ShiftypadInputError):
        normalize_server("unknown")
