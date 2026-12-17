# SPDX-License-Identifier: GPL-3.0-or-later
"""外部估伤端口的公开结果和固定版本标识。"""

from __future__ import annotations

import re
from dataclasses import dataclass

ENGINE_REPO = "Jgaram/nikke-calc"
PINNED_COMMIT = "67835ca3033a95482749ea2db35a8ee2a0856a92"
ENGINE_SOURCE_URL = f"https://github.com/{ENGINE_REPO}/tree/{PINNED_COMMIT}"
ENGINE_PAGE_URL = "https://nikkehub.com/zh-tw/about"
LICENSE = "MIT"

VERSION_TRUST_GIT_PINNED = "git_verified_pinned"
VERSION_TRUST_SELF_REPORTED = "self_reported_unverified"
VERSION_TRUST_UNVERIFIED = "unverified"
VERSION_TRUST_MISMATCH_OR_DIRTY = "mismatch_or_dirty"

COMMIT_SHA = re.compile(r"^[0-9a-f]{40}$")


@dataclass(frozen=True, slots=True)
class EngineTeamEstimate:
    index: int
    damage: int | None
    error: str = ""
    commit: str = ""
    dirty: bool | None = None
    cleanup_error: str = ""


@dataclass(frozen=True, slots=True)
class EngineEstimate:
    available: bool
    teams: tuple[EngineTeamEstimate, ...] = ()
    total: int | None = None
    commit: str = ""
    dirty: bool | None = None
    label: str = ""
    note: str = ""
    reason: str = ""
    version_trust: str = VERSION_TRUST_UNVERIFIED
    cleanup_failures: tuple[str, ...] = ()

    @property
    def version_ok(self) -> bool:
        """仅当由独立 .git 核验为固定 clean commit 时才返回 True；自报版本绝不视为 True。"""
        return self.version_trust == VERSION_TRUST_GIT_PINNED
