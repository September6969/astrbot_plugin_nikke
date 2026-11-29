# SPDX-License-Identifier: GPL-3.0-or-later
"""ShiftyPad 只读导入的短时网页入口。

安全模型与竞技场编辑页一致：
- ``/shiftypad/open/{token}`` 仅展示同源兑换引导页，GET 不检查也不消费令牌；
- ``POST /shiftypad/api/claim`` 校验 Origin 后一次性兑换令牌并签发 ``__Secure-nikke_shiftypad`` Cookie 与 CSRF 密钥；
- 编辑页面与所有状态/读写 API 仅认同源 Cookie + CSRF 头，HTML/URL/JS 中不包含令牌；
- 受 ``enable_shiftypad_readonly`` 开关控制，未开启时所有接口 fail-closed 返回 404 并清理临时会话。
"""

from __future__ import annotations

import hashlib
import html
import json
import re
import secrets
import time
from collections.abc import Callable, Mapping
from datetime import datetime
from pathlib import Path
from typing import Any
from urllib.parse import parse_qs

from aiohttp import web

from ...features.shiftypad.identity import UidMappingResolver, parse_public_reference
from ...features.shiftypad.models import (
    ShiftypadCommunityProfile,
    ShiftypadPrivateError,
    ShiftypadUpstreamError,
)
from ...features.shiftypad.ownership import CommunityOwnership
from ...features.shiftypad.storage import ShiftypadReadOnlyStore

LINKS_KEY = "shiftypad_web_links_v2"
SESSIONS_KEY = "shiftypad_web_sessions_v2"
COOKIE = "__Secure-nikke_shiftypad"
CSRF_HEADER = "X-Shiftypad-CSRF"
TOKEN_RE = re.compile(r"^[A-Za-z0-9_-]{32,128}$")
LINK_TTL = 600
SESSION_TTL = 3600
IDLE_TTL = 1800
MAX_SESSIONS = 200
MAX_BODY = 16 * 1024
SESSION_RATE_LIMIT = 30
SESSION_RATE_WINDOW = 60
_DEFAULT_TEMPLATE_ROOT = Path(__file__).resolve().parents[2] / "templates" / "shiftypad_web"
_SECURITY_HEADERS = {
    "Cache-Control": "no-store",
    "Referrer-Policy": "no-referrer",
    "X-Content-Type-Options": "nosniff",
    "Content-Security-Policy": (
        "default-src 'none'; script-src 'self'; style-src 'self'; "
        "img-src 'self' data:; connect-src 'self'; "
        "base-uri 'none'; form-action 'self'; frame-ancestors 'none'"
    ),
}


def _json_error(code: str, message: str, status: int = 400, **extra: Any) -> web.Response:
    payload = {"ok": False, "code": code, "message": message, "error": message}
    payload.update(extra)
    return web.json_response(payload, status=status)


def _token_hash(token: str) -> str:
    return hashlib.sha256(token.encode("utf-8")).hexdigest()


