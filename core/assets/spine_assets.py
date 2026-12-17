# SPDX-License-Identifier: GPL-3.0-or-later
"""静态 Spine portrait 命中、canonical cache key 与受控预渲染入口。"""

from __future__ import annotations

import logging
from typing import Any, Callable

from ...features.character.portrait_anchor import read_anchor

from PIL import Image

from ...integrations.spine.idle_resolver import IdleAnimationResolver
from ...integrations.spine.deadline import from_budget, remaining
from .environment import AssetEnvironment
from .image_codec import AssetImageCodec
from .models import AssetResult
from .portrait_state import PortraitState, selection
from .resource_url import game_resource_url

logger = logging.getLogger("nikke.asset_manager")


class SpineAssetService:
    def __init__(self, environment: AssetEnvironment) -> None:
        self.env = environment
        self.state = PortraitState(environment.cache_dir)

    def _versions(self, version):
        renderer=self.env.spine_renderer
        return str(version or "auto-"+"-".join(renderer.supported_runtime_versions or ("none",))), str(renderer.RENDERER_VERSION)

    def cache_key(
        self,
        render_id: str,
        asset_id: str,
        costume_id,
        source_version: str,
        runtime_version: str | float | None,
        animation: str,
    ) -> str:
        """把资源 tree、runtime 和视觉变体绑定到同一缓存身份。"""
        renderer = self.env.spine_renderer
        supported = getattr(renderer, "supported_runtime_versions", ())
        runtime_identity = runtime_version or "auto-" + "-".join(supported or ("none",))
        safe_render_id = render_id.replace("@", "_skin_")
        return self.env.nikke_db.compute_cache_key(
            safe_render_id,
            costume_id,
            source_version=source_version,
            runtime_version=runtime_identity,
            renderer_version=renderer.RENDERER_VERSION,
            animation=animation,
        )

    def get_static_portrait(
        self,
        char_id: str,
        costume_id,
        *,
        wait_seconds: float = 0.0,
    ) -> Image.Image | None:
        del wait_seconds
        manifest = self.env.spine_manifest
        if manifest.is_declared(char_id):
            image = manifest.load_png(char_id)
            if image is not None:
                return image
            logger.warning("STATIC_SPINE_ASSET_INVALID: %s (costume: %s)", char_id, costume_id)
        return None

    def get_character_portrait(self, name_code, resource_id, costume_id: int | str | None = None, *, deadline: float | None = None) -> Image.Image:
        try:
            return self._get_character_portrait(name_code, resource_id, costume_id, deadline=from_budget(self.env.spine_budget_seconds, deadline))
        except TimeoutError:
            logger.info("PORTRAIT_RESOLUTION: portrait_source=runtime result=deadline_exceeded")
            return self.state.report(selection(self.env.nikke_db,resource_id,costume_id),self.env.fallback("portrait"),"中性占位","预算耗尽")

    def _get_character_portrait(self, name_code, resource_id, costume_id, *, deadline) -> Image.Image:
        """先用已验证 bundled 图；否则按固定 upstream bundle 生成本地缓存。"""
        del name_code
        key = selection(self.env.nikke_db,resource_id,costume_id)
        def finish(image, result, reason="已返回", version=None):
            return self.state.report(key,image,result,reason,version)
        reason = "角色或衣装未解析"
        remaining(deadline)
        render_id = self.env.nikke_db.resolve_render_id(resource_id, costume_id) if resource_id else "missing"
        if render_id != "missing":
            bundled = self.get_static_portrait(render_id, costume_id)
            if bundled is not None:
                return finish(bundled,"已验证打包图")

            asset_id, separator, skin = render_id.partition("@")
            from ...integrations.spine.local_resolver import LocalSpineBundleResolver, LocalSpineResolveError

            local_root = LocalSpineBundleResolver.DEFAULT_ROOT / "l2d" / asset_id
            if local_root.is_dir():
                animation = IdleAnimationResolver.resolve_for_asset(asset_id) or "idle"
                try:
                    image = self.env.spine_renderer.render_local_portrait(
                        asset_id, LocalSpineBundleResolver().resolve(asset_id),
                        animation=animation, skin=skin if separator else None, deadline=deadline,
                    )
                    return finish(image,"本地 Spine 渲染") if image is not None else finish(self.env.fallback("portrait"),"中性占位","本地渲染失败")
                except LocalSpineResolveError as exc:
                    logger.warning("LOCAL_SPINE_PORTRAIT: render_id=%s result=invalid_bundle (%s)", asset_id, type(exc).__name__)
                    return finish(self.env.fallback("portrait"),"中性占位","本地资源包无效")
            runtime_versions = getattr(self.env.spine_renderer, "supported_runtime_versions", ())
            source = self.env.nikke_db.resolve_spine_bundle_source(
                asset_id,
                allow_remote=self.env.remote and bool(runtime_versions), refresh_on_miss=True,
                deadline=deadline,
            )
            animation = IdleAnimationResolver.resolve_for_asset(asset_id) or "idle"
            identity = (render_id,*key,animation)
            if source is not None:
                versions=(source.source_version,*self._versions(source.runtime_version))
                cache_key = self.cache_key(
                    render_id,
                    asset_id,
                    costume_id,
                    source.source_version,
                    source.runtime_version,
                    animation,
                )
                remaining(deadline)
                cached = self.env.spine_renderer.cached_portrait(cache_key)
                remaining(deadline)
                if cached is not None and read_anchor(cached) is not None:
                    self.state.save(identity,versions)
                    return finish(cached,"当前版本渲染缓存",version=source.source_version)
                reason="远程素材已关闭" if not self.env.remote else "未配置兼容 worker" if not runtime_versions else "渲染未生成可用图"
                if self.env.remote:
                    rendered = self.env.spine_renderer.render_remote_portrait(
                        asset_id=asset_id, source_version=source.source_version,
                        urls=source.urls, blob_hashes=source.blob_hashes,
                        cache_key=cache_key, runtime_version=source.runtime_version,
                        animation=animation, skin=skin if separator else None,
                        deadline=deadline,
                    )
                    if rendered is not None:
                        anchored=read_anchor(rendered) is not None
                        if anchored:
                            self.state.save(identity,versions)
                        return finish(rendered,"当前版本新渲染" if anchored else "当前版本缓存",
                                      "已返回" if anchored else "锚点未校验",source.source_version)
                    get_reason=getattr(self.env.spine_renderer,"remote_outcome",None)
                    if callable(get_reason):
                        reason=get_reason(cache_key) or reason
                # 补算失败或禁止联网时，保留仍可显示的旧图。
                if cached is not None:
                    return finish(cached,"当前版本缓存",reason,source.source_version)
            else:
                reason="固定快照未能组成资源包"
                logger.info(
                    "PORTRAIT_RESOLUTION: render_id=%s portrait_source=upstream result=bundle_unavailable",
                    render_id,
                )
            # 不信任历史记录里的文件名：用当前人物、衣装、动画重建同身份旧缓存键。
            previous = self.state.load(identity)
            if previous is not None:
                version, runtime, renderer = previous
                old_key = self.env.nikke_db.compute_cache_key(render_id.replace("@","_skin_"),costume_id,
                    source_version=version,runtime_version=runtime,renderer_version=renderer,animation=animation)
                remaining(deadline)
                old=self.env.spine_renderer.cached_portrait(old_key)
                if old is not None and read_anchor(old) is not None:
                    return finish(old,"同角色同衣装旧图",reason,version)
        else:
            logger.info("PORTRAIT_RESOLUTION: render_id=missing portrait_source=none result=identity_unavailable")
        return finish(self.env.fallback("portrait"),"中性占位",reason)

