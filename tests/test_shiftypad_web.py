# SPDX-License-Identifier: GPL-3.0-or-later
"""ShiftyPad 同源会话网页：引导兑换、Cookie+CSRF+Origin、禁用开关与隐私边界（aiohttp 本地）。"""

from __future__ import annotations

import asyncio
import hashlib
from datetime import datetime, timezone

import pytest
from aiohttp import web
from aiohttp.test_utils import TestClient, TestServer

from astrbot_plugin_nikke.features.shiftypad.identity import (
    UidMappingResolver,
    official_share_url,
)
from astrbot_plugin_nikke.features.shiftypad.models import (
    ShiftypadCommunityProfile,
    ShiftypadIdentity,
    ShiftypadProfile,
    ShiftypadUpstreamError,
)
from astrbot_plugin_nikke.features.shiftypad.storage import ShiftypadReadOnlyStore
from astrbot_plugin_nikke.integrations.web.shiftypad_service import (
    COOKIE,
    CSRF_HEADER,
    SESSIONS_KEY,
    ShiftypadWebService,
)

OPENID = "12345-1234567890"
ORIGIN = "https://example.test"


class MemoryStore:
    def __init__(self) -> None:
        self.values: dict[str, object] = {}

    def get_setting(self, key, default=None):
        return self.values.get(key, default)

    def set_setting(self, key, value):
        self.values[key] = value

    def compare_and_set_setting(self, key, expected, value):
        if self.values.get(key) != expected:
            return False
        self.values[key] = value
        return True


def mapping() -> UidMappingResolver:
    return UidMappingResolver.from_payload(
        {
            "schema_version": 1,
            "status": "OPERATOR_VERIFIED",
            "source_url": "https://example.invalid/shiftypad-map.json",
            "checked_at": "2026-11-23",
            "entries": [
                {"uid": "123456789", "server": "na", "openid": OPENID, "area_id": "83"}
            ],
        }
    )


def identity() -> ShiftypadIdentity:
    return ShiftypadIdentity(
        openid=OPENID, uid="123456789", server="na", area_id="83",
        source="trusted_mapping", source_url=official_share_url(OPENID),
    )


def profile(nickname: str = "公开昵称", level: int = 300) -> ShiftypadProfile:
    return ShiftypadProfile(
        identity=identity(),
        nickname=nickname,
        level=level,
        team_combat=123456,
        nikke_count=2,
        synchro_level=200,
        visibility="public",
        fetched_at="2026-11-23T00:00:00+00:00",
    )


class FakeFetcher:
    def __init__(self) -> None:
        self.value: ShiftypadProfile | ShiftypadCommunityProfile = profile()
        self.error: Exception | None = None
        self.calls = 0

    async def fetch(self, _identity):
        self.calls += 1
        if self.error is not None:
            raise self.error
        return self.value


async def build(clock, *, enabled_box=None, session_ttl: int = 3600, access_log=object()):
    store = MemoryStore()
    readonly = ShiftypadReadOnlyStore(store, clock=lambda: datetime.now(timezone.utc), game_enabled=False)
    fetcher = FakeFetcher()
    flag = enabled_box if enabled_box is not None else [True]
    service = ShiftypadWebService(
        store=store,
        readonly=readonly,
        resolver=mapping(),
        fetcher=fetcher,
        site_origin=ORIGIN,
        clock=clock,
        session_ttl=session_ttl,
        enabled=lambda: flag[0],
    )
    app = web.Application()
    service.mount(app)
    server_kwargs = {} if type(access_log) is object else {"access_log": access_log}
    client = TestClient(TestServer(app, **server_kwargs))
    await client.start_server()
    return client, service, store, fetcher, readonly


def token_from(link: str) -> str:
    return link.rsplit("/", 1)[-1]


async def claim_headers(client: TestClient, token: str) -> dict[str, str]:
    claimed = await client.post(
        "/shiftypad/api/claim",
        data={"token": token},
        headers={"Origin": ORIGIN},
        allow_redirects=False,
    )
    assert claimed.status == 303
    assert claimed.headers["Location"] == "/shiftypad/edit"
    morsel = claimed.cookies[COOKIE]
    assert morsel["secure"] and morsel["httponly"] and morsel["samesite"] == "Lax"
    cookie = morsel.value
    state = await client.get("/shiftypad/api/state", headers={"Cookie": f"{COOKIE}={cookie}"})
    assert state.status == 200
    body = await state.json()
    return {
        "Cookie": f"{COOKIE}={cookie}",
        "Origin": ORIGIN,
        CSRF_HEADER: body["csrf"],
    }


