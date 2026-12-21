# -*- coding: utf-8 -*-
"""Auto-tune trading env/config parameters from recent win rate and PnL.

Safe scope: only trading/risk/execution knobs. Never touches API/SMTP/AI secrets.
Persists to .env (so scheduled task picks it up) and writes state/tuner_state.json.
"""
from __future__ import annotations

import datetime as dt
import json
import re
from pathlib import Path
from typing import Any

from . import config, ledger


STATE = config.ROOT / "state" / "tuner_state.json"
ENV_PATH = config.ROOT / ".env"

# (env_key, min, max, step, cast)
SPECS = {
    "ALLOW_FLAT": (0, 1, 1, "bool"),
    "STEADY_ALLOW_FLAT": (0, 1, 1, "bool"),
    "AGG_EVOLVE": (0, 1, 1, "bool"),
    "AGG_COMPOUND": (0, 1, 1, "bool"),
    "AGG_ARBITRAGE": (0, 1, 1, "bool"),
    "AGG_RISK_PCT": (0.5, 5.0, 0.25, "float"),
    "AGG_MAX_RISK_PCT": (1.0, 8.0, 0.5, "float"),
    "AGG_MAX_LEVERAGE": (2, 25, 1, "int"),
    "AGG_MIN_STOP_PCT": (0.15, 1.5, 0.05, "float"),
    "AGG_MAX_STOP_PCT": (1.0, 10.0, 0.5, "float"),
    "AGG_MIN_RR": (0.8, 2.5, 0.1, "float"),
    "AGG_MAX_NOTIONAL_PCT": (100, 1200, 50, "int"),
    "AGG_DAILY_LOSS_LIMIT_PCT": (2.0, 12.0, 0.5, "float"),
    "AGG_MAX_TRADES_PER_DAY": (10, 200, 5, "int"),
    "AGG_COOLDOWN_MIN": (0, 30, 1, "int"),
    "AGG_ENTRY_TOL_PCT": (0.2, 2.0, 0.1, "float"),
    "AGG_PROTECT_MIN_PCT": (0.05, 1.0, 0.05, "float"),
    "AGG_COMPOUND_FACTOR": (0.2, 2.0, 0.1, "float"),
    "TRADE_INTERVAL_MIN": (5, 60, 5, "int"),
    "STEADY_INTERVAL_MIN": (15, 240, 15, "int"),
}


def _clamp(key: str, val: float) -> Any:
    lo, hi, _step, cast = SPECS[key]
    v = max(lo, min(hi, val))
    if cast == "int":
        return int(round(v))
    if cast == "bool":
        return 1 if float(v) >= 0.5 else 0
    return round(float(v), 4)


def _step(key: str, direction: int) -> float:
    return float(SPECS[key][2]) * float(direction)


def _get_num(envmap: dict[str, str], key: str, default: float) -> float:
    try:
        return float(str(envmap.get(key, default)).strip())
    except Exception:
        return float(default)


def _parse_env(text: str) -> tuple[dict[str, str], list[str]]:
    lines = text.splitlines()
    envmap: dict[str, str] = {}
    for line in lines:
        m = re.match(r"^\s*([A-Za-z_][A-Za-z0-9_]*)\s*=\s*(.*)\s*$", line)
        if m:
            envmap[m.group(1)] = m.group(2)
    return envmap, lines


def _set_env_lines(lines: list[str], updates: dict[str, Any]) -> list[str]:
    seen = set()
    out = []
    for line in lines:
        m = re.match(r"^\s*([A-Za-z_][A-Za-z0-9_]*)\s*=", line)
        if not m:
            out.append(line)
            continue
        k = m.group(1)
        if k in updates:
            out.append(f"{k}={updates[k]}")
            seen.add(k)
        else:
            out.append(line)
    for k, v in updates.items():
        if k not in seen:
            out.append(f"{k}={v}")
    return out


def _load_state() -> dict:
    if STATE.exists():
        try:
            return json.loads(STATE.read_text(encoding="utf-8"))
        except Exception:
            pass
    return {"last_date": None, "last_action": None, "history": []}


def _save_state(st: dict) -> None:
    STATE.parent.mkdir(parents=True, exist_ok=True)
    hist = st.get("history") or []
    st["history"] = hist[-60:] if len(hist) > 60 else hist
    STATE.write_text(json.dumps(st, ensure_ascii=False, indent=2), encoding="utf-8")


