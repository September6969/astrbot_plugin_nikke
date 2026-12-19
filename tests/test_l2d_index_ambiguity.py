"""固定夹具覆盖非唯一索引；不使用真实游戏账号或网络。"""
import json
from types import SimpleNamespace

import pytest

from astrbot_plugin_nikke.tests.test_metadata_identity_flow import fixture, files
from astrbot_plugin_nikke.core.assets.portrait_state import describe_character


def ambiguity_rows(key="c9999"):
    return [{"id": key, "name": "Self", "version": "3.8"},
            {"id": key, "name": "Choice", "version": "4.1"}]


def diagnostics(p, rid):
    manager = SimpleNamespace(
        nikke_db=p, character_master=SimpleNamespace(resolve_resource_id=lambda _: None),
        lineup_resolver=SimpleNamespace(resolve=lambda **_: SimpleNamespace(is_fallback=True, fallback_reason="夹具")),
        spine_manifest=SimpleNamespace(resolve_png=lambda _: (None, False)),
        spine_renderer=SimpleNamespace(supported_runtime_versions=()),
        _spine=SimpleNamespace(state=SimpleNamespace(last=lambda _: None)),
    )
    # 最近实际出图记录的接口；本用例只做索引诊断，不运行 worker，也不合成一条出图记录。
    return describe_character(manager, [{"resource_id": rid, "name_code": rid}], f"c{rid}")


@pytest.mark.parametrize("reverse", [False, True])
def test_cold_network_and_cold_disk_quarantine_only_duplicate(fixture, reverse):
    p, o = fixture.p, fixture.o
    f = fixture.d / "l2d.json"
    f.unlink()
    rows = [{"id": "c581", "version": "4.1"}, *ambiguity_rows(), {"id": "c030_03", "version": "4.0"}]
    if reverse:
        rows.reverse()
    o.index = rows
    o.tree = files(("c581", "3"), ("c030_03", "7"), ("c9999", "9"))
    p.request_metadata_refresh("c581").result(timeout=3)
    assert set(p.get_l2d_index(allow_remote=False)) == {"c581", "c030_03"}
    assert json.loads(f.read_text()) == rows
    assert p.metadata_status()["sources"]["index"]["result"] == "fetched"
    before = len(o.requests)
    for inst in [p, fixture.new(False)]:
        assert set(inst.get_l2d_index(allow_remote=False)) == {"c581", "c030_03"}
        assert inst.resolve_spine_version("c581", allow_remote=False) == "4.1"
        assert inst.resolve_spine_version("c030_03", allow_remote=False) == "4.0"
        assert inst.resolve_spine_version("c9999", allow_remote=False) is None
        assert inst.metadata_status()["index_ambiguous_count"] == 1
        assert "歧义 ID=1" in inst.metadata_health()
        report = diagnostics(inst, 9999)
        assert "索引：同一 ID 有多条记录，未采用" in report
        assert "文件树：资源配对齐全" in report
        assert "索引：有此 ID" in diagnostics(inst, 581)
    assert len(o.requests) == before


def test_legacy_cache_cannot_choose_by_order_and_new_snapshot_releases_key(fixture):
    p, o = fixture.p, fixture.o
    (fixture.d / "l2d.json").write_text(json.dumps([*ambiguity_rows(), {"id": "c030_03"}]))
    assert set(p.get_l2d_index(allow_remote=False)) == {"c030_03"}
    assert p.resolve_spine_version("c9999", allow_remote=False) is None
    o.index = [{"id": "c9999", "name":"single", "version":"4.2"}, {"id": "c030_03"}]
    p.request_metadata_refresh("c581").result(timeout=3)
    assert p.resolve_spine_version("c9999", allow_remote=False) == "4.2"
    assert p.metadata_status()["index_ambiguous_count"] == 0
    assert fixture.new(False).resolve_spine_version("c9999", allow_remote=False) == "4.2"