@pytest.mark.asyncio
async def test_community_preview_cannot_bind_or_refresh_game_roster() -> None:
    client, service, _, fetcher, readonly = await build(lambda: 1000.0)
    try:
        headers = await claim_headers(client, token_from(service.create_link("user-a")))
        fetcher.value = ShiftypadCommunityProfile(username="社区昵称", signature="仅用于服务端测试")
        preview = await client.post(
            "/shiftypad/api/preview", headers=headers,
            json={"public_ref": official_share_url(OPENID), "confirmed_public": True},
        )
        assert preview.status == 200
        data = await preview.json()
        assert data["profile_kind"] == "community"
        assert data["can_bind"] is False
        assert data["nickname"] == "社区昵称"
        assert "preview_id" not in data and "characters" not in data
        assert "signature" not in data and "remark" not in data
        assert "仅用于服务端测试" not in str(data)
        assert OPENID not in str(data)

        bind = await client.post("/shiftypad/api/bind", headers=headers, json={})
        assert (await bind.json())["code"] == "GAME_DATA_DISABLED"
        assert readonly.get("user-a") is None

        calls = fetcher.calls
        sync = await client.post("/shiftypad/api/sync", headers=headers, json={})
        assert sync.status == 403
        assert (await sync.json())["code"] == "GAME_DATA_DISABLED"
        assert fetcher.calls == calls
        assert readonly.roster_snapshot("user-a") == ()
    finally:
        await client.close()


@pytest.mark.asyncio
async def test_community_ownership_is_scoped_and_independent_of_roster() -> None:
    client, service, _, fetcher, readonly = await build(lambda: 1000.0)
    try:
        headers = await claim_headers(client, token_from(service.create_link("user-a")))
        second = await claim_headers(client, token_from(service.create_link("user-b")))
        fetcher.value = ShiftypadCommunityProfile(username="社区昵称", signature="")
        ref = "18490000000000000001"
        request_body = {"confirmed_public": True, "request_ownership": True}
        rejected = await client.post(
            "/shiftypad/api/preview", headers=headers, json={**request_body, "public_ref": int(ref)},
        )
        assert rejected.status == 400
        preview = await client.post(
            "/shiftypad/api/preview", headers=headers, json={**request_body, "public_ref": ref},
        )
        challenge = (await preview.json())["ownership_challenge"]
        check = {"challenge_id": challenge["id"]}
        path = "/shiftypad/api/ownership/verify"
        wrong_actor = await client.post(path, headers=second, json=check)
        assert (await wrong_actor.json())["code"] == "CHALLENGE_EXPIRED"
        mismatch = await client.post(path, headers=headers, json=check)
        assert (await mismatch.json())["code"] == "SIGNATURE_MISMATCH"
        fetcher.value = ShiftypadCommunityProfile(username="社区昵称", signature=challenge["code"])
        verified = await client.post(path, headers=headers, json=check)
        assert verified.status == 200
        assert (await verified.json())["community_ownership"]["verified"] is True
        state = await client.get("/shiftypad/api/state", headers=headers)
        assert (await state.json())["community_ownership"]["verified"] is True
        replay = await client.post(path, headers=headers, json=check)
        assert (await replay.json())["code"] == "CHALLENGE_EXPIRED"
        assert readonly.get("user-a") is None
        assert readonly.roster_snapshot("user-a") == ()
    finally:
        await client.close()


