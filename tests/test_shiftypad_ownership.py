# SPDX-License-Identifier: GPL-3.0-or-later

from concurrent.futures import ThreadPoolExecutor
from threading import Barrier

from astrbot_plugin_nikke.core.storage import NikkeStore
from astrbot_plugin_nikke.features.shiftypad.identity import parse_public_reference
from astrbot_plugin_nikke.features.shiftypad.models import ShiftypadCommunityProfile
from astrbot_plugin_nikke.features.shiftypad.ownership import CHALLENGE_TTL, CommunityOwnership


def test_ownership_cannot_be_consumed_twice_by_separate_store_instances(tmp_path):
    first = CommunityOwnership(NikkeStore(tmp_path), lambda: 1000)
    second = CommunityOwnership(NikkeStore(tmp_path), lambda: 1000)
    target = parse_public_reference("18490000000000000001")
    challenge = first.issue("qq-a", "session-a", target)
    assert challenge is not None
    args = ("qq-a", "session-a", challenge["id"])
    expected = first.pending(*args)
    assert expected is not None
    assert challenge["code"] not in repr(expected)
    profile = ShiftypadCommunityProfile(username="匿名样本", signature=challenge["code"])
    barrier = Barrier(2)

    def confirm(ownership):
        barrier.wait(timeout=5)
        return ownership.confirm(*args, expected, target, profile)

    with ThreadPoolExecutor(max_workers=2) as executor:
        assert sorted(executor.map(confirm, (first, second))) == ["expired", "verified"]
    assert first.pending(*args) is None
    assert second.status("qq-a")["verified"] is True
    assert second.status("qq-b")["verified"] is False


def test_ownership_challenge_expires_even_if_signature_matches(tmp_path):
    now = [1000]
    ownership = CommunityOwnership(NikkeStore(tmp_path), lambda: now[0])
    target = parse_public_reference("18490000000000000001")
    challenge = ownership.issue("qq-a", "session-a", target)
    assert challenge is not None
    args = ("qq-a", "session-a", challenge["id"])
    expected = ownership.pending(*args)
    assert expected is not None
    assert ownership.pending("qq-a", "session-b", challenge["id"]) is None
    now[0] += CHALLENGE_TTL
    profile = ShiftypadCommunityProfile(username="匿名样本", signature=challenge["code"])

    assert ownership.confirm(*args, expected, target, profile) == "expired"
    assert ownership.status("qq-a")["verified"] is False


def test_sqlite_cas_initializes_missing_and_json_null_without_overwriting_update(tmp_path):
    left = NikkeStore(tmp_path)
    right = NikkeStore(tmp_path)
    assert left.compare_and_set_setting("absent", None, {"initial": True})
    left.set_setting("existing", None)

    barrier = Barrier(2)

    def initialize(pair):
        store, value = pair
        barrier.wait(timeout=5)
        return store.compare_and_set_setting("existing", None, {"value": value})

    with ThreadPoolExecutor(max_workers=2) as pool:
        assert sorted(pool.map(initialize, [(left, 1), (right, 2)])) == [False, True]
    assert right.get_setting("existing") in ({"value": 1}, {"value": 2})


def test_sqlite_ownership_revoke_clears_challenge_and_allows_new_target(tmp_path):
    left_store = NikkeStore(tmp_path)
    left = CommunityOwnership(left_store, lambda: 1000)
    right = CommunityOwnership(NikkeStore(tmp_path), lambda: 1000)
    a = parse_public_reference("18490000000000000001")
    b = parse_public_reference("18490000000000000002")
    left_store.set_setting(left._key("actor"), None)

    def issue_and_confirm(target):
        issued = left.issue("actor", "session", target)
        assert issued is not None
        args = ("actor", "session", issued["id"])
        expected = left.pending(*args)
        assert expected is not None
        profile = ShiftypadCommunityProfile("样本", issued["code"])
        assert left.confirm(*args, expected, target, profile) == "verified"

    issue_and_confirm(a)
    assert right.status("actor")["community_uid_suffix"] == "0001"
    pending = left.issue("actor", "session", b)
    assert pending is not None
    args = ("actor", "session", pending["id"])
    before_revoke = left.pending(*args)
    assert before_revoke is not None
    assert right.revoke("actor")
    assert not left.status("actor")["verified"]
    assert not left.status("actor")["can_revoke"]
    assert left.confirm(*args, before_revoke, b, ShiftypadCommunityProfile("样本", pending["code"])) == "expired"
    assert left.issue("actor", "session", b, expected=before_revoke) is None

    issue_and_confirm(b)
    assert right.status("actor")["community_uid_suffix"] == "0002"
