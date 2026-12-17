# SPDX-License-Identifier: GPL-3.0-or-later
"""批次估伤必须综合 Git 预检和引擎实际回报，不因矛盾丢失估算数字。"""

import json
import sys
from pathlib import Path

import pytest

from astrbot_plugin_nikke.features.solo_raid.builder import Member, Team
from astrbot_plugin_nikke.integrations.nikke_calc import engine


def _calculator(tmp_path: Path, source: str, **options) -> engine.SoloRaidDamageEngine:
    runner = tmp_path / "runner"
    runner.mkdir()
    (runner / "sim.py").write_text(source, encoding="utf-8")
    return engine.SoloRaidDamageEngine(
        tmp_path, {str(i): f"N{i}" for i in range(5)}, python=sys.executable, timeout=5, **options,
    )


def _team(index: int) -> Team:
    members = tuple(Member(str(i), f"N{i}", "Step1") for i in range(5))
    return Team(index=index, members=members, chain_ok=True)


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("reported_dirty", "trust", "expected_dirty"),
    [
        (False, engine.VERSION_TRUST_GIT_PINNED, False),
        (None, engine.VERSION_TRUST_GIT_PINNED, False),
        (True, engine.VERSION_TRUST_MISMATCH_OR_DIRTY, True),
    ],
)
async def test_clean_git_does_not_override_later_dirty_evidence(
    tmp_path: Path, monkeypatch, reported_dirty: bool | None, trust: str, expected_dirty: bool,
) -> None:
    # 固定开始时的 Git 证据；其余路径仍执行真实 Python 子进程与协议。
    monkeypatch.setattr(engine, "_inspect_git_repo", lambda _path: (True, engine.PINNED_COMMIT, False, ""))
    payload = {"total_damage": 123, "evaluator": {"commit": engine.PINNED_COMMIT, "dirty": reported_dirty}}
    calculator = _calculator(tmp_path, f"print({json.dumps(payload)!r})", require_git=True)
    result = await calculator.estimate((_team(4),))
    await calculator.aclose()
    assert calculator.active_process_count == 0
    assert result.available
    assert result.total == 123
    assert result.teams == (
        engine.EngineTeamEstimate(index=4, damage=123, commit=engine.PINNED_COMMIT, dirty=reported_dirty),
    )
    assert result.version_trust == trust
    assert result.dirty is expected_dirty
    assert result.version_ok is (not expected_dirty)



@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("output", "exit_code", "error", "total"),
    [
        ('progress\n{"total_damage":0}\n\n', 0, "", 0),
        ("completed", 0, "引擎输出不是 JSON", None),
        ("[]", 0, "引擎输出不是 JSON 对象", None),
        ('{"total_damage":true}', 0, "引擎结果缺少有效 total_damage", None),
        ('notice\n{"error":{"type":"暂不支持该队伍"}}', 2, "暂不支持该队伍", None),
        ("not json", 2, "未完成计算", None),
    ],
)
async def test_runner_result_contract_keeps_zero_and_distinguishes_failures(
    tmp_path: Path, output: str, exit_code: int, error: str, total: int | None,
) -> None:
    calculator = _calculator(tmp_path, (
        "import sys\n"
        f"print({output!r})\n"
        "print('未完成计算', file=sys.stderr)\n"
        f"sys.exit({exit_code})\n"
    ))
    try:
        result = await calculator.estimate((_team(3),))
    finally:
        await calculator.aclose()
    assert calculator.active_process_count == 0
    assert result.available
    assert result.total == total
    assert (result.teams[0].index, result.teams[0].damage, result.teams[0].error) == (3, total, error)


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("reported_commit", "reported_dirty"),
    [(engine.PINNED_COMMIT, True), ("a" * 40, False)],
)
async def test_shown_damage_does_not_hide_conflicting_evidence_after_cleanup_warning(
    tmp_path: Path, monkeypatch, reported_commit: str, reported_dirty: bool,
) -> None:
    monkeypatch.setattr(engine, "_inspect_git_repo", lambda _path: (True, engine.PINNED_COMMIT, False, ""))
    attempts = 0

    def clean_with_warning_once(pid, pgid, job, timeout):
        nonlocal attempts
        attempts += 1
        ok, message = engine._kill_managed_tree_sync(pid, pgid, job, timeout)
        return (False, "测试清理未确认") if ok and attempts == 1 else (ok, message)

    payload = {"total_damage": 98, "evaluator": {"commit": reported_commit, "dirty": reported_dirty}}
    calculator = _calculator(
        tmp_path, f"print({json.dumps(payload)!r})", require_git=True, _tree_killer=clean_with_warning_once,
    )
    try:
        result = await calculator.estimate((_team(2),))
    finally:
        await calculator.aclose()
    assert calculator.active_process_count == 0
    assert result.available and result.total is None
    assert result.teams[0].damage == 98
    assert result.cleanup_failures == ("测试清理未确认",)
    assert not result.version_ok
    assert result.version_trust == engine.VERSION_TRUST_MISMATCH_OR_DIRTY
    assert result.dirty is reported_dirty
