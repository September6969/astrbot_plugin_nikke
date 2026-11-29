# SPDX-License-Identifier: GPL-3.0-or-later
"""ShiftyPad 只读绑定的最小化持久化与同步语义。

只保存本人授权的公开快照，与账号登录分离。普通同步失败时停用旧快照；
上游明确拒绝公开读取时清除游戏资料并保留重新同步所需的身份。
"""

from __future__ import annotations

from dataclasses import dataclass, replace
from datetime import datetime, timedelta, timezone
import secrets
from typing import Any, Mapping, Protocol

from .fetcher import PublicProfileFetcher as ProfileFetcherPort
from .models import (
    ReadonlyBinding,
    ShiftypadPrivateError,
    ShiftypadProfile,
    ShiftypadUpstreamError,
)

KEY_PREFIX = "shiftypad_readonly_v1:"
MAX_SNAPSHOT_AGE = timedelta(hours=24)


class SettingsStorePort(Protocol):
    def get_setting(self, key: str, default: Any = None) -> Any: ...

    def set_setting(self, key: str, value: Any) -> None: ...

    def compare_and_set_setting(self, key: str, expected: Any, value: Any) -> bool: ...


@dataclass(frozen=True, slots=True)
class SyncOutcome:
    ok: bool
    status: str
    changed: bool
    binding: ReadonlyBinding | None = None
    error_code: str = ""
    message: str = ""


