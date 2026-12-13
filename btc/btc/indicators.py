# -*- coding: utf-8 -*-
"""技术指标与关键价位：15分钟 / 1小时 / 日线 / 周线 四个周期。"""

from __future__ import annotations

import numpy as np
import pandas as pd


def ema(s: pd.Series, n: int) -> float:
    return float(s.ewm(span=n, adjust=False).mean().iloc[-1])


def ema_series(s: pd.Series, n: int) -> pd.Series:
    return s.ewm(span=n, adjust=False).mean()


def rsi(s: pd.Series, n: int = 14) -> float:
    diff = s.diff()
    up = diff.clip(lower=0).ewm(alpha=1 / n, adjust=False).mean()
    dn = (-diff.clip(upper=0)).ewm(alpha=1 / n, adjust=False).mean()
    rs = up / dn.replace(0, np.nan)
    v = 100 - 100 / (1 + rs)
    return float(v.iloc[-1]) if len(v) else 50.0


def _tr(df: pd.DataFrame) -> pd.Series:
    c = df["close"].shift(1)
    return pd.concat([df["high"] - df["low"], (df["high"] - c).abs(), (df["low"] - c).abs()], axis=1).max(axis=1)


def atr(df: pd.DataFrame, n: int = 14) -> float:
    return float(_tr(df).ewm(alpha=1 / n, adjust=False).mean().iloc[-1])


def macd(s: pd.Series) -> tuple[float, float, float]:
    dif = s.ewm(span=12, adjust=False).mean() - s.ewm(span=26, adjust=False).mean()
    dea = dif.ewm(span=9, adjust=False).mean()
    return float(dif.iloc[-1]), float(dea.iloc[-1]), float((dif - dea).iloc[-1])


def _atr_percentile(df: pd.DataFrame, n: int = 14, lookback: int = 100) -> float:
    series = _tr(df).ewm(alpha=1 / n, adjust=False).mean().tail(lookback).dropna()
    if len(series) < 20:
        return 0.5
    return round(float((series < series.iloc[-1]).mean()), 2)


def _swings(df: pd.DataFrame, window: int = 5) -> tuple[list[float], list[float]]:
    highs, lows = [], []
    h, l = df["high"].values, df["low"].values
    for i in range(window, len(df) - window):
        if h[i] == max(h[i - window : i + window + 1]):
            highs.append(float(h[i]))
        if l[i] == min(l[i - window : i + window + 1]):
            lows.append(float(l[i]))
    return highs, lows


def key_levels(df: pd.DataFrame, price: float, basis: float, limit: int = 4) -> dict:
    highs, lows = _swings(df.tail(260))
    highs = [x + basis for x in highs]
    lows = [x + basis for x in lows]
    sup = sorted({round(x, 2) for x in lows if x < price}, reverse=True)[:limit]
    res = sorted({round(x, 2) for x in highs if x > price})[:limit]
    if not sup:
        sup = [round(float(df["low"].tail(60).min()) + basis, 2)]
    if not res:
        res = [round(float(df["high"].tail(60).max()) + basis, 2)]
    return {"supports": sup, "resistances": res}


def _tf_metrics(df: pd.DataFrame, basis: float, price: float) -> dict:
    c = df["close"] + basis
    e20, e50, e200 = ema(c, 20), ema(c, 50), ema(c, 200)
    dif, dea, hist = macd(c)
    a = atr(df)
    mid = ema(c, 20)
    sd = float(c.tail(20).std())
    upper, lower = mid + 2 * sd, mid - 2 * sd
    boll_pos = round((price - lower) / (upper - lower), 3) if upper > lower else 0.5
    trend = "多" if e20 > e50 and price > e50 else ("空" if e20 < e50 and price < e50 else "震荡")
    roc5 = round((price / float(c.iloc[-6]) - 1) * 100, 2) if len(c) > 5 else 0.0
    roc20 = round((price / float(c.iloc[-21]) - 1) * 100, 2) if len(c) > 20 else 0.0
    rng = c.tail(20)
    pos20 = round((price - float(rng.min())) / max(1e-9, float(rng.max()) - float(rng.min())), 3)
    return {
        "trend": trend,
        "ema20": round(e20, 2), "ema50": round(e50, 2), "ema200": round(e200, 2),
        "rsi": round(rsi(c), 1),
        "macd_dif": round(dif, 2), "macd_hist": round(hist, 2),
        "atr": round(a, 2), "atr_pct": round(a / price * 100, 2),
        "dist_ema20_pct": round((price / e20 - 1) * 100, 2),
        "dist_ema200_pct": round((price / e200 - 1) * 100, 2),
        "roc5": roc5, "roc20": roc20,
        "boll_pos": boll_pos, "range_pos_20": pos20,
    }


def analyze(df_d: pd.DataFrame, df_h1: pd.DataFrame, df_m15: pd.DataFrame,
            df_w1: pd.DataFrame, price: float, basis: float) -> dict:
    tf = {
        "15m": _tf_metrics(df_m15, basis, price),
        "1h": _tf_metrics(df_h1, basis, price),
        "1d": _tf_metrics(df_d, basis, price),
        "1w": _tf_metrics(df_w1, basis, price),
    }
    d = tf["1d"]
    h1 = tf["1h"]
    atr_pct_rank = _atr_percentile(df_d)
    if atr_pct_rank >= 0.8:
        regime = "高波动"
    elif d["trend"] != "震荡" and h1["trend"] == d["trend"]:
        regime = "趋势"
    else:
        regime = "区间"
    c_d = df_d["close"] + basis
    return {
        "price": price,
        "tf": tf,
        "regime": regime,
        "trend": {"多": "多头", "空": "空头", "震荡": "震荡"}[d["trend"]],
        # 兼容旧字段
        "ema20": d["ema20"], "ema50": d["ema50"], "ema200": d["ema200"],
        "ema20_h1": h1["ema20"], "ema50_h1": h1["ema50"],
        "rsi_d": d["rsi"], "rsi_h1": h1["rsi"],
        "macd_dif_h1": h1["macd_dif"], "macd_hist_h1": h1["macd_hist"],
        "atr_d": d["atr"], "atr_h1": h1["atr"], "atr_pct": d["atr_pct"],
        "atr_percentile": atr_pct_rank,
        "range_pos_20": d["range_pos_20"],
        "range_pos_60": round(
            (price - float(c_d.tail(60).min())) / max(1e-9, float(c_d.tail(60).max()) - float(c_d.tail(60).min())), 3
        ),
        "chg_1d": round((price / float(c_d.iloc[-2]) - 1) * 100, 2) if len(c_d) > 1 else 0.0,
        "chg_7d": round((price / float(c_d.iloc[-6]) - 1) * 100, 2) if len(c_d) > 6 else 0.0,
        "chg_30d": round((price / float(c_d.iloc[-25]) - 1) * 100, 2) if len(c_d) > 25 else 0.0,
        "chg_90d": round((price / float(c_d.iloc[-65]) - 1) * 100, 2) if len(c_d) > 65 else 0.0,
        "levels": key_levels(df_h1, price, basis),
        "levels_daily": key_levels(df_d, price, basis, limit=3),
    }