def decide(stats7: dict, stats30: dict) -> dict:
    n7 = int(stats7.get("trades") or 0)
    wr7 = float(stats7.get("win_rate") or 0.0)
    pnl7 = float(stats7.get("pnl_usdt") or 0.0)
    pf7 = float(stats7.get("profit_factor") or 0.0)
    dd7 = float(stats7.get("max_drawdown_pct") or 0.0)
    avg = float(stats7.get("avg_usdt") or 0.0)

    # Conservative defaults when sample is small
    if n7 < 5:
        return {"mode": "warmup", "reason": f"sample_too_small({n7})", "changes": {}}

    # Modes
    if pnl7 < 0 and (wr7 < 42 or pf7 < 0.9 or dd7 >= 6):
        mode = "defensive"
    elif pnl7 > 0 and wr7 >= 52 and pf7 >= 1.15 and dd7 < 6:
        mode = "aggressive"
    else:
        mode = "neutral"

    changes: dict[str, float | int] = {}

    def adj(key: str, direction: int):
        # direction: +1 increase, -1 decrease
        base = defaults.get(key)
        if base is None:
            return
        changes[key] = _clamp(key, base + _step(key, direction))

    # Read current values later via envmap; we use placeholders here.
    # We'll compute actual deltas in tune() with env values.
    return {"mode": mode, "reason": f"n7={n7} wr7={wr7} pnl7={pnl7} pf7={pf7} dd7={dd7} avg={avg}", "changes": {}}


