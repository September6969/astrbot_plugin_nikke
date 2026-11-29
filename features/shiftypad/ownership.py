# SPDX-License-Identifier: GPL-3.0-or-later
"""社区归属验证码和独立归属记录。"""

from __future__ import annotations

import hashlib
import secrets
from collections.abc import Callable
from typing import Any, Protocol

from .models import ShiftypadCommunityProfile, ShiftypadIdentity

CHALLENGE_TTL = 600


class SettingsPort(Protocol):
    def get_setting(self, key: str, default: Any = None) -> Any: ...

    def compare_and_set_setting(self, key: str, expected: Any, value: Any) -> bool: ...


class CommunityOwnership:
    def __init__(self, store: SettingsPort, now: Callable[[], int]) -> None:
        self._store = store
        self._now = now

    @staticmethod
    def _key(actor: str) -> str:
        return f"shiftypad.community_ownership.{actor}"

    def status(self, actor: str) -> dict[str, Any]:
        row = self._store.get_setting(self._key(actor)) or {}
        record = row.get("verified")
        if not record:
            return {"verified": False}
        return {
            "verified": True,
            "verified_at": record["verified_at"],
            "community_uid_suffix": record["community_id"].partition("-")[2][-4:],
        }

    def issue(self, actor: str, session: str, identity: ShiftypadIdentity) -> dict[str, Any] | None:
        key = self._key(actor)
        current = self._store.get_setting(key)
        code = "NB-" + secrets.token_hex(8)
        identifier = secrets.token_urlsafe(18)
        expiry = self._now() + CHALLENGE_TTL
        pending = {
            "id": identifier,
            "session": session,
            "community_id": identity.community_id,
            "code_hash": hashlib.sha256(code.encode("utf-8")).hexdigest(),
            "expires_at": expiry,
        }
        next_row = {**(current or {}), "pending": pending}
        if not self._store.compare_and_set_setting(key, current, next_row):
            return None
        return {"id": identifier, "code": code, "expires_at": expiry}

    def pending(self, actor: str, session: str, identifier: str) -> dict[str, Any] | None:
        row = self._store.get_setting(self._key(actor)) or {}
        pending = row.get("pending")
        if not pending or pending["session"] != session or pending["id"] != identifier:
            return None
        if pending["expires_at"] <= self._now():
            self._store.compare_and_set_setting(self._key(actor), row, {**row, "pending": None})
            return None
        return row

    def confirm(
        self, actor: str, session: str, identifier: str, expected: dict[str, Any],
        identity: ShiftypadIdentity, profile: ShiftypadCommunityProfile,
    ) -> str:
        if self.pending(actor, session, identifier) != expected:
            return "expired"
        challenge = expected["pending"]
        if challenge["community_id"] != identity.community_id:
            return "mismatch"
        signature = profile.signature
        if not signature or not secrets.compare_digest(
            hashlib.sha256(signature.encode("utf-8")).hexdigest(), challenge["code_hash"],
        ):
            return "mismatch"
        verified = {"community_id": challenge["community_id"], "verified_at": self._now()}
        if not self._store.compare_and_set_setting(
            self._key(actor), expected, {"verified": verified, "pending": None},
        ):
            return "expired"
        return "verified"
