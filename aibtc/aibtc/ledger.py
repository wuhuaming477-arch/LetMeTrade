# -*- coding: utf-8 -*-
"""本地状态与账本。

state/position.json   当前真实持仓的本地镜像（含保护单 ID）
state/decisions.jsonl 每次小时决策（含未执行/持有）
state/trades.jsonl    已平仓的完整交易
state/equity.jsonl    每次运行的权益快照
state/day.json        当日风险状态（起始权益、开仓次数、冷却）
"""

from __future__ import annotations

import datetime as dt
import json
import os
import time

from . import config

STATE = config.ROOT / "state"
POSITION = STATE / "position.json"
PENDING = STATE / "pending.json"
DECISIONS = STATE / "decisions.jsonl"
TRADES = STATE / "trades.jsonl"
EQUITY = STATE / "equity.jsonl"
DAY = STATE / "day.json"
LOCK = STATE / "run.lock"


def _ensure() -> None:
    STATE.mkdir(parents=True, exist_ok=True)


def _append(name: str, rec: dict) -> None:
    _ensure()
    with open(name, "a", encoding="utf-8") as f:
        f.write(json.dumps(rec, ensure_ascii=False, default=str) + "\n")


def _load(name: str, limit: int | None = None) -> list[dict]:
    if not os.path.exists(name):
        return []
    out = []
    with open(name, "r", encoding="utf-8") as f:
        for line in f:
            line = line.strip()
            if not line:
                continue
            try:
                out.append(json.loads(line))
            except Exception:
                continue
    return out[-limit:] if limit else out


def _write_json(path, obj) -> None:
    _ensure()
    tmp = f"{path}.tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(obj, f, ensure_ascii=False, indent=2, default=str)
    os.replace(tmp, path)


def _sym() -> str:
    return config.symbol()


def _match(rec: dict) -> bool:
    """老记录没有 symbol 字段，默认归属 BTC（切换功能之前只交易 BTC）。"""
    return str(rec.get("symbol") or "BTCUSDT").upper() == _sym()


# ---------------------------------------------------------------- 持仓

def load_position() -> dict | None:
    if not os.path.exists(POSITION):
        return None
    try:
        with open(POSITION, "r", encoding="utf-8") as f:
            rec = json.load(f)
    except Exception:
        return None
    return rec if _match(rec) else None


def save_position(rec: dict) -> None:
    rec.setdefault("symbol", _sym())
    _write_json(POSITION, rec)


def clear_position() -> None:
    if os.path.exists(POSITION):
        os.remove(POSITION)


# ---------------------------------------------------------------- 挂单

def load_pending() -> dict | None:
    """未成交的 Maker 开仓挂单（附带止盈止损），与真实持仓分开保存。"""
    if not os.path.exists(PENDING):
        return None
    try:
        with open(PENDING, "r", encoding="utf-8") as f:
            rec = json.load(f)
    except Exception:
        return None
    return rec if isinstance(rec, dict) else None


def save_pending(rec: dict) -> None:
    rec.setdefault("symbol", _sym())
    _write_json(PENDING, rec)


def clear_pending() -> None:
    if os.path.exists(PENDING):
        os.remove(PENDING)


# ---------------------------------------------------------------- 决策 / 成交 / 权益

def record_decision(rec: dict) -> None:
    rec.setdefault("symbol", _sym())
    _append(DECISIONS, rec)


def recent_decisions(limit: int = 6) -> list[dict]:
    return [r for r in _load(DECISIONS) if _match(r)][-limit:]


def record_trade(rec: dict) -> None:
    rec.setdefault("symbol", _sym())
    _append(TRADES, rec)


def recent_trades(limit: int = 10) -> list[dict]:
    return [r for r in _load(TRADES) if _match(r)][-limit:]


def all_trades() -> list[dict]:
    return [r for r in _load(TRADES) if _match(r)]


def append_equity(rec: dict) -> None:
    rec.setdefault("symbol", _sym())
    _append(EQUITY, rec)


def equity_series(limit: int = 2000) -> list[dict]:
    return [r for r in _load(EQUITY) if _match(r)][-limit:]


# ---------------------------------------------------------------- 当日风控状态

