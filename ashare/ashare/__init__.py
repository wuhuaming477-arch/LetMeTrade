# -*- coding: utf-8 -*-
"""ashare —— A 股只读观测 CLI。"""

__version__ = "0.1.0"

# akshare 内部大量使用 requests 且不设超时，接口不返回时会把日报卡死到任务被杀。
# 这里给所有未显式指定超时的调用兜底 25 秒（可用 ASHARE_HTTP_TIMEOUT 覆盖）。
import os as _os

import requests as _requests

_orig_request = _requests.Session.request


def _request_with_default_timeout(self, method, url, **kwargs):
    if kwargs.get("timeout") is None:
        kwargs["timeout"] = float(_os.getenv("ASHARE_HTTP_TIMEOUT") or 25)
    return _orig_request(self, method, url, **kwargs)


_requests.Session.request = _request_with_default_timeout