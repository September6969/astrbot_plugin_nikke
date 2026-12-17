# SPDX-License-Identifier: GPL-3.0-or-later
"""通过宿主限定的包名与本地假传输验证失效凭据不会降级为普通失败。"""

from __future__ import annotations

from datetime import datetime, timezone
from importlib import import_module, util
import json
from pathlib import Path
import sys
from unittest.mock import AsyncMock, Mock

import httpx
import pytest

from astrbot_plugin_nikke.features.account.errors import CredentialExpiredError


@pytest.fixture
def host_import():
    # AstrBot 用 data.plugins.<插件名> 加载；额外测试命名空间重现它与直接包名并存。
    namespace = "_nikke_credential_test_host"
    root = Path(__file__).resolve().parents[1]
    spec = util.spec_from_file_location(
        namespace, root / "__init__.py", submodule_search_locations=[str(root)],
    )
    assert spec is not None and spec.loader is not None
    sys.modules[namespace] = module = util.module_from_spec(spec)
    try:
        spec.loader.exec_module(module)
        yield lambda path: import_module(f"{namespace}.{path}")
    finally:
        for name in tuple(sys.modules):
            if name == namespace or name.startswith(namespace + "."):
                sys.modules.pop(name, None)


def _bind_fixture_account(host_import, tmp_path):
    store = host_import("core.storage").NikkeStore(tmp_path)
    token, actor = "local-fixture-bind", "910000009"
    store.create_bind_session(token, actor, status="pending")
    store.consume_bind_session(
        token,
        "game_token=offline_fixture; game_uid=910000035; game_openid=mock_role; game_gameid=offline_game",
        "910000035", "mock_role", "离线账号", "离线角色", "3",
        x_common_params='{"openid":"mock_community","intl_game_id":"offline_game"}',
        success_status="success",
    )
    return store, actor


@pytest.mark.asyncio
@pytest.mark.parametrize("failure_at", ["roster", "detail"])
async def test_alias_character_rejection_invalidates_binding_without_render(
    host_import, tmp_path, failure_at: str,
) -> None:
    account_errors = host_import("features.account.errors")
    assert account_errors.CredentialExpiredError is not CredentialExpiredError
    client_module = host_import("integrations.blablalink.client")
    app_module = host_import("features.character.application")
    command_module = host_import("application.commands.character")
    contracts = host_import("application.commands.contracts")
    store, actor = _bind_fixture_account(host_import, tmp_path)
    requests = []

    def transport(request: httpx.Request) -> httpx.Response:
        requests.append(request.url.path)
        if request.url.path == client_module.CHARACTERS and failure_at == "detail":
            data = {"characters": [{"name_code": "offline1", "combat": 100}]}
            return httpx.Response(200, json={"code": 0, "data": data})
        # 名单已带齐技能，所以词条读取可复用它，不应重新请求角色列表。
        if request.url.path == client_module.CHARACTER_DETAILS and requests.count(client_module.CHARACTER_DETAILS) == 1:
            data = {"character_details": [{"name_code": "offline1", "skill1_lv": 1, "skill2_lv": 1, "ulti_skill_lv": 1}]}
            return httpx.Response(200, json={"code": 0, "data": data})
        return httpx.Response(200, json={"code": 300001, "message": "offline expired fixture"})

    async with client_module.BlaBlaClient(
        transport=httpx.MockTransport(transport), account_reader=store,
    ) as client:
        def invalidate(actor_id):
            store.mark_cookie_invalid(actor_id)
            client.invalidate_cache(actor_id)

        application = app_module.CharacterApplication(
            account_reader=store, gateway=client, identity=Mock(), stat_resources=Mock(),
            card_builder=Mock(), clock=lambda: datetime(2026, 1, 1, tzinfo=timezone.utc),
            plugin_version="offline",
        )
        render_roster = AsyncMock(return_value="should-not-render")
        handler = command_module.CharacterCommandHandler(
            application=application, directory=tuple, render_roster=render_roster,
            render_card=AsyncMock(), invalidate_cookie=invalidate,
        )
        result = await handler.handle(contracts.CommandContext(
            actor_id=actor, is_private_chat=True, parameters={"operation": "roster"},
        ))

    assert isinstance(result.messages[0], contracts.TextReply)
    assert "重新绑定" in result.messages[0].text
    assert "查询失败" not in result.messages[0].text
    assert not store.get_account(actor, with_cookie=False)["cookie_valid"]
    render_roster.assert_not_awaited()
    expected = [client_module.CHARACTERS]
    if failure_at == "detail":
        expected.extend([client_module.CHARACTER_DETAILS] * 2)
    assert requests == expected


@pytest.mark.asyncio
async def test_alias_cdk_rejection_still_attempts_only_first_and_is_definitive(host_import, tmp_path):
    client_module = host_import("integrations.blablalink.client")
    service_module = host_import("features.cdk.service")
    command_module = host_import("application.commands.cdk")
    contracts = host_import("application.commands.contracts")
    store, actor = _bind_fixture_account(host_import, tmp_path)
    sent_codes: list[str] = []

    def transport(request: httpx.Request) -> httpx.Response:
        assert request.url.path == client_module.CDK_REDEEM
        sent_codes.append(json.loads(request.content)["cdkey"])
        return httpx.Response(200, json={"code": 300001, "message": "offline expired fixture"})

    async with client_module.BlaBlaClient(
        transport=httpx.MockTransport(transport), account_reader=store,
    ) as client:
        handler = command_module.CdkCommandHandler(
            account_reader=store, store=store, service=service_module.CdkService(client),
            client=client, config={"enable_cdk_redemption": True},
        )
        result = await handler.handle(contracts.CommandContext(
            actor_id=actor, is_private_chat=True,
            parameters={"operation": "batch", "codes": "TEST-NOT-A-CDK1 TEST-NOT-A-CDK2"},
        ))

    assert "已中止剩余兑换" in result.messages[0].text
    assert "重新绑定" in result.messages[0].text
    assert sent_codes == ["TEST-NOT-A-CDK1"]
    assert not store.get_account(actor, with_cookie=False)["cookie_valid"]
    assert [record["status"] for record in store.list_runs(action="cdk")] == ["expired"]