class ShiftypadReadOnlyStore:
    def __init__(self, store: SettingsStorePort, *, clock=None, game_enabled: bool = False) -> None:
        self._store = store
        self._game_enabled = game_enabled
        self._clock = clock or (lambda: datetime.now(timezone.utc))

    def _key(self, actor_id: str) -> str:
        text = str(actor_id or "").strip()
        if not text:
            raise ValueError("缺少用户标识，无法保存只读绑定")
        return f"{KEY_PREFIX}{text}"

    def _now(self) -> datetime:
        current = self._clock()
        if not isinstance(current, datetime) or current.tzinfo is None:
            raise ValueError("时钟必须包含明确时区")
        return current.astimezone(timezone.utc)

    def bind(self, actor_id: str, profile: ShiftypadProfile) -> ReadonlyBinding:
        if not self._game_enabled:
            raise ValueError("ShiftyPad 游戏资料功能尚未启用")
        if not isinstance(profile, ShiftypadProfile):
            raise ValueError("只读绑定需要公开档案快照")
        if not profile.identity.community_id:
            raise ValueError("只读绑定缺少公开 OpenID")
        now = self._now().isoformat()
        existing = self.get(actor_id)
        same_identity = (
            existing is not None
            and existing.profile.identity.community_id == profile.identity.community_id
        )
        binding = ReadonlyBinding(
            actor_id=str(actor_id),
            profile=profile,
            bound_at=existing.bound_at if same_identity else now,
            last_sync_at=now,
            last_error="",
            stale=False,
            sync_count=(existing.sync_count + 1) if same_identity else 1,
            revision=secrets.token_hex(16),
        )
        self._store.set_setting(self._key(actor_id), binding.to_dict())
        return binding

    def get(self, actor_id: str) -> ReadonlyBinding | None:
        return self._parse_binding(actor_id, self._store.get_setting(self._key(actor_id)))

    def _parse_binding(self, actor_id: str, raw: object) -> ReadonlyBinding | None:
        if not isinstance(raw, Mapping):
            return None
        try:
            binding = ReadonlyBinding.from_dict(str(actor_id), raw)
            if binding.stale and binding.last_error.startswith("PRIVATE:"):
                return replace(binding, profile=self._without_game_data(binding.profile))
            return binding
        except (TypeError, ValueError):
            return None

    def fresh_binding(
        self,
        actor_id: str,
        *,
        max_age_hours: int = 24,
    ) -> ReadonlyBinding | None:
        """返回未 stale 且在时限内的本人只读快照；不返回他人数据。"""
        binding = self.get(actor_id) if self._game_enabled else None
        return binding if self._snapshot_status(binding, timedelta(hours=max_age_hours)) == "fresh" else None

    def _snapshot_status(
        self, binding: ReadonlyBinding | None, max_age: timedelta = MAX_SNAPSHOT_AGE,
    ) -> str:
        if binding is None:
            return "unbound"
        if binding.stale:
            return "stale"
        try:
            last = datetime.fromisoformat(binding.last_sync_at)
        except (TypeError, ValueError):
            return "expired"
        if last.tzinfo is None:
            return "expired"
        age = self._now() - last.astimezone(timezone.utc)
        return "fresh" if timedelta(0) <= age <= max_age else "expired"

    def status(self, actor_id: str) -> dict[str, Any]:
        if not self._game_enabled:
            return {"status": "disabled", "can_sync": False}
        binding = self.get(actor_id)
        status = self._snapshot_status(binding)
        if binding is None:
            return {"status": status, "can_sync": False}
        return {
            "status": status,
            "can_sync": True,
            "binding": binding.public_dict() if status == "fresh" else {
                "last_sync_at": binding.last_sync_at,
                "visibility": binding.profile.visibility,
            },
            "last_error": binding.last_error,
        }

    async def sync(self, actor_id: str, fetcher: ProfileFetcherPort) -> SyncOutcome:
        if not self._game_enabled:
            return SyncOutcome(False, "disabled", False, error_code="GAME_DATA_DISABLED",
                               message="ShiftyPad 游戏资料功能尚未启用")
        key = self._key(actor_id)
        expected = self._store.get_setting(key)
        binding = self._parse_binding(actor_id, expected)
        if binding is None:
            return SyncOutcome(False, "unbound", False, error_code="UNBOUND",
                               message="尚未建立只读绑定")
        try:
            profile = await fetcher.fetch(binding.profile.identity)
        except ShiftypadPrivateError as exc:
            return self._mark_failure(key, expected, binding, "PRIVATE", str(exc))
        except ShiftypadUpstreamError as exc:
            return self._mark_failure(key, expected, binding, "UPSTREAM", str(exc))
        except Exception as exc:
            return self._mark_failure(key, expected, binding, "UPSTREAM", f"同步失败（{type(exc).__name__}）")
        if not isinstance(profile, ShiftypadProfile):
            return self._mark_failure(
                key, expected, binding, "COMMUNITY_ONLY", "当前只读到了社区档案，无法同步游戏资料",
            )
        now = self._now().isoformat()
        changed = profile.content_hash != binding.profile.content_hash
        updated = ReadonlyBinding(
            actor_id=binding.actor_id,
            profile=profile,
            bound_at=binding.bound_at,
            last_sync_at=now,
            last_error="",
            stale=False,
            sync_count=binding.sync_count + 1,
            revision=binding.revision,
        )
        if not self._store.compare_and_set_setting(key, expected, updated.to_dict()):
            return self._superseded()
        return SyncOutcome(
            True,
            "fresh",
            changed,
            binding=updated,
            message="已更新公开快照" if changed else "公开快照无变化",
        )

    @staticmethod
    def _without_game_data(profile: ShiftypadProfile) -> ShiftypadProfile:
        identity = replace(profile.identity, uid="", server="", area_id="")
        return ShiftypadProfile(identity=identity, nickname="", visibility="private")

    @staticmethod
    def _superseded() -> SyncOutcome:
        return SyncOutcome(False, "superseded", False, error_code="SUPERSEDED",
                           message="档案已更新，请重新查看同步状态。")

    def _mark_failure(
        self, key: str, expected: object, binding: ReadonlyBinding, code: str, message: str,
    ) -> SyncOutcome:
        if code == "PRIVATE":
            # 同一目标的明确撤销也适用于等待期间刚刷新的快照。
            expected = self._store.get_setting(key)
            latest = self._parse_binding(binding.actor_id, expected)
            if (
                latest is None or latest.revision != binding.revision
                or latest.profile.identity.community_id != binding.profile.identity.community_id
            ):
                return self._superseded()
            binding = latest
        updated = ReadonlyBinding(
            actor_id=binding.actor_id,
            profile=self._without_game_data(binding.profile) if code == "PRIVATE" else binding.profile,
            bound_at=binding.bound_at,
            last_sync_at=binding.last_sync_at,
            last_error=f"{code}: {message}"[:240],
            stale=True,
            sync_count=binding.sync_count,
            revision=binding.revision,
        )
        if not self._store.compare_and_set_setting(key, expected, updated.to_dict()):
            return self._superseded()
        return SyncOutcome(False, "stale", False, binding=updated, error_code=code, message=message)

    def unbind(self, actor_id: str) -> None:
        self._store.set_setting(self._key(actor_id), None)

    def roster_snapshot(self, actor_id: str) -> tuple[Any, ...]:
        binding = self.fresh_binding(actor_id)
        return binding.profile.characters if binding else ()


__all__ = ["KEY_PREFIX", "ProfileFetcherPort", "SettingsStorePort", "ShiftypadReadOnlyStore", "SyncOutcome"]
