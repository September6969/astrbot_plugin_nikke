# SPDX-License-Identifier: GPL-3.0-or-later
"""本命九宫格：保留顺序与皮肤身份，九个固定槽位区分缺图与空位。"""

from __future__ import annotations

from typing import Any, Iterable, Mapping

from .common import text_units
from ..t2i_assets import T2IAssetResolver

CANVAS_SIZE = 1080
CELL_COUNT = 9
DEFAULT_COSTUMES = {"", "0", "default", "none", "默认", "原皮"}


class FavoriteGridPayloadBuilder:
    def __init__(self, assets=None, resolver=None) -> None:
        self.assets = assets
        self.resolver = resolver or T2IAssetResolver()

    def _portrait(self, resource_id: str, costume_id: str) -> str | None:
        if self.assets is None or not resource_id:
            return None
        try:
            if costume_id:
                # 先以皮肤解析归属；不把其他角色的皮肤或原皮误标为指定皮肤。
                asset = self.assets.resolve_lineup_portrait(costume_id=costume_id)
                if asset.is_fallback or str(asset.resource_id) != resource_id:
                    return None
                return self.resolver.encode(asset.local_path, (320, 320))
            image, fallback = self.assets.get_lineup_portrait_by_resource_id(resource_id)
            return None if fallback else self.resolver.encode(image, (320, 320))
        except Exception:
            return None

    @staticmethod
    def _as_dict(cell: Any) -> dict[str, Any]:
        if cell is None:
            return {}
        if isinstance(cell, Mapping):
            return dict(cell)
        to_dict = getattr(cell, "to_dict", None)
        if callable(to_dict):
            return dict(to_dict())
        return {
            key: getattr(cell, key, "")
            for key in ("index", "name", "name_code", "resource_id", "burst", "element",
                        "costume_id", "costume_name")
        }

    def build(self, cells: Iterable[Any]) -> dict[str, Any]:
        items = [self._as_dict(cell) for cell in cells]
        if len(items) > CELL_COUNT:
            raise ValueError("九宫格最多包含九格")
        indexes = [item.get("index") for item in items]
        # 槽号严格递增时保留中间空位；旧输入或重复槽号仍按列表原顺序。
        if (
            all(type(index) is int and 1 <= index <= CELL_COUNT for index in indexes)
            and all(left < right for left, right in zip(indexes, indexes[1:]))
        ):
            slots = dict(zip(indexes, items))
        else:
            slots = dict(enumerate(items, 1))
        rows: list[dict[str, Any]] = []
        pictures: dict[tuple[str, str], str | None] = {}
        for position in range(1, CELL_COUNT + 1):
            cell = slots.get(position) or {}
            name_code = str(cell.get("name_code") or "")
            resource_id = str(cell.get("resource_id") or "").strip()
            costume_id = str(cell.get("costume_id") or "").strip()
            if costume_id.casefold() in DEFAULT_COSTUMES:
                costume_id = ""
            name = str(cell.get("name") or "")
            empty = not (name or name_code or resource_id or costume_id)
            skin_name = str(cell.get("costume_name") or "").strip()
            # 有名称但没有可校验的皮肤 ID 时，只显示名称，不使用原皮图。
            picture = None
            if not empty and (costume_id or not skin_name):
                key = resource_id, costume_id
                if key not in pictures:
                    pictures[key] = self._portrait(*key)
                picture = pictures[key]
            name_width = text_units(name)
            rows.append({
                "index": position,
                "name": name or ("空位" if empty else "身份待确认"),
                "name_code": name_code,
                "burst": str(cell.get("burst") or ""),
                "element": str(cell.get("element") or ""),
                "portrait": picture,
                "skin_name": skin_name or ("指定皮肤" if costume_id else ""),
                "empty": empty,
                "name_size": "dense" if name_width > 42 else "compact" if name_width > 18 else "regular",
            })
        return {
            "title": "本命九宫格",
            "cells": rows,
            "filled_count": sum(not row["empty"] for row in rows),
            "canvas": {"width": CANVAS_SIZE, "height": CANVAS_SIZE},
        }


__all__ = ["FavoriteGridPayloadBuilder"]
