# SPDX-License-Identifier: GPL-3.0-or-later
"""Nikke-calc 命令行的名称映射、输入与输出合同。"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any, Mapping
from urllib.parse import urlparse

from .contracts import COMMIT_SHA, ENGINE_REPO, EngineTeamEstimate

ELEMENT_CODES = {
    "燃烧": "작열", "风压": "풍압", "铁甲": "철갑", "电击": "전격", "水冷": "수냉",
    "Fire": "작열", "Wind": "풍압", "Iron": "철갑", "Electric": "전격", "Electronic": "전격", "Water": "수냉",
}


class EngineNameMappingError(ValueError):
    """角色名称映射文件不符合合同。"""


def load_name_mapping_with_meta(path: str | Path) -> tuple[dict[str, str], str]:
    """读取“本地角色名/name_code → 引擎官方名”映射及声明的 engine_commit。"""
    target = Path(path)
    if not target.is_file():
        raise EngineNameMappingError(f"未找到角色名称映射：{target.name}")
    try:
        payload = json.loads(target.read_text(encoding="utf-8"))
    except OSError as exc:
        raise EngineNameMappingError(f"名称映射无法读取：{target.name}") from exc
    except (UnicodeError, json.JSONDecodeError) as exc:
        raise EngineNameMappingError("名称映射不是合法 UTF-8 JSON") from exc
    if not isinstance(payload, Mapping) or payload.get("schema_version") != 1:
        raise EngineNameMappingError("名称映射 schema_version 必须为 1")
    if payload.get("engine_repo") != ENGINE_REPO:
        raise EngineNameMappingError(f"名称映射必须声明 engine_repo={ENGINE_REPO}")
    commit = str(payload.get("engine_commit") or "").strip().casefold()
    if not COMMIT_SHA.fullmatch(commit):
        raise EngineNameMappingError("名称映射 engine_commit 必须是 40 位小写 SHA")
    source = str(payload.get("source_url") or "")
    parsed = urlparse(source)
    if parsed.scheme != "https" or not parsed.netloc or parsed.username or parsed.password:
        raise EngineNameMappingError("名称映射 source_url 必须是无凭据 HTTPS")
    names = payload.get("names")
    if not isinstance(names, Mapping) or not names:
        raise EngineNameMappingError("名称映射 names 必须是非空对象")
    result: dict[str, str] = {}
    for local, official in names.items():
        if not isinstance(local, str) or not local.strip() or not isinstance(official, str) or not official.strip():
            raise EngineNameMappingError("名称映射的键和值都必须是非空字符串")
        result[local.strip()] = official.strip()
    return result, commit


def load_name_mapping(path: str | Path) -> dict[str, str]:
    """读取“本地角色名/name_code → 引擎官方名”映射；不内置任何游戏名称表。"""
    mapping, _ = load_name_mapping_with_meta(path)
    return mapping


def _engine_name(member: Any, mapping: Mapping[str, str]) -> str | None:
    for key in (
        str(getattr(member, "name_code", "") or "").strip(),
        str(getattr(member, "resource_id", "") or "").strip(),
        str(getattr(member, "name", "") or "").strip(),
    ):
        if key and key in mapping:
            return mapping[key]
    return None


def build_request(team: Any, boss_element: str, mapping: Mapping[str, str]) -> dict[str, Any]:
    squad = [_engine_name(member, mapping) for member in getattr(team, "members", ())]
    if any(name is None for name in squad):
        raise EngineNameMappingError("队伍中有成员缺少引擎官方名映射")
    request: dict[str, Any] = {
        "squad": squad,
        "sim": {"duration": 180, "expected": True, "seed": 0},
    }
    code = ELEMENT_CODES.get(str(boss_element or "").strip())
    if code:
        request["enemy"] = {"code": code}
    return request


def _last_json(stdout: bytes) -> Any:
    # 最后一行是协议内容，前面的进度日志不影响解析。
    lines = stdout.decode("utf-8", errors="replace").strip().splitlines()
    if not lines:
        raise ValueError("引擎输出为空")
    return json.loads(lines[-1])


def decode_team_output(
    index: int, stdout: bytes, stderr: bytes, returncode: int, cleanup_error: str,
) -> EngineTeamEstimate:
    """解析一次已收尾的子进程结果；缺值和零伤害之间不做隐式转换。"""
    def failure(message: str) -> EngineTeamEstimate:
        return EngineTeamEstimate(index, None, message, cleanup_error=cleanup_error)

    invalid_json = False
    try:
        payload = _last_json(stdout)
    except (ValueError, RecursionError):
        payload = None
        invalid_json = True
    error = payload.get("error") if isinstance(payload, Mapping) else None
    if returncode != 0:
        detail = str(error.get("message") or error.get("type") or "") if isinstance(error, Mapping) else ""
        return failure(detail or stderr.decode("utf-8", errors="replace").strip()[:200] or "引擎返回非零状态")
    if invalid_json:
        return failure("引擎输出不是 JSON")
    if not isinstance(payload, Mapping):
        return failure("引擎输出不是 JSON 对象")
    if isinstance(error, Mapping):
        return failure(str(error.get("message") or "引擎输入错误"))
    if error not in (None, "", False):
        return failure("引擎返回异常错误字段")
    damage = payload.get("total_damage")
    if isinstance(damage, bool) or not isinstance(damage, int) or damage < 0:
        return failure("引擎结果缺少有效 total_damage")
    reported = payload.get("evaluator")
    evaluator = reported if isinstance(reported, Mapping) else {}
    commit = str(evaluator.get("commit") or "").strip().casefold()
    dirty = evaluator.get("dirty")
    return EngineTeamEstimate(
        index=index,
        damage=damage,
        error=cleanup_error and f"进程树清理异常：{cleanup_error}",
        commit=commit if COMMIT_SHA.fullmatch(commit) else "",
        dirty=dirty if isinstance(dirty, bool) else None,
        cleanup_error=cleanup_error,
    )
