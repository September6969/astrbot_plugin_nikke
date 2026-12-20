# SPDX-License-Identifier: GPL-3.0-or-later
"""同一身份的上次有效版本及实际返回状态。只记录安全标识，不保存私有路径。"""

from collections import OrderedDict
import hashlib
import json
from pathlib import Path
import re
from threading import Lock, get_ident


class PortraitState:
    def __init__(self, root):
        self.root = Path(root) / "nikke-db" / "portrait-history"
        self.lock = Lock()
        self.observed = OrderedDict()
        self.good = OrderedDict()

    def _put(self, cache, key, value):
        cache[key] = value
        cache.move_to_end(key)
        if len(cache) > 256:
            cache.popitem(last=False)

    def report(self, key, image, result, reason="ok", version=None):
        if sum(len(str(s)) for s in key) < 160:
            with self.lock:
                self._put(self.observed, key, (result, reason, version, image.size))
        return image

    def last(self, key):
        with self.lock:
            return self.observed.get(key)

    def path(self, key):
        return self.root / (
            hashlib.sha256(json.dumps(key, separators=(",", ":")).encode()).hexdigest()
            + ".json"
        )

    @staticmethod
    def valid(parts):
        return (
            isinstance(parts, (list, tuple))
            and len(parts) == 3
            and (
                isinstance(parts[0], str)
                and re.fullmatch("(?:[a-f0-9]{40}|[a-f0-9]{64})", parts[0])
            )
            and all(
                isinstance(v, str) and re.fullmatch("[a-zA-Z0-9_.-]{1,60}", v)
                for v in parts[1:]
            )
        )

    def save(self, key, parts):
        if not self.valid(parts):
            return
        with self.lock:
            if self.good.get(key) == parts:
                return
            path = self.path(key)
            tmp = path.with_suffix(f".{get_ident()}.tmp")
            try:
                path.parent.mkdir(parents=True, exist_ok=True)
                tmp.write_text(json.dumps([key, parts]), encoding="utf8")
                tmp.replace(path)
            except OSError:
                pass
            finally:
                try:
                    tmp.unlink(missing_ok=True)
                except OSError:
                    pass
            self._put(self.good, key, parts)

    def load(self, key):
        with self.lock:
            if key in self.good:
                return self.good[key]
            try:
                with self.path(key).open("rb") as f:
                    raw = f.read(1025)
                if len(raw) > 1024:
                    return None
                row = json.loads(raw)
                if (
                    not isinstance(row, list)
                    or len(row) != 2
                    or row[0] != list(key)
                    or not self.valid(row[1])
                ):
                    return None
                result = tuple(row[1])
                self._put(self.good, key, result)
                return result
            except (OSError, ValueError):
                return None


def selection(db, rid, skin):
    return (db.normalize_resource_id(rid), *db.classify_costume_id(skin))


def describe_character(manager, directory, spec):
    """按资源号或 name_code 检查目录、衣装、小图、Spine 和实际成图。不会联网、生成图片或改动文件。"""
    hint = "用法：/妮姬 管理 素材 c<资源号> [衣装ID]，或 name:<name_code> [衣装ID]。"
    parts = str(spec).strip().lower().split()
    if not 1 <= len(parts) <= 2:
        return hint
    match = re.fullmatch(r"(c|name:)?([0-9]{1,12})", parts[0])
    skin = parts[1] if len(parts) == 2 else None
    if not match or (
        skin is not None and re.fullmatch(r"[a-z0-9][a-z0-9_-]{0,31}", skin) is None
    ):
        return hint
    role, digits = match.groups()
    rows = [r for r in (directory or ()) if isinstance(r, dict)]
    if role == "name:":
        ids = {
            str(r.get("resource_id")) for r in rows if str(r.get("name_code")) == digits
        }
        if len(ids) != 1 or re.fullmatch(r"[0-9]{1,12}", next(iter(ids), "")) is None:
            return "目录未载入或 name_code 未能唯一对应资源号；没有猜角色。"
        digits = ids.pop()
    db = manager.nikke_db
    rid = int(digits)
    matches = [
        r
        for r in rows
        if db.normalize_resource_id(r.get("resource_id"))
        == db.normalize_resource_id(rid)
    ]
    codes = sorted(
        {
            str(r.get("name_code"))
            for r in matches
            if re.fullmatch("[0-9]{1,12}", str(r.get("name_code")))
        }
    )
    master = manager.character_master.resolve_resource_id(rid) is not None
    default = db.costume_cache_token(skin, resource_id=rid)[0] == "default"
    render = db.resolve_render_id(rid, skin)
    owner = db.costume_character_map.get(skin or "")
    wrong = owner is not None and owner != db.normalize_resource_id(rid)
    lines = [
        f"角色：resource_id={rid} · name_code={','.join(codes[:4]) or '未知'} · "
        + ("目录已收录" if matches else "目录未收录" if rows else "目录未载入")
        + (" · 本地主表有" if master else " · 本地主表无"),
        f"衣装：{skin or '默认'} · "
        + (
            "所属角色不符"
            if wrong
            else "默认"
            if default
            else "已核验"
            if render != "missing"
            else "映射缺失"
        )
        + f" · render_id={render}",
    ]
    avatar = manager.lineup_resolver.resolve(
        resource_id=rid, costume_id=None if default else skin
    )
    lines.append(
        "阵容头像："
        + (
            f"占位/不可用（{avatar.fallback_reason or '未找到'}）"
            if avatar.is_fallback
            else f"本地 SI 文件命中（衣装序号 {avatar.costume_index}）"
        )
    )
    if (master or matches) and render != "missing":
        aid = render.split("@", 1)[0]
        index = db.get_l2d_index(allow_remote=False)
        tree = db.get_l2d_file_tree(allow_remote=False)
        bundle = db.resolve_spine_bundle_source(aid, allow_remote=False)
        prefix = f"l2d/{aid}"
        present = any(
            r["path"] == prefix or r["path"].startswith(prefix + "/")
            for r in (tree or {}).get("entries", ())
        )
        if bundle:
            msg = "资源配对齐全，版本 " + bundle.source_version[:12]
        elif present:
            msg = "路径已收录，但骨架、图集或纹理缺件，或配对不唯一"
        elif not tree:
            msg = "无有效快照，上游是否发布未知"
        elif db.metadata_status()["sources"]["tree"]["result"] == "fetched":
            msg = "最近成功取回的快照未收录；不代表后来仍未发布"
        else:
            msg = "仅缓存快照未见，不能断定上游未发布"
        lines.append(
            "索引："
            + ("同一 ID 有多条记录，未采用" if db.index_id_ambiguous(aid)
               else "有此 ID" if aid in index else "快照未收录")
            + "；文件树："
            + msg
        )
        path, declared = manager.spine_manifest.resolve_png(render)
        lines.append(
            "静态 PNG："
            + (
                "已声明且文件存在（未复验像素）"
                if path
                else "已声明但文件无效/缺失"
                if declared
                else "未声明"
            )
        )
    else:
        lines.append("Spine：角色或衣装未核验，不借其它身份。")
    lines.append(
        "可用 worker："
        + (
            " / ".join(
                str(v) for v in manager.spine_renderer.supported_runtime_versions
            )
            or "无"
        )
    )
    seen = manager._spine.state.last(selection(db, rid, skin))
    if not seen:
        lines.append("实际返回：本进程尚无这套衣装的记录。诊断不渲染。")
    else:
        result, reason, version, size = seen
        lines.append(
            f"实际返回：{result}；{reason} · {size[0]}×{size[1]} · 源版本={(version or '未记录')[:12]}"
        )
    return "\n".join(lines)
