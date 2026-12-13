# -*- coding: utf-8 -*-
"""每 7 天一次的复盘：7 天 / 30 天 / 365 天胜率。

规则
  - 账本覆盖不足 7 天：不发邮件（没有可统计样本）
  - 覆盖不足 30 天：不显示月度
  - 覆盖不足 365 天：不显示年度
"""

from __future__ import annotations

import datetime as dt
from pathlib import Path

from . import config, ledger, mailer, report_html


def coverage_days() -> int:
    rows = ledger.load()
    if not rows:
        return 0
    first = min(r["date"] for r in rows)
    try:
        d0 = dt.date.fromisoformat(first)
    except Exception:
        return 0
    return (dt.date.today() - d0).days + 1


def windows() -> tuple[list[dict], int]:
    cov = coverage_days()
    out = []
    for days, label in ((7, "7 天"), (30, "1 个月"), (365, "1 年")):
        if cov >= days:
            out.append({"days": days, "label": label, "stats": ledger.stats(days)})
    return out, cov


def run(use_mail: bool = True, out: str | None = None) -> dict:
    cfg = config.load()
    wins, cov = windows()
    if not wins:
        return {"sent": False, "html": None, "reason": f"账本仅覆盖 {cov} 天，不足 7 天，本次不发复盘"}

    html = report_html.render_review(wins, cov)
    outbox = config.ROOT / "outbox"
    outbox.mkdir(parents=True, exist_ok=True)
    path = Path(out) if out else outbox / f"review_{dt.datetime.now():%Y%m%d_%H%M}.html"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(html, encoding="utf-8")

    wr = wins[0]["stats"]["win_rate"]
    subject = f"【黄金复盘】{dt.datetime.now():%Y-%m-%d} 近7天胜率 {wr if wr is not None else '-'}%"
    res = {"html": str(path), "subject": subject, "sent": False, "windows": [w["days"] for w in wins],
           "coverage": cov}
    if use_mail:
        ok, msg = mailer.send_html(subject, html)
        res["sent"] = ok
        res["mail_message"] = msg
    return res