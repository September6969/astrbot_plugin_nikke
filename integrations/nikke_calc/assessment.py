# SPDX-License-Identifier: GPL-3.0-or-later
"""只汇总证据和结果；不访问文件、账户或子进程。"""

from __future__ import annotations

from dataclasses import dataclass

from .contracts import (
    ENGINE_REPO,
    LICENSE,
    PINNED_COMMIT,
    VERSION_TRUST_GIT_PINNED,
    VERSION_TRUST_MISMATCH_OR_DIRTY,
    VERSION_TRUST_SELF_REPORTED,
    VERSION_TRUST_UNVERIFIED,
    EngineEstimate,
    EngineTeamEstimate,
)


@dataclass(frozen=True, slots=True)
class GitEvidence:
    present: bool
    commit: str
    dirty: bool | None
    error: str

    def _is_clean_pin(self, mapping_commit: str) -> bool:
        return (
            self.commit == PINNED_COMMIT and self.dirty is False
            and (not mapping_commit or self.commit == mapping_commit)
        )

    def preflight(
        self, *, require_git: bool, allow_unverified: bool, mapping_commit: str,
    ) -> EngineEstimate | None:
        if not self.present:
            if require_git:
                return EngineEstimate(
                    False, reason="外部 nikke-calc 缺少独立 Git 仓库，无法核验固定基线版本。",
                )
            return None
        if self.error:
            return EngineEstimate(False, commit=self.commit, dirty=self.dirty, reason=self.error)
        if allow_unverified or self._is_clean_pin(mapping_commit):
            return None
        extra = (
            f"，名称映射声明={mapping_commit[:10]}"
            if mapping_commit and self.commit != mapping_commit else ""
        )
        return EngineEstimate(
            False,
            commit=self.commit,
            dirty=self.dirty,
            version_trust=VERSION_TRUST_MISMATCH_OR_DIRTY,
            reason=(
                f"外部 nikke-calc 版本校验失败（commit={self.commit[:10] or '未知'}, "
                f"dirty={self.dirty}，要求 {PINNED_COMMIT[:10]} 且工作区干净{extra}）。"
            ),
        )

    def completed_version(
        self, teams: tuple[EngineTeamEstimate, ...], mapping_commit: str,
    ) -> tuple[str, bool | None, str]:
        # 已解析的队伍结果即使清理有告警、不能计入总量，也可能含有会推翻 Git 预检的证据。
        reported_dirty = reported_mismatch = False
        for team in teams:
            if team.damage is not None:
                reported_dirty = reported_dirty or team.dirty is True
                reported_mismatch = reported_mismatch or bool(team.commit and team.commit != self.commit)
        dirty = True if reported_dirty else self.dirty
        trust = (
            VERSION_TRUST_GIT_PINNED
            if self._is_clean_pin(mapping_commit) and not reported_dirty and not reported_mismatch
            else VERSION_TRUST_MISMATCH_OR_DIRTY
        )
        return self.commit, dirty, trust


def _reported_version(
    teams: tuple[EngineTeamEstimate, ...], mapping_commit: str,
) -> tuple[str, bool | None, str]:
    commits = {team.commit for team in teams if team.commit}
    commit = next(iter(commits)) if len(commits) == 1 else ""
    if any(team.dirty is True for team in teams):
        dirty = True
    elif teams and all(team.dirty is False for team in teams):
        dirty = False
    else:
        dirty = None
    if not commit:
        trust = VERSION_TRUST_UNVERIFIED
    elif dirty is True or (mapping_commit and commit != mapping_commit) or commit != PINNED_COMMIT:
        trust = VERSION_TRUST_MISMATCH_OR_DIRTY
    elif dirty is False:
        trust = VERSION_TRUST_SELF_REPORTED
    else:
        trust = VERSION_TRUST_UNVERIFIED
    return commit, dirty, trust


def _version_text(commit: str, trust: str) -> tuple[str, str]:
    if trust == VERSION_TRUST_GIT_PINNED:
        return f"nikke-calc {commit[:10]}（{LICENSE}，Git 核验固定基线）", ""
    if trust == VERSION_TRUST_SELF_REPORTED:
        return (
            f"nikke-calc {commit[:10]}（{LICENSE}，引擎自报·未核验仓库）",
            "（缺少独立 Git 核验，仅为引擎自报版本，不适合可信基线对比）",
        )
    if trust == VERSION_TRUST_MISMATCH_OR_DIRTY:
        return (
            f"nikke-calc {commit[:10] if commit else '未知'}（{LICENSE}，版本不一致或工作区存在修改）",
            "（版本与固定基线不一致或存在未提交改动，结果不适合可信基线对比）",
        )
    return (
        f"nikke-calc 未核验版本（{LICENSE}，非可信固定基线）",
        "（未完成版本核验，结果不适合可信基线对比）",
    )


def assemble_estimate(
    git: GitEvidence, teams: tuple[EngineTeamEstimate, ...], *, mapping_commit: str,
) -> EngineEstimate:
    successes = [team for team in teams if team.damage is not None and not team.cleanup_error]
    if git.present:
        commit, dirty, trust = git.completed_version(teams, mapping_commit)
    else:
        commit, dirty, trust = _reported_version(teams, mapping_commit)
    label, version_note = _version_text(commit, trust)
    total = (
        sum(team.damage for team in successes if team.damage is not None)
        if teams and len(successes) == len(teams) else None
    )
    actual = f"{ENGINE_REPO}@{commit or 'unverified'}"
    note = (
        f"由外部 {actual}（{LICENSE}）{version_note}计算；"
        f"使用引擎默认敌人与已知赛季属性（基准 {ENGINE_REPO}@{PINNED_COMMIT}），未提供官方防御/HP 精确参数，因此不是官方伤害数值。"
    )
    errors = [f"第 {team.index} 队：{team.error}" for team in teams if team.error]
    if errors:
        note += " 部分队伍无法估伤：" + "；".join(errors)
    return EngineEstimate(
        True, teams=teams, total=total, commit=commit, dirty=dirty, label=label, note=note,
        version_trust=trust, cleanup_failures=tuple(team.cleanup_error for team in teams if team.cleanup_error),
    )


def batch_timeout_result(git: GitEvidence, failures: tuple[str, ...]) -> EngineEstimate:
    trust = (
        VERSION_TRUST_MISMATCH_OR_DIRTY
        if git.present and (git.commit != PINNED_COMMIT or git.dirty is not False)
        else VERSION_TRUST_UNVERIFIED
    )
    return EngineEstimate(
        False,
        commit=git.commit if git.present else "",
        dirty=git.dirty if git.present else None,
        version_trust=trust,
        cleanup_failures=failures,
        reason="外部 nikke-calc 批次计算超时，已中止本轮估算。"
        + (f"（清理告警：{'；'.join(failures)}）" if failures else ""),
    )