def test_all_conflict_cannot_replace_other_cached_ids_or_revive_old_choice(fixture):
    p, o = fixture.p, fixture.o
    cache = fixture.d / "l2d.json"
    cache.write_text(json.dumps([{"id": "c581", "version": "4.1"}, {"id": "c9999", "version": "3.8"}]))
    stamp = cache.stat().st_mtime_ns
    assert p.resolve_spine_version("c9999", allow_remote=False) == "3.8"
    o.index = ambiguity_rows()
    p.request_metadata_refresh("c581").result(timeout=3)
    assert p.is_failed("index:l2d")
    for inst in (p, fixture.new(False)):
        assert inst.resolve_spine_version("c581", allow_remote=False) == "4.1"
        assert inst.resolve_spine_version("c9999", allow_remote=False) is None
        assert inst.metadata_status()["index_ambiguous_count"] == 1
    assert cache.stat().st_mtime_ns == stamp


def test_conflicting_costume_id_never_shadows_other_owner_or_checked_base(fixture):
    p, o = fixture.p, fixture.o
    o.index = [*ambiguity_rows("c010_03"), {"id": "c030_03", "version": "4.0"}, {"id": "c010", "version": "4.0"}]
    p.request_metadata_refresh("c010_03").result(timeout=3)
    assert set(p.get_l2d_index(allow_remote=False)) == {"c030_03", "c010"}
    assert p.resolve_spine_version("c010_03", allow_remote=False) is None
    assert p.resolve_spine_version("c030_03", allow_remote=False) == "4.0"
    assert p.resolve_spine_version("c010", allow_remote=False) == "4.0"


def test_all_conflict_empty_cache_does_not_adopt_a_hardcoded_version(fixture):
    p, o = fixture.p, fixture.o
    (fixture.d / "l2d.json").unlink()
    o.index = ambiguity_rows("c010_03")
    p.request_metadata_refresh("c010_03").result(timeout=3)
    for inst in (p, fixture.new(False)):
        assert inst.get_l2d_index(allow_remote=False) == {}
        assert inst.resolve_spine_version("c010_03", allow_remote=False) is None
        assert inst.metadata_status()["index_ambiguous_count"] == 1


@pytest.mark.parametrize("bad", [[{"id": "c581", "version": "4"}, None], {"c581":{"id": "c030_03"}}])
def test_malformed_other_data_cannot_publish_a_partial_index(fixture, bad):
    p, o = fixture.p, fixture.o
    old = (fixture.d / "l2d.json").read_bytes()
    o.index = bad
    p.request_metadata_refresh("c581").result(timeout=3)
    assert (fixture.d / "l2d.json").read_bytes() == old
    assert set(p.get_l2d_index(allow_remote=False)) == {"c010"}
    assert p.is_failed("index:l2d")


def test_unwritable_new_snapshot_keeps_safe_old_rows_without_guessing(fixture, monkeypatch):
    from astrbot_plugin_nikke.integrations.nikke_db import provider

    p, o = fixture.p, fixture.o
    cache = fixture.d / "l2d.json"
    cache.write_text(json.dumps([{"id": "c581", "version": "4.1"}, {"id": "c9999", "version": "3.8"}]))
    old = cache.read_bytes()
    assert p.resolve_spine_version("c9999", allow_remote=False) == "3.8"

    def fail(*_, **__):
        raise OSError("合成夹具，磁盘不可写")

    monkeypatch.setattr(provider, "write_index", fail)
    o.index = [{"id": "c030_03"}, *ambiguity_rows()]
    p.request_metadata_refresh("c581").result(timeout=3)
    assert p.is_failed("index:l2d")
    assert cache.read_bytes() == old
    assert set(p.get_l2d_index(allow_remote=False)) == {"c581"}
    assert p.resolve_spine_version("c9999", allow_remote=False) is None
    assert p.metadata_status()["index_ambiguous_count"] == 1


def test_duplicate_fields_in_legacy_json_object_are_never_last_wins(fixture):
    path = fixture.d / "l2d.json"
    path.write_text('{"c9999":{"version":"3.8"},"c9999":{"version":"4.1"}}')
    offline = fixture.new(False)
    assert not offline.get_l2d_index(allow_remote=False)
    assert offline.resolve_spine_version("c9999", allow_remote=False) is None
    assert fixture.o.requests == []
