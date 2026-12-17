# SPDX-License-Identifier: GPL-3.0-or-later
"""确定性的五队分配：先给所有队保留爆裂定位，再共享一个补位队列。"""

from collections.abc import Callable, Iterable
from dataclasses import dataclass
from itertools import islice
from typing import Generic, Protocol, TypeVar

BURST_ORDER = {"Step1": 1, "Step2": 2, "Step3": 3, "AllStep": 0}
BURST_STAGES = ("Step1", "Step2", "Step3")
_FILL_ORDER = {"Step3": 0, "AllStep": 1, "Step2": 2, "Step1": 3}


class _Candidate(Protocol):
    @property
    def name_code(self) -> str: ...

    @property
    def burst(self) -> str: ...


_Member = TypeVar("_Member", bound=_Candidate)


@dataclass(slots=True)
class TeamDraft(Generic[_Member]):
    members: list[_Member]
    missing_stages: tuple[str, ...]


def draft_teams(
    candidates: Iterable[_Member],
    *,
    count: int,
    size: int,
    weakness_rank: Callable[[_Member], int],
) -> tuple[list[TeamDraft[_Member]], tuple[_Member, ...]]:
    """分配已去重角色；调用方负责人数、阶段链与输出文案合同。"""
    # 一次排完全局补位顺序，同一定位内自然沿用弱点属性和编号优先级。
    ranked = sorted(candidates, key=lambda item: (
        _FILL_ORDER.get(item.burst, 4), weakness_rank(item), item.name_code,
    ))
    core: dict[str, list[_Member]] = {stage: [] for stage in (*BURST_STAGES, "AllStep")}
    # 反向装入栈，弹出时仍然是原优先顺序；小名单也不额外开辟双端队列。
    for member in reversed(ranked):
        if member.burst in core:
            core[member.burst].append(member)

    reserved: set[str] = set()
    drafts: list[TeamDraft[_Member]] = []
    for _ in range(count):
        members: list[_Member] = []
        missing: list[str] = []
        for stage in BURST_STAGES:
            choices = core[stage] or core["AllStep"]
            if choices:
                member = choices.pop()
                members.append(member)
                reserved.add(member.name_code)
            else:
                missing.append(stage)
        drafts.append(TeamDraft(members, tuple(missing)))

    # 同一迭代器只向前移动；后续队伍不会重复排序或扫描已用角色。
    remaining = (member for member in ranked if member.name_code not in reserved)
    for draft in drafts:
        draft.members.extend(islice(remaining, max(0, size - len(draft.members))))
    # 替补展示不是补位优先级，继续沿用原始定位、编号排序。
    unused = tuple(sorted(remaining, key=lambda item: (BURST_ORDER.get(item.burst, 9), item.name_code)))
    return drafts, unused
