# -*- coding: utf-8 -*-
"""每 7 天一次的实盘复盘：

- 汇总真实成交、权益曲线、胜率、回撤、利润因子；
- 把本周交易交给 AI 归并进分层记忆（原则/模式/教训）；
- 发送周报邮件。

即使 AI 不可用，也会生成数据版周报并写入规则版教训，不阻塞流程。
"""

from __future__ import annotations

import datetime as dt
from pathlib import Path

from . import config, ledger, mailer, memory, report_html


def _parse(s) -> dt.datetime | None:
    try:
        return dt.datetime.fromisoformat(str(s))
    except Exception:
        return None


def recent_trades(days: int = 7) -> list[dict]:
    cutoff = dt.datetime.now() - dt.timedelta(days=days)
    out = []
    for r in ledger.all_trades():
        t = _parse(r.get("closed_at"))
        if t and t >= cutoff:
            out.append(r)
    return out


def recent_equity(days: int = 7) -> list[dict]:
    cutoff = dt.datetime.now() - dt.timedelta(days=days)
    return [e for e in ledger.equity_series() if (_parse(e.get("ts")) or cutoff) >= cutoff]


def coverage_days() -> int:
    times = [t for t in (_parse(e.get("ts")) for e in ledger.equity_series()) if t]
    trades = [t for t in (_parse(r.get("closed_at")) for r in ledger.all_trades()) if t]
    first = min(times + trades, default=None)
    if not first:
        return 0
    return (dt.datetime.now() - first).days + 1


def run(use_mail: bool = True, use_ai: bool = True) -> dict:
    days = 7
    week = memory.week_id()
    trades = recent_trades(days)
    stats = ledger.stats(days)
    equity = recent_equity(days)
    cov = coverage_days()

    consolidation = memory.consolidate(week, trades, stats, use_ai=use_ai and bool(trades))
    consolidation["generated_at"] = dt.datetime.now().strftime("%Y-%m-%d %H:%M:%S")

    html = report_html.render_weekly(week, days, stats, trades, equity, consolidation,
                                     cfg=config.load())
    outbox = config.ROOT / "outbox"
    outbox.mkdir(parents=True, exist_ok=True)
    path = Path(outbox) / f"weekly_{week}.html"
    path.write_text(html, encoding="utf-8")

    wr = stats.get("win_rate")
    prefix = config.load()["mail"]["subject_prefix"]
    subject = (f"{prefix}周报 {week} 近7天 {stats.get('pnl_usdt') or 0} USDT "
               f"胜率 {wr if wr is not None else '-'}%")
    sent, msg = (False, "未发送")
    if use_mail:
        sent, msg = mailer.send_html(subject, html)

    return {
        "html": str(path), "subject": subject, "sent": sent, "mail_message": msg,
        "week": week, "trades": len(trades), "stats": stats,
        "memory_source": consolidation.get("source"), "coverage": cov,
    }
