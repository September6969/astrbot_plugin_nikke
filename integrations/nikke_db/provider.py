# SPDX-License-Identifier: GPL-3.0-or-later
"""Nikke-DB 资源适配器。

负责角色/皮肤 ID 映射、canonical Spine identity、Spine 索引与版本探测、
并发锁管理以及负缓存退避机制。角色官方视觉不再通过 FB URL 提供。
"""

from __future__ import annotations

import json
import hashlib
import logging
import re
import threading
import time
from dataclasses import dataclass
from pathlib import Path
from urllib.parse import quote

import httpx
import asyncio
from ..spine.deadline import remaining
from .freshness import MetadataRefresh
from .index_view import IndexView, unique_object_fields, write_index

try:
    from ...features.character.master_resolver import CharacterMasterResolver
except ImportError:
    from astrbot_plugin_nikke.features.character.master_resolver import CharacterMasterResolver

logger = logging.getLogger("nikke.nikke_db")


@dataclass(frozen=True, slots=True)
class SpineBundleSource:
    """由上游 Git tree 真实文件记录解析出的、固定版本 Spine bundle。"""

    asset_id: str
    source_version: str
    runtime_version: str | float | None
    urls: dict[str, str]
    blob_hashes: dict[str, str]
    commit_sha: str | None = None


