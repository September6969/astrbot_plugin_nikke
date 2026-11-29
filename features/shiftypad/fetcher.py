# SPDX-License-Identifier: GPL-3.0-or-later
"""已验证的 BlaBlaLink 社区公开档案合同。"""

from __future__ import annotations

from typing import Any, Mapping, Protocol

from .models import (
    ShiftypadCommunityProfile,
    ShiftypadIdentity,
    ShiftypadPrivateError,
    ShiftypadProfile,
    ShiftypadUpstreamError,
)

SOURCE_PAGE = "https://www.blablalink.com/shiftyspad/home"
CONTRACT = "official_community_profile_v1"


class PublicProfileFetcher(Protocol):
    async def fetch(
        self, identity: ShiftypadIdentity
    ) -> ShiftypadCommunityProfile | ShiftypadProfile:
        """读取已验证范围的档案，保留社区资料与游戏快照的类型边界。"""


def parse_public_profile(
    payload: Mapping[str, Any], identity: ShiftypadIdentity
) -> ShiftypadCommunityProfile:
    """从 GetUserProfile 读取匹配请求身份的社区展示名与已发布签名。"""
    if not isinstance(payload, Mapping):
        raise ShiftypadUpstreamError("公开档案响应不是对象")
    code = payload.get("code")
    if type(code) is not int or code != 0:
        message = str(payload.get("msg") or payload.get("message") or "")
        if any(word in message.casefold() for word in ("private", "隐私", "非公开", "not public")):
            raise ShiftypadPrivateError("该 ShiftyPad 档案未公开")
        raise ShiftypadUpstreamError("公开档案接口返回失败")

    data = payload.get("data")
    info = data.get("info") if isinstance(data, Mapping) else None
    if not isinstance(info, Mapping):
        raise ShiftypadUpstreamError("公开档案缺少社区资料")
    if info.get("intl_openid") != identity.community_id:
        raise ShiftypadUpstreamError("社区档案身份与分享链接不一致")

    username = info.get("username")
    if not isinstance(username, str) or not username.strip():
        raise ShiftypadUpstreamError("公开档案缺少社区昵称")
    remark = info.get("remark")
    return ShiftypadCommunityProfile(
        username=username.strip()[:80],
        signature=remark if isinstance(remark, str) else None,
    )


__all__ = ["CONTRACT", "SOURCE_PAGE", "PublicProfileFetcher", "parse_public_profile"]
