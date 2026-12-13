# -*- coding: utf-8 -*-
"""指令账本（JSONL）：只记指令与结算结果，不记资金与真实持仓。

一条记录：
  {date, action, entry_low, entry_high, stop, tp, leverage, margin_pct,
   risk_pct, confidence, source, basis, status, pnl_pct, ...}
status: pending / won / lost / no_entry
"""

from __future__ import annotations

import datetime as dt
import json

from . import config

STATE = config.ROOT / "state"
LEDGER = STATE / "ledger.jsonl"
INTRADAY = STATE / "intraday.jsonl"


def _ensure() -> None:
    STATE.mkdir(parents=True, exist_ok=True)


def load() -> list[dict]:
    if not LEDGER.exists():
        return []
    out = []
    for line in LEDGER.read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if line:
            try:
                out.append(json.loads(line))
            except Exception:
                continue
    return out


def save(records: list[dict]) -> None:
    _ensure()
    LEDGER.write_text(
        "\n".join(json.dumps(r, ensure_ascii=False) for r in records) + "\n",
        encoding="utf-8",
    )


def append(rec: dict) -> None:
    _ensure()
    with open(LEDGER, "a", encoding="utf-8") as f:
        f.write(json.dumps(rec, ensure_ascii=False) + "\n")


def update(date: str, **fields) -> None:
    rows = load()
    for r in rows:
        if r.get("date") == date:
            r.update(fields)
    save(rows)


def load_intraday(date: str | None = None) -> list[dict]:
    """当日逐小时指令流水（用于下一次决策的连贯性）。"""
    if not INTRADAY.exists():
        return []
    out = []
    for line in INTRADAY.read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if not line:
            continue
        try:
            rec = json.loads(line)
        except Exception:
            continue
        if date and rec.get("date") != date:
            continue
        out.append(rec)
    return out


def append_intraday(rec: dict) -> None:
    _ensure()
    with open(INTRADAY, "a", encoding="utf-8") as f:
        f.write(json.dumps(rec, ensure_ascii=False) + "\n")


def pending() -> list[dict]:
    today = dt.date.today().isoformat()
    return [r for r in load() if r.get("status") == "pending" and r.get("date", "") < today]


def _win_rate(won: int, lost: int) -> float | None:
    n = won + lost
    return round(won / n * 100, 1) if n else None


def stats(days: int | None = None) -> dict:
    rows = load()
    if days:
        cutoff = (dt.date.today() - dt.timedelta(days=days)).isoformat()
        rows = [r for r in rows if r.get("date", "") >= cutoff]
    traded = [r for r in rows if r.get("status") in ("won", "lost")]
    won = [r for r in traded if r["status"] == "won"]
    lost = [r for r in traded if r["status"] == "lost"]
    pnls = [float(r.get("pnl_pct") or 0) for r in traded]
    dir_ok = [r for r in rows if r.get("status") in ("won", "lost") and r.get("action") in ("LONG", "SHORT")]
    return {
        "issued": len(rows),
        "traded": len(traded),
        "won": len(won),
        "lost": len(lost),
        "no_entry": len([r for r in rows if r.get("status") == "no_entry"]),
        "pending": len([r for r in rows if r.get("status") == "pending"]),
        "win_rate": _win_rate(len(won), len(lost)),
        "avg_pnl_pct": round(sum(pnls) / len(pnls), 2) if pnls else None,
        "total_pnl_pct": round(sum(pnls), 2) if pnls else None,
        "best": round(max(pnls), 2) if pnls else None,
        "worst": round(min(pnls), 2) if pnls else None,
        "longs": len([r for r in traded if r.get("action") == "LONG"]),
        "shorts": len([r for r in traded if r.get("action") == "SHORT"]),
        "direction_samples": len(dir_ok),
    }