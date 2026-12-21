# -*- coding: utf-8 -*-
"""提示词上下文预算管理。

目标：高频模式每 15 分钟跑一次，但注入的上下文不能随运行次数增长。
机制：
  1. 宏观只保留当天一份简报（不堆叠历史，见 macro.py 的按日缓存）；
  2. 每个段落有字符上限，超长按行裁剪，保留最新/最重要内容；
  3. 整份提示词总量封顶，且强制保留「硬约束 + 输出 JSON」尾部。
"""

from __future__ import annotations

DEFAULT_AGGRESSIVE = {
    "total_chars": 4200,
    "macro_chars": 340,
    "memory_chars": 1100,
    "news_chars": 180,
    "trades_chars": 300,
    "decisions_chars": 240,
    "events_chars": 240,
}
DEFAULT_STEADY = {
    "total_chars": 14000,
    "macro_chars": 500,
    "memory_chars": 2600,
    "news_chars": 900,
    "trades_chars": 700,
    "decisions_chars": 500,
    "market_chars": 5200,
}


def limits(cfg: dict | None = None) -> dict:
    """配置里 context / context_aggressive 可覆盖默认预算。"""
    from . import config

    cfg = cfg or config.load()
    aggressive = config.is_aggressive(cfg)
    out = dict(DEFAULT_AGGRESSIVE if aggressive else DEFAULT_STEADY)
    out.update(cfg.get("context") or {})
    if aggressive:
        out.update(cfg.get("context_aggressive") or {})
    return out


def cap(text, n: int) -> str:
    s = str(text or "")
    n = max(0, int(n))
    if len(s) <= n:
        return s
    return s[:max(0, n - 1)].rstrip() + "…"


def clip_lines(lines: list[str], n: int) -> list[str]:
    """按行裁剪到 n 字符以内；从后往前保留（越靠后的行越新）。"""
    out: list[str] = []
    used = 0
    for line in reversed(list(lines)):
        cost = len(str(line)) + 1
        if used + cost > n:
            out.insert(0, cap(line, max(0, n - used)))
            break
        out.insert(0, str(line))
        used += cost
    return out


def enforce_total(text: str, total: int) -> str:
    """总量封顶：头尾必留，中间按行从最新处裁剪。"""
    if total <= 0 or len(text) <= total:
        return text
    lines = text.splitlines()
    key = next((i for i, l in enumerate(lines) if l.startswith("## 硬约束")), len(lines))
    head = lines[:min(key, 7)]
    tail = lines[key:]
    fixed = len("\n".join(head + tail)) + 1
    if fixed >= total:
        # 连固定段都超了：硬约束/输出格式优先，头只留时间行
        return "\n".join(tail)[-total:]
    room = total - fixed
    middle = clip_lines(lines[len(head):key], room)
    return "\n".join(head + middle + tail)
