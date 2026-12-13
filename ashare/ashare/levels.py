# -*- coding: utf-8 -*-
"""支撑/阻力位与波动区间（基于日线枢轴点聚类）。"""

from __future__ import annotations

import pandas as pd


def atr_value(df: pd.DataFrame, n: int = 14) -> float:
    h, l, c = df["high"], df["low"], df["close"]
    pc = c.shift(1)
    tr = pd.concat([h - l, (h - pc).abs(), (l - pc).abs()], axis=1).max(axis=1)
    return float(tr.ewm(alpha=1 / n, adjust=False).mean().iloc[-1])


def _pivots(df: pd.DataFrame, left: int = 3, right: int = 3, tol: float = 0.006):
    """识别局部高低点并聚类成价位，统计触碰次数。"""
    h = df["high"].to_numpy()
    l = df["low"].to_numpy()
    dates = df["date"].to_numpy()
    pts = []
    for i in range(left, len(df) - right):
        wh = h[i - left : i + right + 1]
        wl = l[i - left : i + right + 1]
        if h[i] >= wh.max():
            pts.append((float(h[i]), dates[i], "resistance"))
        if l[i] <= wl.min():
            pts.append((float(l[i]), dates[i], "support"))

    merged = []
    for price, ts, kind in sorted(pts, key=lambda x: x[0]):
        if merged and abs(price - merged[-1]["price"]) / merged[-1]["price"] <= tol:
            m = merged[-1]
            m["price"] = (m["price"] * m["touches"] + price) / (m["touches"] + 1)
            m["touches"] += 1
            m["last_touch"] = max(m["last_touch"], ts)
            m["kind"] = kind
        else:
            merged.append({"price": price, "touches": 1, "last_touch": ts, "kind": kind})
    return merged


def analyze(df: pd.DataFrame, price: float | None = None) -> dict:
    """返回支撑阻力、ATR、区间位置与买卖区间。"""
    if df is None or len(df) < 30:
        return {"status": "unavailable", "reason": "日线样本不足 30 根"}

    d = df.reset_index(drop=True)
    last_price = float(d["close"].iloc[-1]) if price is None else float(price)
    atr = atr_value(d)
    atr_pct = atr / last_price * 100

    # 只用近 2 年数据识别枢轴，避免十几年前的老价位干扰当前结构
    merged = _pivots(d.tail(500))
    supports = sorted([m for m in merged if m["price"] < last_price], key=lambda x: -x["price"])[:5]
    resistances = sorted([m for m in merged if m["price"] > last_price], key=lambda x: x["price"])[:5]

    def touches_out(items):
        return [
            {
                "price": round(m["price"], 2),
                "kind": m["kind"],
                "touches": m["touches"],
                "last_touch": str(m["last_touch"]),
            }
            for m in items
        ]

    d["dt"] = pd.to_datetime(d["date"])
    latest = d["dt"].iloc[-1]
    horizons = []
    for days in (7, 30, 90, 365):
        win = d[d["dt"] >= latest - pd.Timedelta(days=days)]
        if len(win) < 2:
            horizons.append({"days": days, "complete": False})
            continue
        hi, lo = float(win["high"].max()), float(win["low"].min())
        span = hi - lo
        horizons.append(
            {
                "days": days,
                "complete": days <= 365 and len(win) >= min(days * 0.4, 5),
                "high": round(hi, 2),
                "low": round(lo, 2),
                "ret_pct": round((last_price / float(win["close"].iloc[0]) - 1) * 100, 2),
                "range_pos": round((last_price - lo) / span, 4) if span > 0 else None,
                "from_high_pct": round((last_price / hi - 1) * 100, 2),
                "from_low_pct": round((last_price / lo - 1) * 100, 2),
            }
        )

    s1 = supports[0]["price"] if supports else float(d["low"].tail(30).min())
    r1 = resistances[0]["price"] if resistances else float(d["high"].tail(30).max())
    zones = {
        "buy_low": round(s1 - 0.3 * atr, 2),
        "buy_high": round(s1 + 0.3 * atr, 2),
        "sell_low": round(r1 - 0.2 * atr, 2),
        "sell_high": round(r1 + 0.3 * atr, 2),
        "stop_ref": round(s1 - atr, 2),
    }

    ma = {
        "ma20": round(float(d["close"].rolling(20).mean().iloc[-1]), 2) if len(d) >= 20 else None,
        "ma60": round(float(d["close"].rolling(60).mean().iloc[-1]), 2) if len(d) >= 60 else None,
        "ma250": round(float(d["close"].rolling(250).mean().iloc[-1]), 2) if len(d) >= 250 else None,
    }

    return {
        "status": "ok",
        "price": round(last_price, 2),
        "atr_1d": round(atr, 2),
        "atr_pct": round(atr_pct, 2),
        "high_20": round(float(d["high"].tail(20).max()), 2),
        "low_20": round(float(d["low"].tail(20).min()), 2),
        "high_5": round(float(d["high"].tail(5).max()), 2),
        "low_5": round(float(d["low"].tail(5).min()), 2),
        "high_all": round(float(d["high"].max()), 2),
        "low_all": round(float(d["low"].min()), 2),
        "high_52w": horizons[3].get("high"),
        "low_52w": horizons[3].get("low"),
        "supports": touches_out(supports),
        "resistances": touches_out(resistances),
        "horizons": horizons,
        "zones": zones,
        "ma": ma,
        "as_of": str(d["date"].iloc[-1]),
    }