@pytest.mark.asyncio
async def test_open_claim_rejects_legacy_game_preview_and_allows_cleanup() -> None:
    clock = [1000.0]
    client, service, store, fetcher, readonly = await build(lambda: clock[0])
    try:
        link = service.create_link("user-a")
        assert link.startswith(f"{ORIGIN}/shiftypad/open/")
        token = token_from(link)

        # GET /shiftypad/open/{token} 不消费令牌、禁止被嵌入、无 unsafe-inline。
        open_resp = await client.get(f"/shiftypad/open/{token}")
        assert open_resp.status == 200
        csp = open_resp.headers["Content-Security-Policy"]
        assert "frame-ancestors 'none'" in csp
        assert "unsafe-inline" not in csp
        assert open_resp.headers["Referrer-Policy"] == "no-referrer"

        headers = await claim_headers(client, token)
        # 一次性令牌不能二次兑换。
        replay = await client.post(
            "/shiftypad/api/claim",
            data={"token": token},
            headers={"Origin": ORIGIN},
        )
        assert replay.status == 410

        edit_page = await client.get("/shiftypad/edit", headers={"Cookie": headers["Cookie"]})
        assert edit_page.status == 200
        edit_html = await edit_page.text()
        assert "ShiftyPad 只读导入" in edit_html
        assert token not in edit_html

        state = await client.get("/shiftypad/api/state", headers={"Cookie": headers["Cookie"]})
        body = await state.json()
        assert body["ok"] and body["status"] == "disabled"
        assert body["game_data_enabled"] is False
        assert body["uid_standalone_supported"] is False

        no_confirm = await client.post(
            "/shiftypad/api/preview",
            headers=headers,
            json={"uid": "123456789", "server": "na", "confirmed_public": False},
        )
        assert no_confirm.status == 400
        assert (await no_confirm.json())["code"] == "PUBLIC_CONFIRM_REQUIRED"

        uid_only = await client.post(
            "/shiftypad/api/preview",
            headers=headers,
            json={"uid": "999999999", "server": "jp", "confirmed_public": True},
        )
        assert uid_only.status == 400
        assert (await uid_only.json())["code"] == "UID_UNRESOLVED"

        preview = await client.post(
            "/shiftypad/api/preview",
            headers=headers,
            json={
                "uid": "123456789",
                "server": "na",
                "public_ref": official_share_url(OPENID),
                "confirmed_public": True,
            },
        )
        assert preview.status == 403
        assert (await preview.json())["code"] == "GAME_DATA_DISABLED"

        # 注入旧版本生成的待确认预览，选用真实的当前会话和 CSRF。
        session_token = headers["Cookie"].split("=", 1)[1]
        digest = hashlib.sha256(session_token.encode()).hexdigest()
        sessions = store.get_setting(SESSIONS_KEY)
        sessions[digest]["preview"] = {"id": "historic", "profile": profile().to_dict(), "expires_at": 1200}
        store.set_setting(SESSIONS_KEY, sessions)
        bound = await client.post("/shiftypad/api/bind", headers=headers, json={"preview_id": "historic"})
        assert bound.status == 403
        assert (await bound.json())["code"] == "GAME_DATA_DISABLED"
        assert readonly.get("user-a") is None
        assert "preview" not in store.get_setting(SESSIONS_KEY)[digest]

        ShiftypadReadOnlyStore(store, game_enabled=True).bind("user-a", profile())
        state = await client.get("/shiftypad/api/state", headers=headers)
        data = await state.json()
        assert data["status"] == "disabled"
        assert data["can_remove_game_snapshot"] and data["binding"] is None
        assert readonly.fresh_binding("user-a") is None
        unbound = await client.post("/shiftypad/api/unbind", headers=headers, json={})
        assert unbound.status == 200
        assert (await unbound.json())["status"] == data["status"]
        assert readonly.get("user-a") is None
    finally:
        await client.close()


@pytest.mark.asyncio
async def test_security_boundaries_origin_csrf_body_limit_and_disable_switch() -> None:
    clock = [1000.0]
    enabled = [True]
    client, service, _, _, _ = await build(lambda: clock[0], enabled_box=enabled, session_ttl=600)
    try:
        assert (await client.get("/shiftypad/edit")).status == 401
        token_a = token_from(service.create_link("user-a"))
        token_b = token_from(service.create_link("user-b"))
        headers_a = await claim_headers(client, token_a)
        headers_b = await claim_headers(client, token_b)

        # Origin 与 CSRF 防护。
        bad_origin = await client.post(
            "/shiftypad/api/unbind",
            headers={"Cookie": headers_a["Cookie"], "Origin": "https://evil.example", CSRF_HEADER: headers_a[CSRF_HEADER]},
            json={},
        )
        assert bad_origin.status == 403
        assert (await bad_origin.json())["code"] == "FORBIDDEN_ORIGIN"

        bad_csrf = await client.post(
            "/shiftypad/api/unbind",
            headers={"Cookie": headers_a["Cookie"], "Origin": ORIGIN, CSRF_HEADER: "wrong"},
            json={},
        )
        assert bad_csrf.status == 403
        assert (await bad_csrf.json())["code"] == "FORBIDDEN_CSRF"

        # 超过 16KB 的请求体必须被 413 拦截。
        oversized = await client.post(
            "/shiftypad/api/preview",
            headers=headers_a,
            json={"confirmed_public": True, "public_ref": "a" * (20 * 1024)},
        )
        assert oversized.status == 413

        # B 用户看不到 A 的绑定。
        ok_p = await client.post(
            "/shiftypad/api/preview",
            headers=headers_a,
            json={"uid": "123456789", "server": "na", "public_ref": official_share_url(OPENID), "confirmed_public": True},
        )
        assert (await ok_p.json())["code"] == "GAME_DATA_DISABLED"
        assert (await client.post("/shiftypad/api/bind", headers=headers_a, json={"preview_id": "historic"})).status == 403
        state_b = await client.get("/shiftypad/api/state", headers={"Cookie": headers_b["Cookie"]})
        assert (await state_b.json())["status"] == "disabled"

        # 会话过期后不可用。
        clock[0] += 601
        assert (await client.get("/shiftypad/api/state", headers={"Cookie": headers_a["Cookie"]})).status == 401

        # 关闭配置开关后 fail-closed。
        enabled[0] = False
        with pytest.raises(ValueError, match="enable_shiftypad_readonly"):
            service.create_link("user-c")
        assert (await client.get("/shiftypad/api/state", headers={"Cookie": headers_b["Cookie"]})).status == 404
    finally:
        await client.close()


