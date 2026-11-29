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
