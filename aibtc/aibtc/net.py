# -*- coding: utf-8 -*-
"""取数兜底工具：超时包装 + 多源镜像顺序尝试。

部分第三方库（akshare）内部请求没有超时，会长期挂住；
多源镜像是为了某一个源失效时还能拿到数据，而不是整体报错。
"""

from __future__ import annotations

import threading


def limited(fn, seconds: float):
    """守护线程内执行，超时返回 None。"""
    box: dict = {}

    def run():
        try:
            box["v"] = fn()
        except Exception as e:
            box["e"] = e

    th = threading.Thread(target=run, daemon=True)
    th.start()
    th.join(seconds)
    if th.is_alive():
        return None
    if "e" in box:
        raise box["e"]
    return box.get("v")


def first_ok(fetchers, seconds: float = 12):
    """按顺序尝试多个取数函数，返回 (结果, 命中源名, 失败明细)。"""
    errors = []
    for name, fn in fetchers:
        try:
            v = limited(fn, seconds)
        except Exception as e:
            errors.append(f"{name}: {type(e).__name__} {str(e)[:60]}")
            continue
        if v:
            return v, name, errors
        errors.append(f"{name}: 空数据")
    return None, "", errors