@pytest.mark.asyncio
async def test_upstream_failure_does_not_open_game_bind() -> None:
    clock = [1000.0]
    client, service, _, fetcher, _ = await build(lambda: clock[0])
    try:
        headers = await claim_headers(client, token_from(service.create_link("user-a")))
        fetcher.error = ShiftypadUpstreamError("上游 503")
        failed = await client.post(
            "/shiftypad/api/preview",
            headers=headers,
            json={"uid": "", "server": "", "public_ref": official_share_url(OPENID), "confirmed_public": True},
        )
        assert failed.status == 502
        assert (await failed.json())["code"] == "UPSTREAM"

        result = await client.post("/shiftypad/api/bind", headers=headers, json={"preview_id": "wrong"})
        assert result.status == 403
        assert (await result.json())["code"] == "GAME_DATA_DISABLED"
    finally:
        await client.close()


@pytest.mark.asyncio
@pytest.mark.parametrize("phase", ["preview", "verify"])
@pytest.mark.parametrize("interruption", ["revoke", "expiry", "disable", "rebind_gate", "ownership"])
async def test_interrupted_async_ownership_request_cannot_write_back(phase, interruption) -> None:
    clock = [1000]
    enabled = [True]
    client, service, store, fetcher, readonly = await build(
        lambda: clock[0], enabled_box=enabled, session_ttl=30,
    )
    release = asyncio.Event()
    try:
        headers = await claim_headers(client, token_from(service.create_link("user-a")))
        body = {"public_ref": official_share_url(OPENID), "confirmed_public": True, "request_ownership": True}
        if phase == "verify":
            fetcher.value = ShiftypadCommunityProfile(username="样本", signature="")
            initial = await client.post("/shiftypad/api/preview", headers=headers, json=body)
            challenge = (await initial.json())["ownership_challenge"]
            returned = ShiftypadCommunityProfile(username="样本", signature=challenge["code"])
            url = "/shiftypad/api/ownership/verify"
            body = {"challenge_id": challenge["id"]}
        else:
            url = "/shiftypad/api/preview"
            returned = ShiftypadCommunityProfile(username="样本", signature="")

        entered = asyncio.Event()

        async def blocked(_target):
            entered.set()
            await release.wait()
            return returned

        fetcher.fetch = blocked
        pending = asyncio.create_task(client.post(url, headers=headers, json=body))
        await asyncio.wait_for(entered.wait(), timeout=3)
        if interruption == "revoke":
            assert (await client.post("/shiftypad/api/revoke", headers=headers, json={})).status == 200
        elif interruption == "expiry":
            clock[0] += 31
        elif interruption in {"disable", "rebind_gate"}:
            enabled[0] = False
            if interruption == "rebind_gate":
                assert not service.active()
                enabled[0] = True
                await claim_headers(client, token_from(service.create_link("user-b")))
        else:
            assert (await client.post("/shiftypad/api/ownership/revoke", headers=headers, json={})).status == 200
        release.set()
        response = await asyncio.wait_for(pending, timeout=3)
        expected = {
            "revoke": "EXPIRED", "expiry": "EXPIRED", "disable": "DISABLED", "rebind_gate": "EXPIRED",
            "ownership": "CHALLENGE_CONFLICT" if phase == "preview" else "CHALLENGE_EXPIRED",
        }
        data = await response.json()
        assert data["code"] == expected[interruption]
        assert "ownership_challenge" not in data and "nickname" not in data
        assert not service._ownership.status("user-a")["verified"]
        assert readonly.get("user-a") is None
        if interruption in {"revoke", "disable", "rebind_gate"}:
            sessions = store.get_setting(SESSIONS_KEY) or {}
            assert all(row["actor_id"] != "user-a" for row in sessions.values())
    finally:
        release.set()
        await client.close()