class CharacterAssetService:
    def __init__(
        self,
        environment: AssetEnvironment,
        spine: SpineAssetService,
        *,
        lineup_lookup: Callable[..., Any] | None = None,
        boss_lookup: Callable[..., Any] | None = None,
    ) -> None:
        self.env = environment
        self.spine = spine
        self.lineup_lookup = lineup_lookup or self.resolve_lineup_portrait
        self.boss_lookup = boss_lookup or self.resolve_boss_asset

    def get_character_portrait(self, name_code, resource_id, costume_id: int | str | None = None, *, deadline: float | None = None) -> Image.Image:
        return self.spine.get_character_portrait(name_code, resource_id, costume_id, deadline=deadline)

    def get_lineup_portrait(
        self,
        tid: int | str | None = None,
        costume_id: int | str | None = None,
        character_id: int | str | None = None,
        avatar_id: int | str | None = None,
    ) -> Image.Image | None:
        member = tid if hasattr(tid, "tid") else None
        if member is not None:
            canonical = self.env.character_master.resolve_battle_tid(member.tid)
            if canonical is None or str(canonical.resource_id) != str(member.resource_id):
                return None
            member_costume = getattr(member, "costume_id", None)
            if self.env.character_master.is_default_costume(canonical.resource_id, member_costume):
                member_costume = None
            result = self.lineup_lookup(character_id=canonical.id, costume_id=member_costume)
            if result.is_fallback or str(result.resource_id) != str(canonical.resource_id):
                return None
        else:
            result = self.lineup_lookup(
                tid=tid, costume_id=costume_id, character_id=character_id, avatar_id=avatar_id
            )
        try:
            with Image.open(result.local_path) as image:
                return image.convert("RGBA")
        except Exception:
            return None

    def get_lineup_portrait_by_resource_id(self, resource_id):
        """只用明确的 resource_id 读取本地 SI 头像，不触发网络或 Spine。"""
        result = self.env.lineup_resolver.resolve(resource_id=resource_id)
        try:
            with Image.open(result.local_path) as image:
                return image.convert("RGBA"), result.is_fallback
        except Exception:
            return None, True

    def resolve_lineup_portrait(self, **kwargs):
        return self.env.lineup_resolver.resolve(**kwargs)

    def get_boss_image(self, boss_id=None, icon_id=None, monster_model_id=None, boss_name=None) -> Image.Image:
        result = self.boss_lookup(
            boss_id=boss_id, icon_id=icon_id, monster_model_id=monster_model_id, boss_name=boss_name
        )
        try:
            with Image.open(result.local_path) as image:
                return image.convert("RGBA")
        except Exception:
            return self.env.fallback("portrait")

    def resolve_boss_asset(self, **kwargs):
        return self.env.boss_resolver.resolve(**kwargs)

    def get_character_asset(self, resource_id, costume_id=None, kind: str = "fullbody") -> AssetResult:
        canonical_kind = str(kind or "").strip().lower()
        if canonical_kind not in ("icon", "portrait", "fullbody", "spine"):
            canonical_kind = "fullbody"
        resolution = self.env.visual_resolver.resolve(resource_id, costume_id=costume_id, kind=canonical_kind)
        rid_str = str(resource_id) if resource_id is not None else None
        cid_str = str(costume_id) if costume_id is not None and str(costume_id).lower() not in ("0", "default", "none", "默认", "原皮", "") else None

        if canonical_kind == "spine":
            bundle = resolution.spine_bundle
            if bundle is not None:
                return AssetResult(
                    image=None, exact_match=resolution.exact_match, fallback_reason=resolution.fallback_reason,
                    asset_key=resolution.asset_id, resource_id=rid_str, costume_id=cid_str,
                    requested_kind="spine", resolved_kind=resolution.resolved_kind,
                    source="local" if resolution.exact_match else "fallback",
                    logical_key=resolution.logical_key, bundle=bundle,
                )
            return AssetResult(
                image=None, exact_match=False, fallback_reason=resolution.fallback_reason or "spine_missing",
                asset_key=resolution.asset_id, resource_id=rid_str, costume_id=cid_str,
                requested_kind="spine", resolved_kind="spine", source="fallback", logical_key=None,
            )

        image = None
        source = "fallback"
        if resolution.logical_key:
            image = self.env.load_cached(resolution.logical_key)
            if image is not None:
                source = "cache"
            elif self.env.remote:
                if resolution.logical_key.startswith("FB/"):
                    image = self.env.load_path(
                        resolution.logical_key,
                        [f"{NIKKE_DB_IMAGES_CDN}/{resolution.logical_key.split('/')[-1]}"],
                    )
                    if image is not None:
                        source = "remote"
                elif "character/si/" in resolution.logical_key:
                    si_name = resolution.logical_key.split("/")[-1]
                    image = self.env.load_path(
                        f"character/si/{si_name}", [game_resource_url(f"character/si/{si_name}")]
                    )
                    if image is not None:
                        source = "remote"

        if image is None and canonical_kind in ("fullbody", "portrait"):
            image = self.get_character_portrait("", resource_id, costume_id)
            source = "fallback_portrait"
        elif image is None and canonical_kind == "icon":
            image = self.get_lineup_portrait(tid=resource_id, costume_id=costume_id)
            if image is not None:
                source = "fallback_icon"
        if image is None:
            image = self.env.fallback("portrait" if canonical_kind in ("fullbody", "portrait") else "slots")
            source = "fallback_placeholder"

        if not resolution.exact_match or source not in ("cache", "local", "remote"):
            logger.warning(
                "[asset][visual] resource=%s costume=%s kind=%s fallback=%s reason=%s",
                rid_str, cid_str or "default", canonical_kind, resolution.resolved_kind, resolution.fallback_reason,
            )
        else:
            logger.debug(
                "[asset][visual] resource=%s costume=%s kind=%s cache=%s",
                rid_str, cid_str or "default", canonical_kind, "hit" if source == "cache" else source,
            )
        return AssetResult(
            image=image,
            exact_match=resolution.exact_match and source in ("cache", "local", "remote"),
            fallback_reason=resolution.fallback_reason, asset_key=resolution.asset_id,
            resource_id=rid_str, costume_id=cid_str, requested_kind=canonical_kind,
            resolved_kind=resolution.resolved_kind, source=source,
            logical_key=resolution.logical_key, bundle=resolution.spine_bundle,
        )

    def get_character_icon(self, resource_id, costume_id=None) -> Image.Image:
        result = self.get_character_asset(resource_id, costume_id=costume_id, kind="icon")
        return result.image if result.image is not None else self.env.fallback("slots")

    def get_character_fullbody(self, resource_id, costume_id=None) -> Image.Image:
        result = self.get_character_asset(resource_id, costume_id=costume_id, kind="fullbody")
        return result.image if result.image is not None else self.env.fallback("portrait")

    def get_character_spine(self, resource_id, costume_id=None):
        return self.get_character_asset(resource_id, costume_id=costume_id, kind="spine").bundle

    def get_character_placement(self, resource_id, costume_id=None):
        return self.env.visual_resolver.get_character_placement(resource_id, costume_id)

    def get_costume_portrait(self, resource_id, costume_id=None) -> AssetResult:
        resolution = self.env.visual_resolver.resolve_costume(resource_id, costume_id)
        image = self.get_character_portrait("", resource_id, costume_id)
        return AssetResult(
            image=image, exact_match=resolution.exact_match, fallback_reason=resolution.fallback_reason,
            asset_key=resolution.spine_asset_id,
            resource_id=str(resource_id) if resource_id is not None else None,
            costume_id=str(costume_id) if costume_id is not None else None,
            requested_kind="portrait", resolved_kind="portrait" if resolution.exact_match else "fallback",
        )


NIKKE_DB_IMAGES_CDN = "https://raw.githubusercontent.com/Nikke-db/Nikke-db.github.io/main/images"
