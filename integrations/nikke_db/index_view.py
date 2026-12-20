# SPDX-License-Identifier: GPL-3.0-or-later
"""索引可用项与歧义项；不推断重复 ID 对应的角色或衣装。"""
from __future__ import annotations

from collections.abc import Iterable
from dataclasses import dataclass
from pathlib import Path
import json
import os
import threading

from ..spine.deadline import remaining


def unique_object_fields(pairs):
    """列表内重复 ID 有明确边界；JSON 对象自己重名的字段则没有唯一含义。"""
    result = {}
    for key, value in pairs:
        if key in result:
            raise ValueError("索引 JSON 对象出现重复字段")
        result[key] = value
    return result


@dataclass(frozen=True, slots=True)
class IndexView:
    entries: dict[str, dict]
    ambiguous: dict[str, tuple[dict, dict]]

    @classmethod
    def parse(cls, data: object, *, cache: bool = False) -> IndexView:
        # 旧缓存可能是 key -> 记录的字典；上游快照通常是列表。回退缓存每个旧 ID 至多保留两行。
        limit = 40_000 if cache else 20_000
        if not isinstance(data, (list, dict)) or not data or len(data) > limit:
            raise ValueError("索引格式或条目数无效")
        if isinstance(data, dict):
            rows = data.items()
        else:
            rows = ((row.get("id") if isinstance(row, dict) else None, row) for row in data)
        entries, ambiguous = {}, {}
        for key, row in rows:
            if (
                not isinstance(key, str) or not key
                or not isinstance(row, dict) or row.get("id", key) != key
            ):
                raise ValueError("索引记录身份无效")
            if key in ambiguous:
                continue
            if key in entries:
                # 两条已足以证明不唯一，绝不取其中任一条作运行时记录。
                ambiguous[key] = (entries.pop(key), row)
            else:
                entries[key] = row
        return cls(entries, ambiguous)

    def quarantine_previous(
        self, observed: IndexView, verified_ids: Iterable[str]
    ) -> tuple[IndexView, bool]:
        # 新响应全是重复项，不替换其它旧记录。只需把旧缓存中本来会误命中的 ID 写成歧义；
        # 不把这次全无有效记录的响应当一次成功取回，也不延长旧缓存有效期。
        affected = (self.entries.keys() | set(verified_ids)) & observed.ambiguous.keys()
        keep = {k: row for k, row in self.entries.items() if k not in affected}
        conflicts = dict(self.ambiguous)
        conflicts.update((k, observed.ambiguous[k]) for k in affected)
        return IndexView(keep, conflicts), bool(affected - self.ambiguous.keys())

    def as_rows(self) -> list[dict]:
        rows = [dict(row, id=key) for key, row in self.entries.items()]
        for key, variants in self.ambiguous.items():
            rows.extend(dict(row, id=key) for row in variants)
        return rows


def write_index(path: Path, payload, deadline: float | None, *, keep_mtime_ns: int | None = None) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(f".{path.name}.{threading.get_ident()}.tmp")
    try:
        tmp.write_text(json.dumps(payload, ensure_ascii=False), encoding="utf-8")
        if keep_mtime_ns is not None:
            os.utime(tmp, ns=(keep_mtime_ns, keep_mtime_ns))
        remaining(deadline)
        tmp.replace(path)
    finally:
        tmp.unlink(missing_ok=True)
