"""从计算 DTO 构建静态竞技场卡片，头像仅使用本地资源。"""

from unicodedata import east_asian_width

from ...features.arena.models import ArenaThreeTeamPlan
from ...features.arena.presentation import chain_text, recommendation_reasons, source_text, speed_text
from ..t2i_assets import T2IAssetResolver

# 对齐 _shared/arena.css：视口和完整对局分页共用同一模型，不截断超长单场。
CANVAS_WIDTH = 1000
PAGE_PADDING_Y = 28
CONTENT_WIDTH = CANVAS_WIDTH - 2 * 32
HERO_PADDING = 6 + 14 + 16
TITLE_LINE = 56
SOURCE_LINE = 28
MATCH_GAP = 22
MATCH_PADDING = 2 + 2 * 18
MATCH_WIDTH = CONTENT_WIDTH - MATCH_PADDING
MATCH_TITLE_LINE = 44
LANE_GAP = 10
SIDE_WIDTH = 104
SIDE_HEIGHT = 2 * 26 + 2 * 6
MEMBER_PADDING = 2 * 7
MEMBER_WIDTH = (MATCH_WIDTH - SIDE_WIDTH - 5 * 8) / 5 - MEMBER_PADDING
POSITION_HEIGHT = 22
PORTRAIT_HEIGHT = 48 + 4 + 2
NAME_LINE = 28
INSIGHT_GAP = 12
INSIGHT_PADDING = 2 * 9
INSIGHT_LABEL = 24
SPEED_COLUMN = 184
INSIGHT_COLUMNS_GAP = 10
CHAIN_LINE = 32
SPEED_LINE = 42
FOOTER_GAP = 16
FOOTER_LINE = 26


def _glyph_width(char: str, font: int) -> float:
    factor = (1 if east_asian_width(char) in "WF" else 0.42 if char.isspace()
              else 0.94 if char in "WM@%" else 0.71 if char.isupper() else 0.63)
    return font * factor


def _wrapped(text: str, width: float, font: int) -> int:
    """逐字宽度估算折行，为本地字形与标点保留余量。"""
    if not text:
        return 0
    line_width = width - 4
    lines = 1
    used = 0.0
    for char in " ".join(text.split()):
        px = _glyph_width(char, font)
        if used + px > line_width:
            lines += 1
            used = 0
        used += px
    return lines

def _chain_lines(match, width: float) -> int:
    """爆裂步骤和站位同行；长到单行装不下时让步骤内部换行。"""
    steps = match.get("chain_steps", ())
    if not steps:
        return _wrapped(match["chain"] or "爆裂数据不足", width, 26)
    used = 0.0
    lines = 1
    # 连字符、箭头和字形取保守宽度，另为禁止拆分的站位标签保留空间。
    budget = width - 8
    for index, step in enumerate(steps):
        text = f"B{step['stage']}={step['name']}(P{step['position']})"
        token = sum(_glyph_width(c, 26) for c in text) + (30 if index else 0)
        if token > budget:
            if used:
                lines += 1
            lines += _wrapped(text, budget - 30, 26) - 1
            used = budget
        elif used + token > budget:
            lines += 1
            used = token
        else:
            used += token
    if match["chain_missing"]:
        lines += _wrapped("缺少 " + "、".join(match["chain_missing"]), budget, 26)
    return lines


