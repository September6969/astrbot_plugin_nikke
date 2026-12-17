# SPDX-License-Identifier: GPL-3.0-or-later
"""成长记录的身份、存储键与解绑代次。"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import timedelta, timezone
from typing import Any, Mapping, Protocol

from ..account.identity import canonical_account_identity

CST = timezone(timedelta(hours=8))
KEY_PREFIX = "growth_history_v1:"
IDENTITIES_PREFIX = "growth_identities_v1:"
ROSTER_IDENTITIES_PREFIX = "growth_roster_identities_v1:"
CLEAR_GEN_PREFIX = "growth_clear_gen_v1:"
ROSTER_KEY_PREFIX = "growth_roster_v1:"


class GrowthHistoryError(ValueError):
    """快照字段或用户标识不合法。"""


class GrowthStorePort(Protocol):
    def get_setting(self, key: str, default: Any = None) -> Any: ...

    def set_setting(self, key: str, value: Any) -> None: ...


def growth_identity_key(account: Mapping[str, Any] | str | None) -> str:
    """从绑定账号提取稳定游戏身份隔离键；无账号时回退空串。"""
    if account is None:
        return ""
    if isinstance(account, str):
        return account.strip()
    if not isinstance(account, Mapping):
        return ""
    ident = canonical_account_identity(account)
    if ident is not None:
        return f"{ident.platform}:{ident.area_id}:{ident.game_uid}"
    uid = str(account.get("game_uid") or account.get("uid") or "").strip()
    area = str(account.get("area_id") or "").strip()
    platform = str(account.get("platform") or "").strip().casefold()
    if uid or area or platform:
        return f"{platform}:{area}:{uid}"
    return ""


def _actor_text(actor_id: str) -> str:
    text = str(actor_id or "").strip()
    if not text:
        raise GrowthHistoryError("缺少用户标识")
    return text


def _scope_key(prefix: str, actor_id: str, identity: str = "") -> str:
    actor = _actor_text(actor_id)
    ident = str(identity or "").strip()
    return f"{prefix}{actor}:{ident}" if ident else f"{prefix}{actor}"


@dataclass(frozen=True, slots=True)
class ScopedHistoryStore:
    """在同一用户清除代次下隔离多个游戏身份；沿用 v1 键，不迁移数据。"""

    store: GrowthStorePort
    data_prefix: str
    index_prefix: str

    def generation(self, actor_id: str) -> int:
        raw = self.store.get_setting(f"{CLEAR_GEN_PREFIX}{_actor_text(actor_id)}", 0)
        return raw if isinstance(raw, int) and not isinstance(raw, bool) and raw >= 0 else 0

    def read(self, actor_id: str, identity: str, default: Any) -> Any:
        return self.store.get_setting(_scope_key(self.data_prefix, actor_id, identity), default)

    def write(self, actor_id: str, identity: str, data: Any) -> None:
        self.store.set_setting(_scope_key(self.data_prefix, actor_id, identity), data)
        ident = str(identity or "").strip()
        if not ident:
            return
        key = f"{self.index_prefix}{_actor_text(actor_id)}"
        raw = self.store.get_setting(key, [])
        entries = (
            [str(item) for item in raw if isinstance(item, str) and item.strip()]
            if isinstance(raw, list) else []
        )
        if ident not in entries:
            self.store.set_setting(key, [*entries, ident])

    def clear(self, actor_id: str, identity: str | None) -> None:
        actor = _actor_text(actor_id)
        self.store.set_setting(f"{CLEAR_GEN_PREFIX}{actor}", self.generation(actor) + 1)
        if identity is not None:
            self.store.set_setting(_scope_key(self.data_prefix, actor, identity), None)
            return
        # 未指定游戏身份：同时清除旧版无后缀键及该用户登记的所有身份。
        self.store.set_setting(_scope_key(self.data_prefix, actor), None)
        idx_key = f"{self.index_prefix}{actor}"
        entries = self.store.get_setting(idx_key, [])
        if isinstance(entries, list):
            for ident in entries:
                if isinstance(ident, str) and ident.strip():
                    self.store.set_setting(_scope_key(self.data_prefix, actor, ident), None)
        self.store.set_setting(idx_key, None)