def tune(force: bool = False) -> dict:
    today = dt.date.today().isoformat()
    st = _load_state()
    if not force and st.get("last_date") == today:
        return {"skipped": True, "reason": "already_tuned_today", "date": today, "last": st.get("last_action")}

    stats7 = ledger.stats(7)
    stats30 = ledger.stats(30)
    n7 = int(stats7.get("trades") or 0)
    wr7 = float(stats7.get("win_rate") or 0.0)
    pnl7 = float(stats7.get("pnl_usdt") or 0.0)
    pf7 = float(stats7.get("profit_factor") or 0.0)
    dd7 = float(stats7.get("max_drawdown_pct") or 0.0)

    if n7 < 5:
        mode = "warmup"
    elif pnl7 < 0 and (wr7 < 42 or pf7 < 0.9 or dd7 >= 6):
        mode = "defensive"
    elif pnl7 > 0 and wr7 >= 52 and pf7 >= 1.15 and dd7 < 6:
        mode = "aggressive"
    else:
        mode = "neutral"

    text = ENV_PATH.read_text(encoding="utf-8") if ENV_PATH.exists() else ""
    envmap, lines = _parse_env(text)

    # Current values (fallback to sane defaults)
    cur = {
        "ALLOW_FLAT": _get_num(envmap, "ALLOW_FLAT", 1),
        "STEADY_ALLOW_FLAT": _get_num(envmap, "STEADY_ALLOW_FLAT", 1),
        "AGG_EVOLVE": _get_num(envmap, "AGG_EVOLVE", 1),
        "AGG_COMPOUND": _get_num(envmap, "AGG_COMPOUND", 1),
        "AGG_ARBITRAGE": _get_num(envmap, "AGG_ARBITRAGE", 1),
        "AGG_RISK_PCT": _get_num(envmap, "AGG_RISK_PCT", 2.5),
        "AGG_MAX_RISK_PCT": _get_num(envmap, "AGG_MAX_RISK_PCT", 5.0),
        "AGG_MAX_LEVERAGE": _get_num(envmap, "AGG_MAX_LEVERAGE", 20),
        "AGG_MIN_STOP_PCT": _get_num(envmap, "AGG_MIN_STOP_PCT", 0.2),
        "AGG_MAX_STOP_PCT": _get_num(envmap, "AGG_MAX_STOP_PCT", 6.0),
        "AGG_MIN_RR": _get_num(envmap, "AGG_MIN_RR", 1.0),
        "AGG_MAX_NOTIONAL_PCT": _get_num(envmap, "AGG_MAX_NOTIONAL_PCT", 800),
        "AGG_DAILY_LOSS_LIMIT_PCT": _get_num(envmap, "AGG_DAILY_LOSS_LIMIT_PCT", 8.0),
        "AGG_MAX_TRADES_PER_DAY": _get_num(envmap, "AGG_MAX_TRADES_PER_DAY", 96),
        "AGG_COOLDOWN_MIN": _get_num(envmap, "AGG_COOLDOWN_MIN", 0),
        "AGG_ENTRY_TOL_PCT": _get_num(envmap, "AGG_ENTRY_TOL_PCT", 0.8),
        "AGG_PROTECT_MIN_PCT": _get_num(envmap, "AGG_PROTECT_MIN_PCT", 0.1),
        "AGG_COMPOUND_FACTOR": _get_num(envmap, "AGG_COMPOUND_FACTOR", 1.0),
        "TRADE_INTERVAL_MIN": _get_num(envmap, "TRADE_INTERVAL_MIN", 15),
        "STEADY_INTERVAL_MIN": _get_num(envmap, "STEADY_INTERVAL_MIN", 60),
    }

    new = dict(cur)
    if mode == "defensive":
        new["ALLOW_FLAT"] = 1
        new["STEADY_ALLOW_FLAT"] = 1
        new["AGG_RISK_PCT"] = _clamp("AGG_RISK_PCT", cur["AGG_RISK_PCT"] - 0.25)
        new["AGG_MAX_RISK_PCT"] = _clamp("AGG_MAX_RISK_PCT", cur["AGG_MAX_RISK_PCT"] - 0.5)
        new["AGG_MAX_LEVERAGE"] = _clamp("AGG_MAX_LEVERAGE", cur["AGG_MAX_LEVERAGE"] - 2)
        new["AGG_MIN_RR"] = _clamp("AGG_MIN_RR", cur["AGG_MIN_RR"] + 0.1)
        new["AGG_MAX_NOTIONAL_PCT"] = _clamp("AGG_MAX_NOTIONAL_PCT", cur["AGG_MAX_NOTIONAL_PCT"] - 100)
        new["AGG_DAILY_LOSS_LIMIT_PCT"] = _clamp("AGG_DAILY_LOSS_LIMIT_PCT", cur["AGG_DAILY_LOSS_LIMIT_PCT"] - 0.5)
        new["AGG_MAX_TRADES_PER_DAY"] = _clamp("AGG_MAX_TRADES_PER_DAY", cur["AGG_MAX_TRADES_PER_DAY"] - 10)
        new["AGG_COOLDOWN_MIN"] = _clamp("AGG_COOLDOWN_MIN", cur["AGG_COOLDOWN_MIN"] + 2)
        new["AGG_ENTRY_TOL_PCT"] = _clamp("AGG_ENTRY_TOL_PCT", cur["AGG_ENTRY_TOL_PCT"] - 0.1)
        new["AGG_PROTECT_MIN_PCT"] = _clamp("AGG_PROTECT_MIN_PCT", cur["AGG_PROTECT_MIN_PCT"] + 0.05)
        new["AGG_MIN_STOP_PCT"] = _clamp("AGG_MIN_STOP_PCT", cur["AGG_MIN_STOP_PCT"] + 0.05)
        new["AGG_MAX_STOP_PCT"] = _clamp("AGG_MAX_STOP_PCT", cur["AGG_MAX_STOP_PCT"] - 0.5)
        new["AGG_COMPOUND_FACTOR"] = _clamp("AGG_COMPOUND_FACTOR", cur["AGG_COMPOUND_FACTOR"] - 0.1)
        new["TRADE_INTERVAL_MIN"] = _clamp("TRADE_INTERVAL_MIN", cur["TRADE_INTERVAL_MIN"] + 5)
        new["STEADY_INTERVAL_MIN"] = _clamp("STEADY_INTERVAL_MIN", cur["STEADY_INTERVAL_MIN"] + 15)
    elif mode == "aggressive":
        new["ALLOW_FLAT"] = 1  # keep flat allowed for high-vol coins
        new["STEADY_ALLOW_FLAT"] = 1
        new["AGG_RISK_PCT"] = _clamp("AGG_RISK_PCT", cur["AGG_RISK_PCT"] + 0.25)
        new["AGG_MAX_RISK_PCT"] = _clamp("AGG_MAX_RISK_PCT", cur["AGG_MAX_RISK_PCT"] + 0.5)
        new["AGG_MAX_LEVERAGE"] = _clamp("AGG_MAX_LEVERAGE", cur["AGG_MAX_LEVERAGE"] + 1)
        new["AGG_MIN_RR"] = _clamp("AGG_MIN_RR", cur["AGG_MIN_RR"] - 0.05)
        new["AGG_MAX_NOTIONAL_PCT"] = _clamp("AGG_MAX_NOTIONAL_PCT", cur["AGG_MAX_NOTIONAL_PCT"] + 50)
        new["AGG_DAILY_LOSS_LIMIT_PCT"] = _clamp("AGG_DAILY_LOSS_LIMIT_PCT", cur["AGG_DAILY_LOSS_LIMIT_PCT"] + 0.5)
        new["AGG_MAX_TRADES_PER_DAY"] = _clamp("AGG_MAX_TRADES_PER_DAY", cur["AGG_MAX_TRADES_PER_DAY"] + 10)
        new["AGG_COOLDOWN_MIN"] = _clamp("AGG_COOLDOWN_MIN", max(0, cur["AGG_COOLDOWN_MIN"] - 1))
        new["AGG_ENTRY_TOL_PCT"] = _clamp("AGG_ENTRY_TOL_PCT", cur["AGG_ENTRY_TOL_PCT"] + 0.1)
        new["AGG_PROTECT_MIN_PCT"] = _clamp("AGG_PROTECT_MIN_PCT", cur["AGG_PROTECT_MIN_PCT"] - 0.02)
        new["AGG_MIN_STOP_PCT"] = _clamp("AGG_MIN_STOP_PCT", cur["AGG_MIN_STOP_PCT"] - 0.02)
        new["AGG_MAX_STOP_PCT"] = _clamp("AGG_MAX_STOP_PCT", cur["AGG_MAX_STOP_PCT"] + 0.25)
        new["AGG_COMPOUND_FACTOR"] = _clamp("AGG_COMPOUND_FACTOR", cur["AGG_COMPOUND_FACTOR"] + 0.1)
        new["TRADE_INTERVAL_MIN"] = _clamp("TRADE_INTERVAL_MIN", cur["TRADE_INTERVAL_MIN"] - 5)
        new["STEADY_INTERVAL_MIN"] = _clamp("STEADY_INTERVAL_MIN", cur["STEADY_INTERVAL_MIN"] - 15)
    else:
        # neutral: small drift toward safe center only if drawdown elevated
        if dd7 >= 5:
            new["AGG_MAX_LEVERAGE"] = _clamp("AGG_MAX_LEVERAGE", cur["AGG_MAX_LEVERAGE"] - 1)
            new["AGG_RISK_PCT"] = _clamp("AGG_RISK_PCT", cur["AGG_RISK_PCT"] - 0.1)
        new["ALLOW_FLAT"] = 1
        new["STEADY_ALLOW_FLAT"] = 1

    # normalize ints/bools
    for k in ("ALLOW_FLAT", "AGG_EVOLVE", "AGG_COMPOUND", "AGG_ARBITRAGE", "AGG_MAX_LEVERAGE", "AGG_MAX_NOTIONAL_PCT", "AGG_MAX_TRADES_PER_DAY", "AGG_COOLDOWN_MIN", "TRADE_INTERVAL_MIN"):
        new[k] = int(new[k])

    changed = {k: new[k] for k in new if str(new[k]) != str(cur.get(k))}
    # Always keep ALLOW_FLAT=1 for high-vol coins policy unless explicitly defensive wants it (it does)
    # but do not force; it is part of managed keys.

    if changed:
        new_lines = _set_env_lines(lines, changed)
        ENV_PATH.write_text("\n".join(new_lines) + "\n", encoding="utf-8")
        # apply to current process so this run uses new values
        import os
        for k,v in changed.items():
            os.environ[k] = str(v)

    record = {
        "date": today,
        "mode": mode,
        "stats7": stats7,
        "stats30": {k: stats30.get(k) for k in ("trades","win_rate","pnl_usdt","profit_factor","max_drawdown_pct")},
        "changed": changed,
        "applied": bool(changed),
    }
    st["last_date"] = today
    st["last_action"] = record
    hist = st.get("history") or []
    hist.append(record)
    st["history"] = hist
    _save_state(st)
    return record
