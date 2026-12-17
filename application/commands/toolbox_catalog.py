# SPDX-License-Identifier: GPL-3.0-or-later
"""本地工具指令的公共词表；不依赖 AstrBot 或具体业务处理器。"""

# 内部功能名不一定是对外别名，例如英文 news 仍指向原来的「公告」。
# 每行依次声明：功能名、处理器字段名、可用指令别名。
_ROUTES = (
    ("gacha", "info_feeds", ("卡池", "gacha")),
    ("news", "info_feeds", ("新闻", "feeds", "newsroom")),
    ("counsel", "calc_tools", ("咨询", "counsel")),
    ("sync", "calc_tools", ("同步器", "sync", "synclevel")),
    ("wishlist", "calc_tools", ("愿望单", "wishlist")),
    ("overload", "calc_tools", ("洗词条", "overload")),
    ("overload_sim", "calc_tools", ("洗词条模拟", "overloadsim")),
    ("soloraid", "solo_raid", ("单人突袭", "soloraid", "solo_raid")),
    ("uid", "shiftypad", ("uid", "我的妮姬", "mynikke")),
    ("growth", "growth", ("养成历史", "growth")),
    ("grid", "favorite_grid", ("九宫格", "grid", "favorite")),
    ("grid_rank", "favorite_grid", ("本命榜", "favorite_rank")),
)

DEFAULT_TOOLBOX_FIELDS = tuple(dict.fromkeys(field for _, field, _ in _ROUTES))


def default_feature_domains() -> dict[str, str]:
    """为每个兼容入口单独生成一份可变的功能映射。"""
    return {feature: field for feature, field, _ in _ROUTES}


def default_toolbox_aliases() -> dict[str, str]:
    """生成用户指令别名到功能名的映射。"""
    return {alias: feature for feature, _, aliases in _ROUTES for alias in aliases}