class NikkeDbProvider:
    L2D_CDN = "https://raw.githubusercontent.com/Nikke-db/Nikke-db.github.io/main/l2d"
    INDEX_URL = "https://raw.githubusercontent.com/Nikke-db/Nikke-db.github.io/main/js/json/l2d.json"
    INDEX_PAGES_URL = "https://nikke-db.github.io/js/json/l2d.json"
    GITHUB_API = "https://api.github.com/repos/Nikke-db/Nikke-db.github.io"
    GITHUB_HEADERS = {
        "User-Agent": "astrbot-plugin-nikke-spine-portrait",
        "Accept": "application/vnd.github+json",
    }

    INDEX_TTL = 12 * 3600  # 12 小时本地索引缓存
    L2D_TREE_TTL = 12 * 3600
    NEGATIVE_CACHE_TTL = 600  # 10 分钟失败退避冷却

    NIKKE_DB_ID_OVERRIDES: dict[str, str] = {}
    COSTUME_OVERRIDES: dict[str, str] = {
        "c010_02": "c010_02",
        "c010_03": "c010_03",
    }
    # 仅登记已实际读取 skeleton 头部并记录 SHA-256 的版本；未知 canonical ID 仍返回 None。
    VERIFIED_SPINE_VERSIONS: dict[str, tuple[str, str]] = {
        "c010": ("4.0", "c7cf080108f99c048b7a2681be9cf635a750c5f7367c67fac2e5dd60aa3451a1"),
        "c010_01": ("4.0", "76c7a8b528fd02eb7a7db433b67fcb2c6bcbc2a51966fcd2f2d663ea97309156"),
        "c010_02": ("4.0", "00f3a7c1c3ac873c13a09e30d785636a2e5ff3c26835de889ef0cba9b45b792b"),
        "c010_03": ("4.1", "6ce465eced20ef1ef336debeb39497b5567e5840c66dc5427fe764701d76998f"),
    }
    _ID_PATTERN = re.compile(r"[a-z0-9]+(?:[_-][a-z0-9]+)*")

    def __init__(
        self,
        cache_dir: str | Path,
        asset_dir: str | Path,
        *,
        remote: bool = False,
        master_resolver: CharacterMasterResolver | None = None,
    ):
        self.cache_dir = Path(cache_dir)
        self.asset_dir = Path(asset_dir)
        self.remote = remote

        self._failed: dict[str, float] = {}
        self._locks: dict[str, threading.Lock] = {}
        self._global_lock = threading.Lock()

        self._index: IndexView | None = None
        self._rejected_index_ids: frozenset[str] = frozenset()
        self._index_loaded_at: float = 0
        self._l2d_tree: dict[str, object] | None = None
        self._l2d_tree_loaded_at: float = 0
        self._tree_lock = threading.Lock()
        self._index_lock = threading.Lock()
        journal = self.cache_dir / "nikke-db" / "index" / "directory-refresh.json" if remote else None
        self.metadata = MetadataRefresh(lambda: time.monotonic(), lambda: time.time(), journal=journal)

        self.costume_errors: list[str] = []
        self.costume_character_map: dict[str, str] = {}
        self.costume_render_map: dict[str, str] = {}
        self.costume_map = self._load_costume_map()
        self.master_resolver: CharacterMasterResolver | None = (
            master_resolver if master_resolver is not None else self._load_master_resolver()
        )

    def _load_master_resolver(self) -> CharacterMasterResolver | None:
        candidate_paths = [
            self.asset_dir / "data" / "character_master.json",
            self.asset_dir / "character_master.json",
            (Path(__file__).resolve().parents[2] / "assets" / "data" / "character_master.json") if (Path(__file__).resolve().parents[2] / "assets" / "data" / "character_master.json").exists() else (Path(__file__).resolve().parent / "assets" / "data" / "character_master.json"),
            (Path(__file__).resolve().parents[2] / "assets" / "character_master.json") if (Path(__file__).resolve().parents[2] / "assets" / "character_master.json").exists() else (Path(__file__).resolve().parent / "assets" / "character_master.json"),
        ]
        for p in candidate_paths:
            if p.is_file():
                try:
                    return CharacterMasterResolver(p)
                except Exception as exc:
                    logger.warning("Failed to load %s in NikkeDbProvider: %s", p, exc)
        return None

    def _is_default_costume_for_resource(
        self, resource_id: int | str, costume_id: int | str | None
    ) -> bool:
        if costume_id is None:
            return True
        if costume_id in (0, "0", "default", ""):
            return True
        if hasattr(self, "master_resolver") and self.master_resolver is not None:
            return self.master_resolver.is_default_costume(resource_id, costume_id)
        return False

    def _load_costume_map(self) -> dict[str, str]:
        """读取严格的已核验皮肤映射；坏条目不能进入运行时合同。"""
        path = self.asset_dir / "data" / "costumes.json"
        if not path.is_file():
            path = self.asset_dir / "costumes.json"
        try:
            raw = json.loads(path.read_text(encoding="utf-8"))
        except FileNotFoundError:
            self.costume_errors.append("costumes.json 不存在")
            return {}
        except (OSError, ValueError) as exc:
            self.costume_errors.append(f"costumes.json 无法读取: {type(exc).__name__}")
            return {}
        if not isinstance(raw, dict) or raw.get("schema_version") not in {2, 3}:
            self.costume_errors.append("costumes.json 必须使用 schema_version=2 或 3")
            return {}
        entries = raw.get("entries")
        if not isinstance(entries, list):
            self.costume_errors.append("costumes.json 缺少 entries 数组")
            return {}

        verified: dict[str, str] = {}
        for row in entries:
            if not isinstance(row, dict):
                self.costume_errors.append("非法皮肤映射条目")
                continue
            key = self._normalize_id_component(row.get("costume_id"))
            spine = row.get("spine")
            if isinstance(spine, dict):
                mode = spine.get("mode")
                value = self._normalize_id_component(spine.get("asset_id"))
                raw_skin = spine.get("skin_name")
                skin = self._normalize_id_component(raw_skin) if isinstance(raw_skin, str) else ""
                if mode not in {"independent_asset", "shared_skin"} or (mode == "independent_asset" and raw_skin is not None) or (mode == "shared_skin" and not skin):
                    self.costume_errors.append(f"非法皮肤 Spine 表示: {row!r}")
                    continue
                render_id = value if mode == "independent_asset" else f"{value}@{skin}"
            else:  # schema v2 兼容读取；禁止据此推导任何缺失 Costume。
                value = self._normalize_id_component(row.get("spine_asset_id"))
                render_id = value
            owner = self._normalize_id_component(row.get("character_resource_id"))
            source = row.get("source")
            source_hash = row.get("source_sha256")
            checked_at = row.get("verified_at")
            if (
                not key or key in {"0", "default"} or not value or not value.startswith("c")
                or not owner or not isinstance(source, str) or not source.strip()
                or not isinstance(source_hash, str) or not re.fullmatch(r"[0-9a-fA-F]{64}", source_hash)
                or not isinstance(checked_at, str) or not checked_at.strip()
            ):
                self.costume_errors.append(f"非法皮肤映射: {row!r}")
                continue
            if key in verified:
                self.costume_errors.append(f"重复皮肤映射: {key}")
                continue
            verified[key] = value
            self.costume_character_map[key] = self.normalize_resource_id(owner)
            self.costume_render_map[key] = render_id
        return verified

    def get_character_lock(self, character_id: str) -> threading.Lock:
        with self._global_lock:
            if character_id not in self._locks:
                self._locks[character_id] = threading.Lock()
            return self._locks[character_id]

    def is_failed(self, key: str) -> bool:
        return self._failed.get(key, 0) > time.monotonic()

    def mark_failed(self, key: str, duration: float | None = None) -> None:
        self._failed[key] = time.monotonic() + (duration if duration is not None else self.NEGATIVE_CACHE_TTL)

    @classmethod
    def _normalize_id_component(cls, value: object) -> str:
        if isinstance(value, bool):
            return ""
        if type(value) is int:
            return str(value) if value >= 0 else ""
        if not isinstance(value, str):
            return ""
        candidate = value.strip().lower()
        return candidate if cls._ID_PATTERN.fullmatch(candidate) else ""

    @classmethod
    def normalize_resource_id(cls, resource_id: int | str) -> str:
        s = cls._normalize_id_component(resource_id)
        if s.startswith("c") and s[1:].isdigit():
            return s
        if s.isdigit():
            return f"c{s.zfill(3)}"
        return s if s else "missing"

    @classmethod
    def classify_costume_id(cls, costume_id: int | str | None) -> tuple[str, str]:
        """返回 ``(状态, 规范化令牌)``，严格区分默认、未知与非法皮肤。"""
        if costume_id is None:
            return "default", "default"
        if isinstance(costume_id, bool):
            return "invalid", "invalid"
        if type(costume_id) is int:
            if costume_id == 0:
                return "default", "default"
            if costume_id < 0:
                return "invalid", "invalid"
        if isinstance(costume_id, str) and not costume_id.strip():
            return "default", "default"
        normalized = cls._normalize_id_component(costume_id)
        if normalized in {"0", "default"}:
            return "default", "default"
        if not normalized:
            return "invalid", "invalid"
        return "known", normalized

    def costume_cache_token(
        self, costume_id: int | str | None, resource_id: int | str | None = None
    ) -> tuple[str, str]:
        """结合当前映射把皮肤令牌分成 default/known/unknown/invalid。"""
        if resource_id is not None and self._is_default_costume_for_resource(resource_id, costume_id):
            return "default", "default"
        state, token = self.classify_costume_id(costume_id)
        if state != "known":
            return state, token
        mapped = self.COSTUME_OVERRIDES.get(token) or self.costume_map.get(token)
        if mapped is None:
            return "unknown", f"unknown:{token}"
        normalized_mapping = self._normalize_id_component(mapped)
        if not normalized_mapping:
            return "invalid", f"invalid:{token}"
        return "known", f"known:{token}:{normalized_mapping}"

    def resolve_character_id(self, resource_id: int | str, costume_id: int | str | None = None) -> str:
        res_str = self._normalize_id_component(resource_id)
        if not res_str:
            return "missing"
        default_id = self.NIKKE_DB_ID_OVERRIDES.get(res_str) or self.normalize_resource_id(res_str)

        if self._is_default_costume_for_resource(resource_id, costume_id):
            return default_id

        state, token = self.costume_cache_token(costume_id, resource_id=resource_id)
        if state == "default":
            return default_id
        if state == "known":
            costume_key = token.split(":", 2)[1]
            mapped = self.COSTUME_OVERRIDES.get(costume_key) or self.costume_map.get(costume_key)
            normalized_mapping = self._normalize_id_component(mapped)
            owner = self.costume_character_map.get(costume_key)
            if owner is not None and owner != default_id:
                return "missing"
            return normalized_mapping or "missing"

        # 未知或非法皮肤禁止回退到默认角色，否则会把另一套立绘伪装成目标皮肤。
        return "missing"

    def resolve_render_id(self, resource_id: int | str, costume_id: int | str | None = None) -> str:
        """返回 manifest 专用 render ID；shared skin 不与默认 skeleton 共用键。"""
        default_id = self.resolve_character_id(resource_id)
        if default_id == "missing":
            return "missing"
        if self._is_default_costume_for_resource(resource_id, costume_id):
            return default_id
        state, token = self.costume_cache_token(costume_id, resource_id=resource_id)
        if state == "default":
            return default_id
        if state != "known":
            return "missing"
        costume_key = token.split(":", 2)[1]
        owner = self.costume_character_map.get(costume_key)
        if owner is not None and owner != default_id:
            return "missing"
        return self.costume_render_map.get(costume_key, "missing")

    def resolve_spine_asset_id(
        self,
        resource_id: int | str,
        costume_id: int | str | None = None,
        *,
        allow_remote: bool = False,
    ) -> str:
        """返回已在 L2D 索引中存在的 canonical cXXX/cXXX_YY。"""
        character_id = self.resolve_character_id(resource_id, costume_id)
        if character_id == "missing":
            return "missing"
        index = self.get_l2d_index(allow_remote=allow_remote)
        return character_id if character_id in index else "missing"

    @classmethod
    def compute_cache_key(
        cls,
        character_id: str,
        costume_id: str | int | None = None,
        source_version: str | None = None,
        runtime_version: str | None = None,
        renderer_version: str = "1.0",
        animation: str | None = None,
    ) -> str:
        _, costume_token = cls.classify_costume_id(costume_id)
        parts = [
            str(character_id or "unknown"),
            costume_token,
            str(source_version or "src"),
            str(runtime_version or "none"),
            str(renderer_version),
        ]
        if animation:
            parts.append(str(animation))
        return "_".join(parts)

    def note_official_directory(self, rows):
        if self.remote:
            return self.metadata.note_directory((self.normalize_resource_id(row.get("resource_id")) for row in rows
                                                if isinstance(row, dict)), self._refresh_metadata)
        return None

    def request_metadata_refresh(self, key):
        if self.remote and self.metadata.valid(key):
            return self.metadata.submit((key,), self._refresh_metadata)
        return None

    def retry_pending_metadata(self):
        # 复用调度器时钟；没有真实缺图时不产生任何网络请求。
        return self.metadata.submit((), self._refresh_metadata) if self.remote else None

    def _refresh_metadata(self, local_only=False):
        deadline = time.monotonic() + 15
        try:
            if not local_only:
                self.get_l2d_index(_force=True, deadline=deadline)
                self.get_l2d_file_tree(_force=True, deadline=deadline)
                # 直接查询仍走原来的小队列；非就绪响应不会清理该身份。
                self.metadata.ready([
                    key for key in self.metadata.targets()
                    if self.resolve_spine_bundle_source(key, allow_remote=False, deadline=deadline) is not None
                ])
            self._check_directory_snapshot(deadline)
        except TimeoutError:
            # 未核验部分已经记账。定时器下次从本地树断点继续，不增加网络预算。
            logger.info("素材元数据复查超过预算")

    def _check_directory_snapshot(self, deadline):
        revision, batch = self.metadata.directory_batch()
        if not batch:
            return
        tree = self.get_l2d_file_tree(allow_remote=False, deadline=deadline) if revision else None
        current = tree is not None and tree.get("commit_sha") == revision
        # 先按目录建一次分组，避免每个新编号都把整棵文件树重新扫描一遍。
        by_id = {}
        if current:
            for row in tree["entries"]:
                by_id.setdefault(row["path"].split("/", 2)[1], []).append(row)
        progressed = False
        try:
            while batch:
                results = []
                try:
                    for key in batch:
                        remaining(deadline)
                        source = self._bundle_in_snapshot(key, "setup", revision, by_id.get(key, [])) if current else None
                        results.append((key, source is not None if current else None))
                finally:
                    if results:
                        self.metadata.directory_checked(results)
                        progressed = True
                _, batch = self.metadata.directory_batch()
        finally:
            if progressed:
                self.metadata.checkpoint_directory()

    def metadata_status(self):
        state = self.metadata.status()
        state["tree_commit"] = (self._l2d_tree or {}).get("commit_sha")
        view = self._index
        state["index_ambiguous_count"] = len(self._rejected_index_ids | (view.ambiguous.keys() if view else set()))
        for key, failure in (("index", "index:l2d"), ("tree", "index:l2d-tree")):
            state["sources"][key]["retry_in"] = max(state["retry_in"], self._failed.get(failure, 0) - time.monotonic())
        return state

    def metadata_health(self):
        from datetime import datetime, timezone
        from math import ceil
        def stamp(t):
            return datetime.fromtimestamp(t, timezone.utc).strftime("%m-%d %H:%MZ") if t else "无"
        state = self.metadata_status()
        mode = "允许联网" if self.remote else "离线"
        tree = (state["tree_commit"] or "未知")[:12]
        rows = [f"素材元数据：{mode} · 树版本={tree} · 待复查身份={state['pending']}"
                f" · 排队身份={state['backlog']} · 索引歧义 ID={state['index_ambiguous_count']}"]
        if state["directory_unverified"]:
            rows.append(f"最终一轮未能核验，已用完复查预算：累计 {state['directory_unverified']} 个；可按需重新查询。")
        if state["directory_unpublished"]:
            rows.append(f"已用完复查预算，最后一次有效文件树仍未配齐：累计 {state['directory_unpublished']} 项。")
        if state["directory_over_capacity"]:
            rows.append("目录或待查身份超过容量，未推进目录水位；请检查官方目录，下次读取时重试。")
        if not state["directory_durable"]:
            rows.append("目录复查进度暂未持久化，请检查缓存目录。")
        for key, label in (("index", "索引"), ("tree", "文件树")):
            src = state["sources"][key]
            rows.append(f"{label}：读取={src['last_read']}，尝试={stamp(src['attempt_at'])}，上次取回={stamp(src['fetched_at'])}，"
                        f"结果={src['result']}，下次按需复查等待={ceil(src['retry_in'])}秒")
        return "\n".join(rows)

    def close(self):
        self.metadata.close()

    def _fetch_index(self, deadline):
        async def fetch():
            async with asyncio.timeout(remaining(deadline)):
                async with httpx.AsyncClient(timeout=remaining(deadline, 5)) as client:
                    try:
                        response = await client.get(self.INDEX_URL)
                        response.raise_for_status()
                    except httpx.HTTPError as exc:
                        if isinstance(exc, httpx.HTTPStatusError) and exc.response.status_code == 429:
                            raise
                        response = await client.get(self.INDEX_PAGES_URL, timeout=remaining(deadline, 5))
                        response.raise_for_status()
                    return response.json(object_pairs_hook=unique_object_fields)
        return asyncio.run(fetch())

    def _visible_index(self):
        view = self._index
        if view is None:
            return {}
        rejected = self._rejected_index_ids
        if rejected and rejected & view.entries.keys():
            return {k: row for k, row in view.entries.items() if k not in rejected}
        return view.entries

    def get_l2d_index(self, *, allow_remote=True, _force=False, deadline=None):
        timeout = remaining(deadline)
        if not self._index_lock.acquire(timeout=0 if not allow_remote else timeout if timeout is not None else -1):
            if not allow_remote:
                return self._visible_index()
            raise TimeoutError("等待素材索引超出预算")
        try:
            return self._get_l2d_index(allow_remote=allow_remote, _force=_force, deadline=deadline)
        finally:
            self._index_lock.release()

    def _get_l2d_index(self, *, allow_remote: bool, _force: bool, deadline) -> dict[str, dict]:
        """读取 L2D 索引；角色卡路径可明确禁止为单个角色触发索引网络请求。"""
        now = time.monotonic()
        if self._index is not None and not _force and (now - self._index_loaded_at) < self.INDEX_TTL:
            self.metadata.read("index", "memory")
            return self._visible_index()

        index_file = self.cache_dir / "nikke-db" / "index" / "l2d.json"
        cached = self._index
        mtime_ns = None
        try:
            stat = index_file.stat()
            mtime_ns = stat.st_mtime_ns
            age = max(0.0, time.time() - stat.st_mtime)
            raw = json.loads(index_file.read_text(encoding="utf-8"), object_pairs_hook=unique_object_fields)
            disk = IndexView.parse(raw, cache=True)
            if self._index is None or now - age >= self._index_loaded_at:
                self._index = cached = disk
                self._index_loaded_at = now - age
                self.metadata.read("index", "disk", time.time() - age)
                if age < self.INDEX_TTL and not _force:
                    return self._visible_index()
        except (OSError, ValueError):
            pass

        if allow_remote and self.remote and not self.is_failed("index:l2d") and self.metadata.begin("index", _force):
            try:
                if deadline is None:
                    with httpx.Client(timeout=5) as client:
                        try:
                            resp = client.get(self.INDEX_URL)
                            resp.raise_for_status()
                        except httpx.HTTPError as exc:
                            if isinstance(exc, httpx.HTTPStatusError) and exc.response.status_code == 429:
                                raise
                            resp = client.get(self.INDEX_PAGES_URL)
                            resp.raise_for_status()
                        data = resp.json(object_pairs_hook=unique_object_fields)
                else:
                    data = self._fetch_index(deadline)
                parsed = IndexView.parse(data)
                # 新快照落盘失败时，已观察到的歧义也不能在这个进程借旧记录恢复成“唯一”。
                guarded = self.VERIFIED_SPINE_VERSIONS.keys() | (cached.entries.keys() if cached else set())
                self._rejected_index_ids = frozenset(parsed.ambiguous) | (self._rejected_index_ids & guarded)
                if not parsed.entries:
                    if cached is None:
                        self._index = parsed
                        write_index(index_file, data, deadline, keep_mtime_ns=0)
                    else:
                        candidate, changed = cached.quarantine_previous(parsed, self.VERIFIED_SPINE_VERSIONS)
                        self._index = candidate
                        if changed:
                            write_index(index_file, candidate.as_rows(), deadline, keep_mtime_ns=mtime_ns or 0)
                    raise ValueError("索引没有可唯一确定的记录")
                write_index(index_file, data, deadline)
                self._index = parsed
                self._rejected_index_ids = frozenset()
                self._index_loaded_at = time.monotonic()
                self.metadata.done("index")
                return parsed.entries
            except TimeoutError as exc:
                self.metadata.done("index", exc)
                raise
            except (httpx.HTTPError, OSError, ValueError) as exc:
                self.metadata.done("index", exc)
                logger.info("Nikke-DB L2D index unavailable: %s", type(exc).__name__)
                self.mark_failed("index:l2d", 300)

        # 过期数据可继续展示，读取旧数据不延长刷新期限。
        return self._visible_index()

    def index_id_ambiguous(self, key: str) -> bool:
        view = self._index
        return key in self._rejected_index_ids or (view is not None and key in view.ambiguous)

    def resolve_spine_version(
        self, character_id: str, *, allow_remote: bool = True
    ) -> float | str | None:
        """解析 Spine 版本；默认可刷新索引，角色卡热路径应传 ``False``。"""
        index = self.get_l2d_index(allow_remote=allow_remote)
        if self.index_id_ambiguous(character_id):
            return None
        entry = index.get(character_id)
        verified = self.VERIFIED_SPINE_VERSIONS.get(character_id)
        if verified is not None:
            return verified[0]
        if entry and isinstance(entry, dict) and "version" in entry:
            return entry["version"]
        return None

    @staticmethod
    def _valid_tree_sha(value: object) -> bool:
        return isinstance(value, str) and re.fullmatch(r"[0-9a-f]{40}", value) is not None

    @classmethod
    def _validated_l2d_tree(cls, payload: object) -> dict[str, object] | None:
        if not isinstance(payload, dict):
            return None
        commit_sha = payload.get("commit_sha")
        tree_sha = payload.get("tree_sha")
        entries = payload.get("entries")
        if (
            not cls._valid_tree_sha(commit_sha)
            or not cls._valid_tree_sha(tree_sha)
            or not isinstance(entries, list)
            or len(entries) > 20000
        ):
            return None
        validated: list[dict[str, str]] = []
        for item in entries:
            if not isinstance(item, dict):
                continue
            path, sha, kind = item.get("path"), item.get("sha"), item.get("type")
            if (
                not isinstance(path, str)
                or not path.startswith("l2d/")
                or "\\" in path
                or any(part in {"", ".", ".."} for part in path.split("/"))
                or not isinstance(sha, str)
                or not cls._valid_tree_sha(sha)
                or not isinstance(kind, str)
                or kind not in {"blob", "tree"}
            ):
                continue
            validated.append({"path": path, "sha": sha, "type": kind})
        if not validated:
            return None
        validated.sort(key=lambda row: row["path"])
        return {"commit_sha": commit_sha, "tree_sha": tree_sha, "entries": validated}

    def get_l2d_file_tree(self, *, allow_remote: bool = True, deadline: float | None = None, _force: bool = False) -> dict[str, object] | None:
        timeout = remaining(deadline)
        acquired = self._tree_lock.acquire(timeout=0 if not allow_remote else timeout if timeout is not None else -1)
        if not acquired:
            if not allow_remote:
                return self._l2d_tree
            raise TimeoutError("等待 Spine 文件树超出总预算")
        try:
            return self._get_l2d_file_tree(allow_remote=allow_remote, deadline=deadline, _force=_force)
        finally:
            self._tree_lock.release()

    def _get_l2d_file_tree(self, *, allow_remote: bool, deadline: float | None, _force: bool) -> dict[str, object] | None:
        """读取缓存或 GitHub 的固定 L2D 文件树；不依赖推测的文件名。"""
        now = time.time()
        remaining(deadline)
        if self._l2d_tree is not None and not _force and now - self._l2d_tree_loaded_at < self.L2D_TREE_TTL:
            self.metadata.read("tree", "memory")
            return self._l2d_tree

        cache_path = self.cache_dir / "nikke-db" / "index" / "l2d-tree.json"
        cached: dict[str, object] | None = None
        try:
            raw_cache = json.loads(cache_path.read_text(encoding="utf-8"))
            cached = self._validated_l2d_tree(raw_cache)
            fetched_at = raw_cache.get("fetched_at") if isinstance(raw_cache, dict) else None
            if cached is not None:
                stamp = min(fetched_at, now) if type(fetched_at) in (int, float) and 0 < fetched_at <= now + self.L2D_TREE_TTL else 0
                if self._l2d_tree is None or stamp >= self._l2d_tree_loaded_at:
                    self._l2d_tree, self._l2d_tree_loaded_at = cached, stamp
                    self.metadata.read("tree", "disk", stamp)
                if not _force and now - self._l2d_tree_loaded_at < self.L2D_TREE_TTL:
                    return self._l2d_tree
        except (OSError, UnicodeError, ValueError):
            pass

        if allow_remote and self.remote and not self.is_failed("index:l2d-tree") and self.metadata.begin("tree", _force):
            try:
                commit_sha, tree_sha, tree_response = self._fetch_remote_l2d_tree(deadline)
                tree_response.raise_for_status()
                if len(tree_response.content) > 12 * 1024 * 1024:
                    raise ValueError("GitHub L2D tree 响应超过大小限制")
                tree_payload = tree_response.json()
                if not isinstance(tree_payload, dict) or tree_payload.get("truncated") is not False:
                    raise ValueError("GitHub L2D tree 不完整")
                if "sha" in tree_payload and tree_payload["sha"] != tree_sha:
                    raise ValueError("树版本不匹配")
                raw_entries = tree_payload.get("tree")
                if not isinstance(raw_entries, list) or len(raw_entries) > 20000:
                    raise ValueError("GitHub L2D tree 结构无效")
                scoped = [r for r in raw_entries if isinstance(r, dict) and str(r.get("path", "")).startswith("l2d/")]
                candidate = self._validated_l2d_tree(
                    {
                        "commit_sha": commit_sha,
                        "tree_sha": tree_sha,
                        "entries": scoped,
                    }
                )
                if candidate is None or len(candidate["entries"]) != len(scoped) or len({r["path"] for r in scoped}) != len(scoped):
                    raise ValueError("GitHub L2D tree 缺少有效资源项")
                candidate["fetched_at"] = now
                remaining(deadline)
                cache_path.parent.mkdir(parents=True, exist_ok=True)
                temporary = cache_path.with_name(f".{cache_path.name}.{threading.get_ident()}.tmp")
                try:
                    temporary.write_text(json.dumps(candidate, ensure_ascii=False, sort_keys=True), encoding="utf-8")
                    remaining(deadline)
                    temporary.replace(cache_path)
                finally:
                    temporary.unlink(missing_ok=True)
                validated = self._validated_l2d_tree(candidate)
                if validated is not None:
                    self._l2d_tree = validated
                    self._l2d_tree_loaded_at = now
                    self.metadata.done("tree", revision=commit_sha)
                    return validated
            except TimeoutError as exc:
                self.metadata.done("tree", exc)
                # 调用者预算不足不是 upstream 故障，不污染全局失败冷却。
                raise
            except (httpx.HTTPError, OSError, UnicodeError, ValueError, TypeError, AttributeError) as exc:
                self.metadata.done("tree", exc)
                logger.info("Nikke-DB L2D tree unavailable: %s", type(exc).__name__)
                self.mark_failed("index:l2d-tree", 300)

        # 保留旧树作为读取回退，失败退避结束后仍可刷新。
        return self._l2d_tree or cached

    @classmethod
    def _commit_tree_identity(cls, response: httpx.Response) -> tuple[str, str]:
        """commit 元数据只在此解析一次，同步与限时路径共用同一校验（AUD-020）。"""
        response.raise_for_status()
        payload = response.json()
        commit_sha = payload.get("sha") if isinstance(payload, dict) else None
        commit_info = payload.get("commit") if isinstance(payload, dict) else None
        tree_info = commit_info.get("tree") if isinstance(commit_info, dict) else None
        tree_sha = tree_info.get("sha") if isinstance(tree_info, dict) else None
        if not cls._valid_tree_sha(commit_sha) or not cls._valid_tree_sha(tree_sha):
            raise ValueError("GitHub commit 元数据无效")
        return commit_sha, tree_sha

    def _fetch_remote_l2d_tree(self, deadline: float | None) -> tuple[str, str, httpx.Response]:
        """取 main 分支 commit 与对应递归 tree；有截止时间时网络读取受同一预算约束。"""
        commit_url = f"{self.GITHUB_API}/commits/main"
        if deadline is None:
            with httpx.Client(timeout=8.0, headers=self.GITHUB_HEADERS) as client:
                commit_sha, tree_sha = self._commit_tree_identity(client.get(commit_url))
                return commit_sha, tree_sha, client.get(f"{self.GITHUB_API}/git/trees/{tree_sha}?recursive=1")

        async def fetch_tree() -> tuple[str, str, httpx.Response]:
            async with asyncio.timeout(remaining(deadline)):
                async with httpx.AsyncClient(headers=self.GITHUB_HEADERS, timeout=remaining(deadline, 8.0)) as client:
                    commit_sha, tree_sha = self._commit_tree_identity(await client.get(commit_url))
                    tree = await client.get(
                        f"{self.GITHUB_API}/git/trees/{tree_sha}?recursive=1",
                        timeout=remaining(deadline, 8.0),
                    )
                    return commit_sha, tree_sha, tree

        return asyncio.run(fetch_tree())

    def resolve_spine_bundle_source(
        self,
        character_id: str,
        action: str = "setup",
        *,
        allow_remote: bool = True,
        deadline: float | None = None,
        refresh_on_miss: bool = False,
    ) -> SpineBundleSource | None:
        """从上游 tree 元数据配对真实 skeleton/atlas，并解析 atlas 纹理页。"""
        asset_id = self.normalize_resource_id(character_id.split("@", 1)[0] if isinstance(character_id, str) else "")
        action_id = self._normalize_id_component(action)
        if not asset_id or not asset_id.startswith("c") or not action_id:
            return None
        def missing():
            if refresh_on_miss and allow_remote:
                self.request_metadata_refresh(asset_id)
            return None
        tree = self.get_l2d_file_tree(allow_remote=allow_remote and not refresh_on_miss, deadline=deadline)
        if tree is None:
            return missing()
        commit_sha = tree.get("commit_sha")
        entries = tree.get("entries")
        if not isinstance(commit_sha, str) or not isinstance(entries, list):
            return None

        return self._bundle_in_snapshot(asset_id, action_id, commit_sha, entries) or missing()

    @staticmethod
    def _bundle_in_snapshot(asset_id, action_id, commit_sha, entries):
        """配对规则供即时查询与后台本地批复查共用；不访问磁盘或网络。"""
        root = f"l2d/{asset_id}"
        requested_dir = root if action_id in {"base", "setup", "static"} else f"{root}/{action_id}"
        rows = [row for row in entries if isinstance(row, dict)]
        files = [
            row for row in rows
            if row.get("type") == "blob"
            and isinstance(row.get("path"), str)
            and row["path"].startswith(requested_dir + "/")
        ]
        grouped: dict[tuple[str, str], dict[str, dict[str, str]]] = {}
        for row in files:
            path = row["path"]
            parent, name = path.rsplit("/", 1)
            suffix = Path(name).suffix.lower()
            kind = "skeleton" if suffix in {".skel", ".json"} else "atlas" if suffix == ".atlas" else "texture" if suffix in {".png", ".webp"} else ""
            if kind:
                grouped.setdefault((parent, Path(name).stem), {})[kind] = row
        pairs = [
            (parent, stem, values["skeleton"], values["atlas"])
            for (parent, stem), values in grouped.items()
            if "skeleton" in values and "atlas" in values
        ]
        direct_pairs = [pair for pair in pairs if pair[0] == requested_dir]
        if len(direct_pairs) == 1:
            parent, _stem, skeleton, atlas = direct_pairs[0]
        elif not direct_pairs and len(pairs) == 1:
            parent, _stem, skeleton, atlas = pairs[0]
        else:
            return None

        directory_entry = next(
            (row for row in rows if row.get("type") == "tree" and row.get("path") == parent),
            None,
        )
        if isinstance(directory_entry, dict) and isinstance(directory_entry.get("sha"), str):
            source_version = directory_entry["sha"]
        else:
            scoped = sorted(
                (row.get("path"), row.get("sha"), row.get("type"))
                for row in rows
                if isinstance(row.get("path"), str)
                and (row["path"] == parent or row["path"].startswith(parent + "/"))
            )
            source_version = hashlib.sha256(json.dumps(scoped, separators=(",", ":")).encode("utf-8")).hexdigest()

        def raw_url(path: str) -> str:
            return f"https://raw.githubusercontent.com/Nikke-db/Nikke-db.github.io/{commit_sha}/{quote(path, safe='/')}"

        urls = {"skel": raw_url(skeleton["path"]), "atlas": raw_url(atlas["path"])}
        blob_hashes = {urls["skel"]: skeleton["sha"], urls["atlas"]: atlas["sha"]}
        # 纹理页相对 atlas 所在目录解析；skeleton/atlas 位于子目录时，requested_dir 下
        # 其它目录的图片不在 parent 内，按 parent 长度切片会得到错位键（AUD-020）。
        parent_prefix = parent + "/"
        for row in files:
            if row.get("type") != "blob" or Path(row["path"]).suffix.lower() not in {".png", ".webp"}:
                continue
            if not row["path"].startswith(parent_prefix):
                continue
            relative = row["path"][len(parent_prefix) :]
            image_url = raw_url(row["path"])
            urls[relative] = image_url
            blob_hashes[image_url] = row["sha"]
        if len(urls) == 2:
            return None
        return SpineBundleSource(
            asset_id=asset_id,
            source_version=source_version,
            runtime_version=None,
            urls=urls,
            blob_hashes=blob_hashes,
            commit_sha=commit_sha,
        )

    def resolve_spine_bundle_urls(self, character_id: str, action: str = "setup") -> dict[str, str]:
        """兼容旧调用方，但路径只来自已发现的上游文件树。"""
        source = self.resolve_spine_bundle_source(character_id, action)
        return dict(source.urls) if source is not None else {}


NikkeDbAssetProvider = NikkeDbProvider