class ArenaT2IPayloadBuilder:
    PAGE_HEIGHT = 2200

    def __init__(self, assets=None, resolver=None):
        self.assets = assets
        self.resolver = resolver or T2IAssetResolver()

    def team(self, team):
        rows = []
        for position, char in enumerate(team.characters, 1):
            uri = None
            if self.assets:
                try:
                    image, fallback = self.assets.get_lineup_portrait_by_resource_id(char.resource_id)
                    if not fallback:
                        uri = self.resolver.encode(image, (96, 96))
                except Exception:
                    pass
            rows.append({"position": position, "name": char.name or "名称待确认", "portrait": uri})
        return rows

    @staticmethod
    def _lineup_height(members) -> int:
        portrait = PORTRAIT_HEIGHT if any(member["portrait"] for member in members) else 0
        lines = max((_wrapped(member["name"], MEMBER_WIDTH, 24) for member in members), default=1)
        return LANE_GAP + max(SIDE_HEIGHT, MEMBER_PADDING + POSITION_HEIGHT + portrait + max(1, lines) * NAME_LINE)

    @classmethod
    def match_height(cls, match, *, show_enemy: bool) -> int:
        """敌我站位、参考信息和正文折行逐块核对，分页不会分割同一场。"""
        lineup = cls._lineup_height(match["team"])
        if show_enemy:
            lineup += cls._lineup_height(match["enemy"])
            if "enemy_speed" in match:
                enemy = "敌方充能 " + match["enemy_speed"]
                if match["enemy_chain"]:
                    enemy += " · 爆裂轴 " + match["enemy_chain"]
                lineup += 5 + _wrapped(enemy, MATCH_WIDTH, 20) * 26

        chain_width = MATCH_WIDTH - SPEED_COLUMN - INSIGHT_COLUMNS_GAP - 2 * 12
        chain = _chain_lines(match, chain_width) * CHAIN_LINE
        speed = _wrapped(match.get("speed_label", match["speed"]) or "数据不足", SPEED_COLUMN - 2 * 12, 36) * SPEED_LINE
        insight = INSIGHT_GAP + INSIGHT_PADDING + INSIGHT_LABEL + max(chain, speed)
        reasons = _wrapped("；".join(match["reasons"]), MATCH_WIDTH, 20)
        warnings = _wrapped(" ".join(match["warnings"]), MATCH_WIDTH, 19)
        return (MATCH_PADDING + _wrapped(match["label"], MATCH_WIDTH, 36) * MATCH_TITLE_LINE
                + lineup + insight + (9 + reasons * 28 if reasons else 0)
                + (7 + warnings * 26 if warnings else 0))

    @classmethod
    def page_height(cls, payload, matches, *, three: bool) -> int:
        """与视口、分页上限共用模型；不靠裁切把正文压入预算。"""
        footer = sum(_wrapped(text, CONTENT_WIDTH, 19) * FOOTER_LINE for text in payload["warnings"])
        body = sum(
            MATCH_GAP + cls.match_height(match, show_enemy=three or index == 0)
            for index, match in enumerate(matches)
        ) if matches else 22 + 2 * 18 + 38
        hero_width = CONTENT_WIDTH - 2 * 24
        title = _wrapped(payload["title"], hero_width, 48) * TITLE_LINE
        source = _wrapped(f"参考来源：{payload['source']} · {payload['model_version']}", hero_width, 20) * SOURCE_LINE
        return (2 * PAGE_PADDING_Y + HERO_PADDING + title + 4 + source + body
                + (FOOTER_GAP + footer if payload["warnings"] else 0))

    def build(self, result):
        three = isinstance(result, ArenaThreeTeamPlan)
        matches = []
        if three:
            pairs = zip(result.analyses, result.teams)
        else:
            pairs = ((result, item) for item in result.recommendations[:3])
        for position, (analysis, recommendation) in enumerate(pairs, 1):
            matches.append({
                "label": f"第 {position} 场对位" if three else f"推荐 {position}",
                "enemy": self.team(analysis.enemy), "team": self.team(recommendation.team),
                "chain": chain_text(recommendation.chain), "chain_ok": recommendation.chain.valid,
                "chain_steps": [
                    {"stage": step.stage, "name": step.name, "position": step.position}
                    for step in recommendation.chain.steps
                ],
                "chain_missing": list(recommendation.chain.missing) if not recommendation.chain.valid else [],
                "speed": speed_text(recommendation.speed),
                "speed_label": speed_text(recommendation.speed) if recommendation.speed.tier is not None else "数据不足",
                "enemy_chain": chain_text(analysis.chain), "enemy_speed": speed_text(analysis.speed),
                "reasons": [f"相对评分 {recommendation.score}", *recommendation_reasons(recommendation)],
                "warnings": list(recommendation.warnings),
            })
        source_analysis = (result.analyses[0] if result.analyses else None) if three else result
        source = source_text(source_analysis) if source_analysis is not None else "来源待确认"
        if source_analysis is not None and source_analysis.data_status.version:
            source += f" · {source_analysis.data_status.version[:7]}"
        payload = {
            "title": "竞技场三队排阵" if three else "竞技场单队解队",
            "matches": matches, "warnings": list(result.warnings), "model_version": result.model_version,
            "source": source,
        }
        payload["canvas"] = {"width": CANVAS_WIDTH, "height": self.page_height(payload, matches, three=three)}
        return payload

    def pages(self, result):
        payload = self.build(result)
        three = isinstance(result, ArenaThreeTeamPlan)
        groups: list[list[dict]] = [[]]
        for match in payload["matches"]:
            # 分页与画布共用 page_height；新页首场在单队模式下会重新展示敌方阵容。
            candidate = groups[-1] + [match]
            if groups[-1] and self.page_height(payload, candidate, three=three) > self.PAGE_HEIGHT:
                groups.append([match])
            else:
                groups[-1] = candidate
        if len(groups) == 1:
            return [payload]
        return [
            {**payload, "title": f"{payload['title']} · {index}/{len(groups)}", "matches": matches,
             "canvas": {"width": CANVAS_WIDTH, "height": self.page_height(payload, matches, three=three)}}
            for index, matches in enumerate(groups, 1)
        ]