@pytest.mark.asyncio
async def test_revoked_ownership_cannot_gain_challenge_from_delayed_request_body() -> None:
    client, service, _, fetcher, _ = await build(lambda: 1000)
    release = asyncio.Event()
    try:
        headers = await claim_headers(client, token_from(service.create_link("user-a")))
        fetcher.value = ShiftypadCommunityProfile(username="样本", signature="")
        entered = asyncio.Event()
        original = service._read_json

        async def blocked(request):
            if request.path.endswith("/preview"):
                entered.set()
                await release.wait()
            return await original(request)

        service._read_json = blocked
        preview = asyncio.create_task(client.post(
            "/shiftypad/api/preview", headers=headers,
            json={"public_ref": OPENID, "request_ownership": True, "confirmed_public": True},
        ))
        await asyncio.wait_for(entered.wait(), timeout=3)
        revoked = await client.post("/shiftypad/api/ownership/revoke", headers=headers, json={})
        assert revoked.status == 200
        release.set()
        response = await asyncio.wait_for(preview, timeout=3)
        assert (await response.json())["code"] == "CHALLENGE_CONFLICT"
        assert not service._ownership.status("user-a")["can_revoke"]
    finally:
        release.set()
        await client.close()


@pytest.mark.asyncio
async def test_shiftypad_referrer_policy_and_zero_token_leakage_in_logs(caplog) -> None:
    import logging
    from types import SimpleNamespace
    from aiohttp import ClientSession
    from astrbot_plugin_nikke.integrations.web.service import BindingWebService

    # 使用与生产 BindingWebService.start 一致的 web.AppRunner(..., access_log=None) 启动真实服务。
    store = MemoryStore()
    readonly = ShiftypadReadOnlyStore(store, clock=lambda: datetime.now(timezone.utc))
    service = ShiftypadWebService(
        store=store,
        readonly=readonly,
        resolver=mapping(),
        fetcher=FakeFetcher(),
        site_origin=ORIGIN,
        clock=lambda: 1000.0,
        session_ttl=3600,
        enabled=lambda: True,
    )
    web_service = BindingWebService(store, SimpleNamespace(), mapping_path := None, public_base_url=ORIGIN)  # type: ignore[arg-type]
    assert mapping_path is None
    web_service.add_route_installer(service.mount)
    runner = web.AppRunner(web_service.app(), access_log=None)
    await runner.setup()
    site = web.TCPSite(runner, "127.0.0.1", 0)
    await site.start()
    port = site._server.sockets[0].getsockname()[1]  # type: ignore[union-attr]
    base_url = f"http://127.0.0.1:{port}"
    try:
        link = service.create_link("user-a")
        token = token_from(link)
        with caplog.at_level(logging.DEBUG):
            async with ClientSession() as session:
                async with session.get(f"{base_url}/shiftypad/open/{token}") as open_resp:
                    assert open_resp.status == 200
                    assert open_resp.headers["Referrer-Policy"] == "no-referrer"
                    assert '<meta name="referrer" content="no-referrer">' in await open_resp.text()

                async with session.post(
                    f"{base_url}/shiftypad/api/claim",
                    data={"token": token},
                    headers={"Origin": ORIGIN},
                    allow_redirects=False,
                ) as claim_resp:
                    assert claim_resp.status == 303
                    assert claim_resp.headers["Referrer-Policy"] == "no-referrer"
                    cookie_val = claim_resp.cookies[COOKIE].value

                cookie_header = {"Cookie": f"{COOKIE}={cookie_val}"}
                async with session.get(f"{base_url}/shiftypad/edit", headers=cookie_header) as edit_resp:
                    assert edit_resp.status == 200
                    assert edit_resp.headers["Referrer-Policy"] == "no-referrer"
                    assert '<meta name="referrer" content="no-referrer">' in await edit_resp.text()

                async with session.get(f"{base_url}/shiftypad/static/editor.js") as static_resp:
                    assert static_resp.status == 200
                    assert static_resp.headers["Referrer-Policy"] == "no-referrer"

                async with session.post(
                    f"{base_url}/shiftypad/api/claim",
                    data={"token": token},
                    headers={"Origin": ORIGIN},
                ) as bad_resp:
                    assert bad_resp.status == 410
                    assert token not in await bad_resp.text()

        for record in caplog.records:
            rendered = record.getMessage()
            assert token not in rendered
            assert cookie_val not in rendered
    finally:
        await runner.cleanup()
