# SPDX-License-Identifier: GPL-3.0-or-later
"""BlaBlaLink 请求可跨越网络适配层传递的错误类型。"""

# AstrBot 以宿主包名加载插件；凭据失效的生产者与捕获方必须引用同一个类型。
from ...features.account.errors import CredentialExpiredError
from astrbot_plugin_nikke.features.daily.errors import UnknownAfterActionError


class BlaBlaError(RuntimeError):
    def __init__(self, message: str, code: str = "", endpoint: str = ""):
        super().__init__(message)
        self.code = str(code)
        self.endpoint = endpoint


class CookieExpired(BlaBlaError, CredentialExpiredError):
    """账号凭据已失效，需要由账号入口处理。"""