def today_str() -> str:
    return dt.date.today().isoformat()


def load_day() -> dict:
    today = today_str()
    empty = {"date": today, "symbol": _sym(), "start_equity": None, "opens": 0,
             "last_close_ts": None, "realized_pnl": 0.0, "halted": False}
    if os.path.exists(DAY):
        try:
            with open(DAY, "r", encoding="utf-8") as f:
                d = json.load(f)
            if d.get("date") == today and str(d.get("symbol") or "BTCUSDT").upper() == _sym():
                return d
        except Exception:
            pass
    return empty


def save_day(day: dict) -> None:
    day.setdefault("symbol", _sym())
    _write_json(DAY, day)


def day_start_equity(equity: float) -> dict:
    day = load_day()
    if day.get("start_equity") is None:
        day["start_equity"] = round(float(equity), 4)
        save_day(day)
    return day


# ---------------------------------------------------------------- 统计

def baseline_equity() -> float | None:
    """复利基准：账户最早一条权益快照；没有则用当日起始权益。"""
    series = equity_series()
    for rec in series:
        v = float(rec.get("equity") or 0)
        if v > 0:
            return v
    v = float(load_day().get("start_equity") or 0)
    return v if v > 0 else None


def stats(days: int | None = None) -> dict:
    rows = all_trades()
    if days:
        cutoff = (dt.date.today() - dt.timedelta(days=days - 1)).isoformat()
        rows = [r for r in rows if str(r.get("closed_at", ""))[:10] >= cutoff]
    pnls = [float(r.get("pnl_usdt") or 0) for r in rows]
    wins = [p for p in pnls if p > 0]
    losses = [p for p in pnls if p < 0]
    gross_win = sum(wins)
    gross_loss = abs(sum(losses))
    equity = equity_series()
    if days:
        cutoff_dt = dt.datetime.now() - dt.timedelta(days=days)
        equity = [e for e in equity if _parse_dt(e.get("ts")) and _parse_dt(e.get("ts")) >= cutoff_dt]
    return {
        "trades": len(rows),
        "wins": len(wins),
        "losses": len(losses),
        "win_rate": round(len(wins) / len(rows) * 100, 1) if rows else None,
        "pnl_usdt": round(sum(pnls), 4),
        "avg_usdt": round(sum(pnls) / len(pnls), 4) if pnls else None,
        "best": round(max(pnls), 4) if pnls else None,
        "worst": round(min(pnls), 4) if pnls else None,
        "profit_factor": round(gross_win / gross_loss, 2) if gross_loss else None,
        "longs": len([r for r in rows if r.get("side") == "LONG"]),
        "shorts": len([r for r in rows if r.get("side") == "SHORT"]),
        "avg_hold_h": round(sum(float(r.get("hold_hours") or 0) for r in rows) / len(rows), 2) if rows else None,
        "equity_start": equity[0].get("equity") if equity else None,
        "equity_end": equity[-1].get("equity") if equity else None,
        "max_drawdown_pct": _max_drawdown([float(e.get("equity") or 0) for e in equity]),
    }


def _parse_dt(s) -> dt.datetime | None:
    try:
        return dt.datetime.fromisoformat(str(s))
    except Exception:
        return None


def _max_drawdown(values: list[float]) -> float | None:
    if not values:
        return None
    peak, worst = values[0], 0.0
    for v in values:
        peak = max(peak, v)
        if peak > 0:
            worst = max(worst, (peak - v) / peak * 100)
    return round(worst, 2)


# ---------------------------------------------------------------- 运行锁

def acquire_lock(stale_sec: int = 2700) -> bool:
    _ensure()
    if os.path.exists(LOCK):
        try:
            age = time.time() - os.path.getmtime(LOCK)
            if age < stale_sec:
                return False
            os.remove(LOCK)
        except Exception:
            pass
    try:
        fd = os.open(LOCK, os.O_CREAT | os.O_EXCL | os.O_WRONLY)
        os.write(fd, str(os.getpid()).encode())
        os.close(fd)
        return True
    except FileExistsError:
        return False


def release_lock() -> None:
    try:
        if os.path.exists(LOCK):
            os.remove(LOCK)
    except Exception:
        pass
