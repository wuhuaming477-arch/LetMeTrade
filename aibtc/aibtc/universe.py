# -*- coding: utf-8 -*-
"""Dynamic symbol universe selection.

Picks a high-liquidity, high-momentum USDT perpetual for this run.
No external dependency beyond existing exchange + datasource.
"""
from __future__ import annotations

import json
import time
from typing import Any

from . import config, datasource


_CACHE: dict[str, Any] = {"ts": 0.0, "key": None, "data": None}


def _cfg(cfg: dict) -> dict:
    u = dict((cfg or {}).get("universe") or {})
    u.setdefault("enabled", True)
    u.setdefault("dynamic", True)
    u.setdefault("quote", "USDT")
    u.setdefault("top_n", 20)
    u.setdefault("min_quote_volume", 5_000_000)
    u.setdefault("min_change_pct", 0.8)
    u.setdefault("candidate_limit", 6)
    u.setdefault("cache_ttl_sec", 180)
    u.setdefault("blacklist", [])
    u.setdefault("whitelist", [])
    return u


def scan(exchange, cfg: dict) -> list[dict]:
    u = _cfg(cfg)
    if not u.get("enabled", True):
        sym = config.symbol()
        return [{"symbol": sym, "score": 0, "reason": "universe disabled"}]
    key = (config.load().get("exchange"), u.get("quote"), int(u.get("top_n") or 20))
    now = time.time()
    if _CACHE["data"] is not None and _CACHE["key"] == key and now - float(_CACHE["ts"]) < float(u.get("cache_ttl_sec") or 180):
        return list(_CACHE["data"])

    quote = str(u.get("quote") or "USDT").upper()
    rows = []
    try:
        rows = exchange.top_movers(limit=int(u.get("top_n") or 20), quote=quote)
    except Exception:
        rows = []
    wl = {config._norm_symbol(x) for x in (u.get("whitelist") or []) if config._norm_symbol(x)}
    bl = {config._norm_symbol(x) for x in (u.get("blacklist") or []) if config._norm_symbol(x)}
    min_vol = float(u.get("min_quote_volume") or 0)
    min_chg = float(u.get("min_change_pct") or 0)
    out = []
    for r in rows:
        sym = config._norm_symbol(r.get("symbol"))
        if not sym or not sym.endswith(quote):
            continue
        if bl and sym in bl:
            continue
        if wl and sym not in wl:
            continue
        vol = float(r.get("quote_volume") or 0)
        chg = float(r.get("chg_pct") or 0)
        if vol < min_vol:
            continue
        if abs(chg) < min_chg and not wl:
            # still allow if extremely liquid
            if vol < min_vol * 3:
                continue
        # base score: liquidity + momentum
        score = (vol ** 0.5) / 1000.0 + abs(chg) * 8 + max(0.0, chg) * 1.5
        out.append({
            "symbol": sym,
            "price": float(r.get("price") or 0),
            "quote_volume": vol,
            "chg_pct": chg,
            "score": round(score, 3),
            "reason": f"vol={vol:.0f} chg={chg:+.2f}%",
        })
    # ensure configured symbol is considered as fallback
    cur = config.symbol()
    if cur and not any(x["symbol"] == cur for x in out):
        out.append({"symbol": cur, "price": 0.0, "quote_volume": 0.0, "chg_pct": 0.0, "score": -1, "reason": "current-config"})
    out.sort(key=lambda x: x["score"], reverse=True)
    limit = max(1, int(u.get("candidate_limit") or 6))
    data = out[:limit]
    _CACHE.update({"ts": now, "key": key, "data": data})
    # persist small debug snapshot
    try:
        p = config.ROOT / "cache" / "universe.json"
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(json.dumps({"ts": int(now), "candidates": data}, ensure_ascii=False, indent=2), encoding="utf-8")
    except Exception:
        pass
    return data


def pick(exchange, cfg: dict, current_symbol: str | None = None, position_side: str = "FLAT") -> dict:
    """Pick symbol for this run. Keep current symbol when holding a position."""
    u = _cfg(cfg)
    cur = config._norm_symbol(current_symbol) or config.symbol()
    if not u.get("enabled", True) or not u.get("dynamic", True):
        return {"symbol": cur, "reason": "dynamic disabled", "candidates": []}
    # If in position, do not switch symbol (would orphan management).
    if str(position_side or "FLAT").upper() != "FLAT" and cur:
        return {"symbol": cur, "reason": "keep-current-has-position", "candidates": []}
    cands = scan(exchange, cfg)
    if not cands:
        return {"symbol": cur, "reason": "no-candidates", "candidates": []}
    best = cands[0]
    return {"symbol": best["symbol"], "reason": best.get("reason", ""), "candidates": cands, "best": best}