class ShiftypadWebService:
    """ShiftyPad 同源会话制只读导入网页服务。"""

    def __init__(
        self,
        *,
        store: Any,
        readonly: ShiftypadReadOnlyStore,
        resolver: UidMappingResolver,
        fetcher: Any,
        site_origin: str,
        clock=None,
        session_ttl: int = SESSION_TTL,
        link_ttl: int = LINK_TTL,
        enabled: Callable[[], bool] | bool = True,
        template_root: Path | None = None,
    ) -> None:
        self._store = store
        self._readonly = readonly
        self._resolver = resolver
        self._fetcher = fetcher
        self.site_origin = str(site_origin).rstrip("/")
        self._clock = clock or (lambda: time.time())
        self._session_ttl = max(1, int(session_ttl))
        self._link_ttl = max(1, int(link_ttl))
        self._enabled = enabled
        self._ownership = CommunityOwnership(store, self._now)
        self._template_root = Path(template_root) if template_root else _DEFAULT_TEMPLATE_ROOT

    def _now(self) -> int:
        value = self._clock()
        return int(value.timestamp()) if isinstance(value, datetime) else int(value)

    def active(self) -> bool:
        """检查功能是否开启；关闭时立即清理挂起入口与临时会话。"""
        enabled = self._enabled() if callable(self._enabled) else bool(self._enabled)
        if not enabled:
            if self._store.get_setting(LINKS_KEY, None):
                self._store.set_setting(LINKS_KEY, {})
            if self._store.get_setting(SESSIONS_KEY, None):
                self._store.set_setting(SESSIONS_KEY, {})
            return False
        return True

    def _read_map(self, key: str) -> tuple[Any, dict[str, dict[str, Any]]]:
        raw = self._store.get_setting(key)
        if not isinstance(raw, dict):
            return raw, {}
        now = self._now()
        cleaned = {}
        for item_key, value in raw.items():
            if not isinstance(value, dict):
                continue
            expires = value.get("expires_at")
            if type(expires) is not int or expires <= now:
                continue
            record = dict(value)
            if key == SESSIONS_KEY:
                accessed = record.get("accessed_at", record.get("created_at"))
                if type(accessed) is not int or now - accessed >= IDLE_TTL:
                    continue
                record.pop("preview", None)
            cleaned[item_key] = record
        return raw, cleaned

    def _write_map(self, key: str, expected: Any, updated: dict[str, Any]) -> None:
        if not self._store.compare_and_set_setting(key, expected, updated):
            raise web.HTTPConflict(reason="会话已变更，请重试")

    def _require_active(self) -> None:
        if not self.active():
            raise web.HTTPServiceUnavailable(reason="ShiftyPad 只读导入当前未启用")

    def create_link(self, actor_id: str) -> str:
        if not self.active():
            raise ValueError("ShiftyPad 只读导入未启用，请由管理员开启 enable_shiftypad_readonly。")
        actor = str(actor_id or "").strip()
        if not actor:
            raise ValueError("缺少机器人用户标识")
        now = self._now()
        # 同一用户重新申请时，撤销尚未兑换的旧入口链接。
        expected, old_links = self._read_map(LINKS_KEY)
        links = {
            key: value
            for key, value in old_links.items()
            if value.get("actor_id") != actor
        }
        if len(links) >= MAX_SESSIONS:
            raise ValueError("ShiftyPad 入口已满，请稍后重试。")
        token = secrets.token_urlsafe(32)
        links[_token_hash(token)] = {
            "actor_id": actor,
            "created_at": now,
            "expires_at": now + self._link_ttl,
        }
        if not self._store.compare_and_set_setting(LINKS_KEY, expected, links):
            raise ValueError("入口已变更，请重新申请")
        return f"{self.site_origin}/shiftypad/open/{token}"

    def _live_session(
        self, request: web.Request,
    ) -> tuple[str, dict[str, Any], Any, dict[str, dict[str, Any]]]:
        self._require_active()
        cookie = str(request.cookies.get(COOKIE, "") or "")
        if not TOKEN_RE.fullmatch(cookie):
            raise web.HTTPUnauthorized(reason="请回私聊获取新的 ShiftyPad 导入链接")
        expected, sessions = self._read_map(SESSIONS_KEY)
        digest = _token_hash(cookie)
        record = sessions.get(digest)
        if not isinstance(record, dict):
            raise web.HTTPUnauthorized(reason="网页会话已过期，请回私聊重新获取")
        return digest, record, expected, sessions

    async def _read_limited_body(self, request: web.Request) -> bytes:
        chunks: list[bytes] = []
        total = 0
        async for chunk in request.content.iter_chunked(4096):
            total += len(chunk)
            if total > MAX_BODY:
                raise web.HTTPRequestEntityTooLarge(reason="请求体超过 16KB 限制")
            chunks.append(chunk)
        return b"".join(chunks)

    async def _read_json(self, request: web.Request) -> tuple[dict[str, Any] | None, web.Response | None]:
        raw = await self._read_limited_body(request)
        if request.content_type != "application/json":
            return None, _json_error("INVALID_CONTENT_TYPE", "需要 application/json 请求")
        try:
            parsed = json.loads(raw.decode("utf-8"))
        except (ValueError, UnicodeDecodeError):
            return None, _json_error("INVALID_JSON", "请求格式无效")
        if not isinstance(parsed, dict):
            return None, _json_error("INVALID_JSON", "请求必须是对象")
        return parsed, None

    @web.middleware
    async def security(self, request: web.Request, handler):
        if not request.path.startswith("/shiftypad/"):
            return await handler(request)
        response: web.Response
        try:
            if not self.active():
                return self._apply_headers(
                    _json_error("DISABLED", "ShiftyPad 只读导入当前未启用。", 404)
                )
            if request.method not in {"GET", "HEAD"}:
                if request.headers.get("Origin") != self.site_origin:
                    return self._apply_headers(
                        _json_error("FORBIDDEN_ORIGIN", "来源校验失败", 403)
                    )
                if request.content_length is not None and request.content_length > MAX_BODY:
                    return self._apply_headers(
                        _json_error("PAYLOAD_TOO_LARGE", "请求体超过大小限制", 413)
                    )
            if request.path.startswith("/shiftypad/api/") and request.path != "/shiftypad/api/claim":
                digest, session, expected, sessions = self._live_session(request)
                if request.method not in {"GET", "HEAD"}:
                    csrf_header = str(request.headers.get(CSRF_HEADER, "") or "")
                    csrf_expected = str(session.get("csrf") or "")
                    if not csrf_expected or not secrets.compare_digest(csrf_header, csrf_expected):
                        return self._apply_headers(
                            _json_error("FORBIDDEN_CSRF", "CSRF 校验失败", 403)
                        )
                now = self._now()
                recent = [
                    ts for ts in (session.get("requests") or [])
                    if isinstance(ts, (int, float)) and now - ts < SESSION_RATE_WINDOW
                ]
                if len(recent) >= SESSION_RATE_LIMIT:
                    return self._apply_headers(
                        _json_error("RATE_LIMITED", "会话请求过于频繁", 429)
                    )
                session["requests"] = [*recent, now]
                session["accessed_at"] = now
                sessions[digest] = session
                self._write_map(SESSIONS_KEY, expected, sessions)

            response = await handler(request)
        except web.HTTPRequestEntityTooLarge as exc:
            response = _json_error("PAYLOAD_TOO_LARGE", exc.reason or "请求体过大", 413)
        except web.HTTPServiceUnavailable as exc:
            response = _json_error("DISABLED", exc.reason or "ShiftyPad 未启用", 404)
        except web.HTTPConflict as exc:
            response = _json_error("SESSION_CHANGED", exc.reason or "会话已变更", 409)
        except web.HTTPUnauthorized as exc:
            response = _json_error("EXPIRED", exc.reason or "网页会话已过期", 401)
        except web.HTTPForbidden as exc:
            response = _json_error("FORBIDDEN", exc.reason or "权限校验失败", 403)
        except web.HTTPNotFound as exc:
            response = _json_error("NOT_FOUND", exc.reason or "资源不存在", 404)
        except web.HTTPException as exc:
            if exc.status in {302, 303}:
                response = exc
            else:
                response = _json_error("HTTP_ERROR", exc.reason or "请求失败", exc.status)
        except ValueError as exc:
            response = _json_error("BAD_REQUEST", str(exc), 400)
        return self._apply_headers(response)

    @staticmethod
    def _apply_headers(response: web.Response) -> web.Response:
        response.headers.update(_SECURITY_HEADERS)
        return response

    def state_for_session(self, session: Mapping[str, Any]) -> dict[str, Any]:
        actor = str(session.get("actor_id") or "")
        readonly = self._readonly.status(actor)
        remaining = max(0, int(session.get("expires_at", 0)) - self._now())
        return {
            "ok": True,
            "csrf": str(session.get("csrf") or ""),
            "status": readonly["status"],
            "binding": readonly.get("binding"),
            "game_data_enabled": False,
            "can_remove_game_snapshot": self._readonly.get(actor) is not None,
            "community_ownership": self._ownership.status(actor),
            "last_error": readonly.get("last_error", ""),
            "remaining_seconds": remaining,
            "uid_standalone_supported": False,
            "community_uid_supported": True,
            "uid_mapping_available": self._resolver.available,
            "uid_note": (
                "公开档案支持 BlaBlaLink 社区 UID 和官方分享链接。游戏 UID 仅用于已有可信映射。"
            ),
            "fallback_url": "https://www.blablalink.com/shiftyspad/home",
        }

    async def open_page(self, request: web.Request) -> web.Response:
        token = str(request.match_info.get("token") or "")
        if not TOKEN_RE.fullmatch(token):
            raise web.HTTPNotFound()
        # GET 不检查持有人、不消费令牌，也不返回任何绑定资料；只提供同源 POST 兑换表单。
        safe_token = html.escape(token, quote=True)
        markup = (
            "<!doctype html><html lang=\"zh-CN\"><head><meta charset=\"utf-8\">"
            "<meta name=\"viewport\" content=\"width=device-width,initial-scale=1\">"
            "<meta name=\"referrer\" content=\"no-referrer\">"
            "<link rel=\"stylesheet\" href=\"/shiftypad/static/editor.css\">"
            "<script src=\"/shiftypad/static/claim.js\" defer></script>"
            "<title>进入 ShiftyPad 只读导入</title></head><body><main>"
            "<h1>ShiftyPad 只读导入</h1>"
            "<p>点击后兑换本次一次性入口，进入自己的短时只读导入会话（不登录、不写入游戏账号）。</p>"
            "<form id=\"claim\" method=\"post\" action=\"/shiftypad/api/claim\">"
            f"<input type=\"hidden\" name=\"token\" value=\"{safe_token}\">"
            "<button type=\"submit\">进入只读导入</button></form>"
            "<p id=\"claim-status\" role=\"status\"></p>"
            "<noscript>请启用 JavaScript，或回私聊重新获取入口。</noscript>"
            "<p class=\"note\">链接仅一次性有效；已用过或过期请回私聊重新发送 "
            "<code>/妮姬 我的妮姬 导入</code>。</p>"
            "</main></body></html>"
        )
        return web.Response(text=markup, content_type="text/html")

    async def claim(self, request: web.Request) -> web.Response:
        if request.content_type != "application/x-www-form-urlencoded":
            return _json_error("INVALID_CONTENT_TYPE", "请从引导页面进入只读导入。", 400)
        raw = await self._read_limited_body(request)
        try:
            parsed = parse_qs(raw.decode("utf-8"), keep_blank_values=True, strict_parsing=False)
        except UnicodeDecodeError:
            return _json_error("INVALID_FORM", "无效的表单编码。", 400)
        if set(parsed) != {"token"} or len(parsed["token"]) != 1:
            return _json_error("INVALID_TOKEN", "无效的导入链接。", 400)
        token = parsed["token"][0]
        if not TOKEN_RE.fullmatch(token):
            return _json_error("INVALID_TOKEN", "无效的导入链接。", 400)
        self._require_active()
        expected_links, links = self._read_map(LINKS_KEY)
        digest = _token_hash(token)
        link = links.pop(digest, None)
        if not isinstance(link, dict):
            return _json_error(
                "EXPIRED",
                "入口已过期或已使用，请回私聊重新发送 /妮姬 我的妮姬 导入",
                410,
            )
        expected_sessions, sessions = self._read_map(SESSIONS_KEY)
        if len(sessions) >= MAX_SESSIONS:
            return _json_error("CAPACITY", "临时会话已满，请稍后重试。", 503)
        cookie = secrets.token_urlsafe(32)
        csrf = secrets.token_urlsafe(32)
        now = self._now()
        sessions[_token_hash(cookie)] = {
            "actor_id": str(link.get("actor_id") or ""),
            "csrf": csrf,
            "created_at": now,
            "accessed_at": now,
            "expires_at": now + self._session_ttl,
            "requests": [],
        }
        self._write_map(LINKS_KEY, expected_links, links)
        self._write_map(SESSIONS_KEY, expected_sessions, sessions)
        response = (
            web.json_response({"ok": True, "redirect": "/shiftypad/edit"})
            if request.headers.get("Accept") == "application/json"
            else web.Response(status=303, headers={"Location": "/shiftypad/edit"})
        )
        response.set_cookie(
            COOKIE,
            cookie,
            path="/shiftypad",
            secure=True,
            httponly=True,
            samesite="Lax",
            max_age=self._session_ttl,
        )
        return response

    async def edit_page(self, request: web.Request) -> web.Response:
        self._live_session(request)
        return web.Response(
            text=(self._template_root / "index.html").read_text(encoding="utf-8"),
            content_type="text/html",
        )

    async def static_file(self, request: web.Request) -> web.Response:
        name = str(request.match_info.get("name") or "")
        if name not in {"claim.js", "editor.js", "editor.css"}:
            raise web.HTTPNotFound()
        return web.Response(
            text=(self._template_root / name).read_text(encoding="utf-8"),
            content_type="text/javascript" if name.endswith(".js") else "text/css",
        )

    async def state_route(self, request: web.Request) -> web.Response:
        _, session, _, _ = self._live_session(request)
        return web.json_response(self.state_for_session(session))

    async def preview(self, request: web.Request) -> web.Response:
        digest, session, _, _ = self._live_session(request)
        actor = str(session["actor_id"])
        ownership_before_request = self._ownership.snapshot(actor)
        data, err = await self._read_json(request)
        if err is not None or data is None:
            return err  # type: ignore[return-value]
        if data.get("confirmed_public") is not True:
            return _json_error("PUBLIC_CONFIRM_REQUIRED", "请先确认该档案已对所有人公开并获得本人授权")
        uid = str(data.get("uid") or "").strip()
        server = str(data.get("server") or "").strip()
        raw_reference = data.get("public_ref")
        if raw_reference is not None and not isinstance(raw_reference, str):
            return _json_error("INVALID_INPUT", "社区 UID 必须以文本提交")
        public_ref = (raw_reference or "").strip()
        if len(uid) > 32 or len(server) > 32 or len(public_ref) > 512:
            return _json_error("INVALID_INPUT", "输入长度超出限制")
        resolution = self._resolver.resolve(uid, server, public_reference=public_ref)
        if resolution.status != "resolved" or resolution.identity is None:
            return _json_error(
                "UID_UNRESOLVED",
                resolution.reason or "无法解析该 UID/公开链接",
                400,
                fallback_url=resolution.fallback_url,
                uid_standalone_supported=resolution.uid_standalone,
            )
        self._live_session(request)
        try:
            profile = await self._fetcher.fetch(resolution.identity)
        except ShiftypadPrivateError as exc:
            self._live_session(request)
            return _json_error("PRIVATE", str(exc), 403)
        except ShiftypadUpstreamError as exc:
            self._live_session(request)
            return _json_error("UPSTREAM", str(exc), 502)
        except Exception as exc:
            self._live_session(request)
            return _json_error("UPSTREAM", f"读取公开档案失败（{type(exc).__name__}）", 502)
        self._live_session(request)
        if isinstance(profile, ShiftypadCommunityProfile):
            result: dict[str, Any] = {
                "ok": True,
                "profile_kind": "community",
                "nickname": profile.username,
                "can_bind": False,
                "message": "已读取社区档案。可使用官方个人签名验证账号归属。",
            }
            if data.get("request_ownership") is True:
                if profile.signature is None:
                    return _json_error("SIGNATURE_UNAVAILABLE", "这个档案未返回个人签名字段", 409)
                challenge = self._ownership.issue(
                    actor, digest, resolution.identity, expected=ownership_before_request,
                )
                if challenge is None:
                    return _json_error("CHALLENGE_CONFLICT", "归属验证已刷新，请重试", 409)
                result["ownership_challenge"] = challenge
            return web.json_response(result)
        return self._game_data_disabled()

    async def verify_ownership(self, request: web.Request) -> web.Response:
        data, error = await self._read_json(request)
        if error is not None or data is None:
            return error  # type: ignore[return-value]
        digest, session, _, _ = self._live_session(request)
        actor = str(session["actor_id"])
        identifier = data.get("challenge_id")
        if not isinstance(identifier, str) or not 1 <= len(identifier) <= 64:
            return _json_error("INVALID_CHALLENGE", "归属验证码请求格式不正确")
        expected = self._ownership.pending(actor, digest, identifier)
        if expected is None:
            return _json_error("CHALLENGE_EXPIRED", "归属验证码已用或过期", 409)
        identity = parse_public_reference(expected["pending"]["community_id"])
        try:
            profile = await self._fetcher.fetch(identity)
        except ShiftypadPrivateError:
            self._live_session(request)
            return _json_error("PRIVATE", "目标社区档案当前不可读", 403)
        except ShiftypadUpstreamError:
            self._live_session(request)
            return _json_error("UPSTREAM", "读取签名失败，请稍后重试", 502)
        self._live_session(request)
        if not isinstance(profile, ShiftypadCommunityProfile):
            return _json_error("SIGNATURE_UNAVAILABLE", "这个档案未提供个人签名", 409)
        status = self._ownership.confirm(actor, digest, identifier, expected, identity, profile)
        if status == "mismatch":
            return _json_error("SIGNATURE_MISMATCH", "尚未读到完全匹配的公开签名", 409)
        if status == "expired":
            return _json_error("CHALLENGE_EXPIRED", "归属验证码已用或过期", 409)
        return web.json_response({"ok": True, "community_ownership": self._ownership.status(actor)})

    @staticmethod
    def _game_data_disabled() -> web.Response:
        # 开放需接入获准提供方，并在写入时核验归属、目标、公示权限及来源。
        # 本研究阶段不保留可写入旧预览的代码路径。
        return _json_error("GAME_DATA_DISABLED", "ShiftyPad 游戏资料功能尚未启用", 403)

    async def bind(self, request: web.Request) -> web.Response:
        return self._game_data_disabled()

    async def sync(self, request: web.Request) -> web.Response:
        return self._game_data_disabled()

    async def revoke_ownership(self, request: web.Request) -> web.Response:
        _, err = await self._read_json(request)
        if err is not None:
            return err
        _, session, _, _ = self._live_session(request)
        if not self._ownership.revoke(str(session["actor_id"])):
            return _json_error("OWNERSHIP_CHANGED", "社区归属已变更，请重试", 409)
        return web.json_response({
            "ok": True, "community_ownership": self._ownership.status(str(session["actor_id"])),
        })

    async def unbind(self, request: web.Request) -> web.Response:
        _, err = await self._read_json(request)
        if err is not None:
            return err
        _, session, _, _ = self._live_session(request)
        actor = str(session["actor_id"])
        self._readonly.unbind(actor)
        return web.json_response({"ok": True, "status": self._readonly.status(actor)["status"]})

    async def revoke(self, request: web.Request) -> web.Response:
        _, err = await self._read_json(request)
        if err is not None:
            return err
        digest, session, expected, sessions = self._live_session(request)
        del sessions[digest]
        self._write_map(SESSIONS_KEY, expected, sessions)
        self._ownership.cancel_session(str(session["actor_id"]), digest)
        response = web.json_response({"ok": True})
        response.del_cookie(COOKIE, path="/shiftypad")
        return response

    def mount(self, app: web.Application) -> None:
        app.middlewares.insert(0, self.security)
        app.add_routes(
            [
                web.get("/shiftypad/open/{token}", self.open_page),
                web.post("/shiftypad/api/claim", self.claim),
                web.get("/shiftypad/edit", self.edit_page),
                web.get("/shiftypad/static/{name}", self.static_file),
                web.get("/shiftypad/api/state", self.state_route),
                web.post("/shiftypad/api/preview", self.preview),
                web.post("/shiftypad/api/ownership/verify", self.verify_ownership),
                web.post("/shiftypad/api/ownership/revoke", self.revoke_ownership),
                web.post("/shiftypad/api/bind", self.bind),
                web.post("/shiftypad/api/sync", self.sync),
                web.post("/shiftypad/api/unbind", self.unbind),
                web.post("/shiftypad/api/revoke", self.revoke),
            ]
        )


__all__ = [
    "COOKIE",
    "CSRF_HEADER",
    "LINKS_KEY",
    "MAX_BODY",
    "SESSIONS_KEY",
    "ShiftypadWebService",
]
