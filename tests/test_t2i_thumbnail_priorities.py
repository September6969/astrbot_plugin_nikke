"""四张 QQ 静态缩略图的关键事实与降级回归，全部使用合成字段。"""
import re

import pytest
from jinja2 import Environment

from astrbot_plugin_nikke.ui.payloads.roster import roster_row_height
from astrbot_plugin_nikke.ui.t2i_templates import T2ITemplateLoader


def render(page, **payload):
    return Environment().from_string(T2ITemplateLoader().load(page)).render(**payload)


def field(label, value):
    return dict(label=label, value=value, scope="")


@pytest.mark.parametrize("synchro,value", [("0", "0"), ("Unknown", "未知"), ("441", "441")])
def test_profile_prioritizes_synchronizer_and_campaign(synchro, value):
    body = render("profile", commander="<b>演示</b>", identity=[field("区服", "Unknown"), field("指挥官等级", "0"),
                  field("部队总战力", "1,286,600")], outpost=[field("同步器等级", synchro), field("基础核心", "Unknown")],
                  campaign=[field("普通主线", "46-40"), field("困难主线", "Unknown")],
                  today=[field("拦截剩余", "0"), field("试验塔", "未开放")], today_state="PARTIAL",
                  storage={"value": "Unknown", "bar": None, "semantic": "normal"}).split("<body>", 1)[1]
    header = body.split("<header>", 1)[1].split("</header>", 1)[0]
    assert "&lt;b&gt;演示&lt;/b&gt;" in header
    assert f'data-field="同步器等级"><span>同步器等级</span><strong>{value}</strong>' in header
    assert body.count('data-field="同步器等级"') == body.count('data-field="普通主线"') == 1
    assert body.index('class="campaign-progress"') < body.index('class="today"')
    assert 'data-field="试验塔"><span>试验塔</span><strong>未开放' in body
    assert 'data-field="拦截剩余"><span>拦截剩余</span><strong>0' in body


def active(title, *, precision="EXACT", end="12/18 09:00", nearest=False):
    return dict(title=title, full_title=title, event_id=title, end_precision=precision, end=end,
                is_next_ending=nearest, remaining="剩余 8 小时", time_range="12.17 → 12.18 · UTC+8",
                urgency="NORMAL", category="测试", progress_pct=None)


def calendar(active_rows, upcoming=(), *, available=True):
    return render("calendar_schedule", page_active_items=active_rows, page_next_items=list(upcoming),
                  available=available, page_number=2, page_total=3, horizon_days=14)


@pytest.mark.parametrize("precision,end,shown", [("EXACT", "12/19 00:30","12/19 00:30"),
    ("DATE_ONLY","12/19 00:00","12/19 · 仅日期"), ("UNKNOWN","12/19 00:00","时间待确认")])
def test_calendar_precision_and_nearest_marker(precision, end, shown):
    html = calendar([active("高优先类别", end="12/21 10:00"), active("末场活动", precision=precision, end=end, nearest=True)])
    focus = re.search(r'<div class="schedule-focus">(.*?)<div class="poster-backdrop"', html, re.S)[1]
    assert '最近截止 · 北京时间' in focus and f'class="focus-value">{shown}</strong>' in focus
    assert "末场活动" in focus and "高优先类别" not in focus
    assert html.count("<footer") == 1 and "下一页：/妮姬 日程 14 3" in html


def test_other_pages_do_not_claim_to_be_global_nearest():
    html = calendar([active("仅本页", end="12/21 10:00")])
    assert '本页活动截止 · 北京时间' in html and '最近截止 · 北京时间' not in html
    assert 'class="schedule-focus"' not in calendar([])
    assert 'class="schedule-focus"' not in calendar([active("过期快照")], available=False)


def test_upcoming_date_only_never_fabricates_midnight():
    event = {"title":"<em>跨日</em>", "full_title":"<em>跨日</em>", "start_precision":"DATE_ONLY",
             "start_time_display":"12.24", "start":"12/24 00:00", "starts_in":"约 2 天后开始"}
    html = calendar([], [event])
    assert '本页活动开始 · 北京时间' in html and '>12.24 · 仅日期</strong>' in html
    assert '12/24 00:00' not in html and '&lt;em&gt;跨日&lt;/em&gt;' in html


@pytest.mark.parametrize("level,power,expected",[("Unknown","Unknown","未知"),("0","0","0")])
def test_character_distinguishes_unknown_from_zero(level,power,expected):
    html = render("character", name="演示", grade=0, core=0, level=level, combat=power,
                  replica_summary=dict(complete=True, rows=[], total=0), favorite={}, cube={})
    assert f'class="level-value">{expected}</b>' in html and f'>{expected}</b><small class="battle-label">战力' in html


def test_roster_height_includes_name_and_avatar_note():
    # 39px 的十二个全角字符无法塞进单行的 250px 宽名称栏。
    assert roster_row_height("全"*12, False, "头像暂不可用", None) >= 26 + 2*47 + 31
    assert roster_row_height("短名", False, "", None) == 100


def test_oversize_summary_marks_ellipsis_and_keeps_original_in_main_list():
    title = "非常长的合成活动名称" * 12
    html = calendar([active(title, nearest=True)])
    assert f'class="focus-name">{title[:31]}…</div>' in html
    assert f'title="{title}">{title}</h3>' in html
