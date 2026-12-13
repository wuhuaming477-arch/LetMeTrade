# -*- coding: utf-8 -*-
"""技术指标计算：单周期 25 指标 + 信号归一（与 qtrade 同口径）。

每个指标输出 signal ∈ [-1, 1]，正=偏多、负=偏空；0 表示该指标不参与方向判断。
所有归一规则固定写在下方 _SIGNAL 中，不做临场调整。
"""

from __future__ import annotations

import math

import numpy as np
import pandas as pd

# 指标权重（与 qtrade 指标库保持一致）
WEIGHT = {
    "rsi14": 1.0,
    "stochk14": 0.8,
    "macdhist": 1.0,
    "ema20slope": 1.1,
    "ema50slope": 1.0,
    "ema_spread": 1.1,
    "vs_ema200": 1.0,
    "atr14": 0.6,
    "bb_pctb": 0.7,
    "bb_width": 0.6,
    "roc10": 0.9,
    "vol_ratio": 0.8,
    "obv_slope": 0.9,
    "vwap_dev": 0.7,
    "mfi14": 0.8,
    "cci20": 0.7,
    "willr14": 0.7,
    "body_ratio": 0.5,
    "upper_wick": 0.4,
    "lower_wick": 0.4,
    "range_pos": 0.8,
    "dist_high20": 0.8,
    "dist_low20": 0.8,
    "consec": 0.5,
    "atr_z": 0.6,
}

NAMES = {
    "rsi14": "RSI(14)",
    "stochk14": "随机指标 %K(14)",
    "macdhist": "MACD 柱/价格(%)",
    "ema20slope": "EMA20 斜率(%)",
    "ema50slope": "EMA50 斜率(%)",
    "ema_spread": "EMA20-EMA50 差(%)",
    "vs_ema200": "价格偏离 EMA200(%)",
    "atr14": "ATR(14)/价格(%)",
    "bb_pctb": "布林 %B(20,2)",
    "bb_width": "布林带宽(%)",
    "roc10": "ROC(10)(%)",
    "vol_ratio": "量比(当前/MA20)",
    "obv_slope": "OBV 10根变化(归一)",
    "vwap_dev": "VWAP(100) 偏离(%)",
    "mfi14": "MFI(14)",
    "cci20": "CCI(20)",
    "willr14": "Williams %R(14)",
    "body_ratio": "K线实体占比",
    "upper_wick": "上影线占比",
    "lower_wick": "下影线占比",
    "range_pos": "100根区间位置",
    "dist_high20": "距20根高点(%)",
    "dist_low20": "距20根低点(%)",
    "consec": "连续同向K线数(根)",
    "atr_z": "ATR Z-Score(60)",
}

UNITS = {
    "macdhist": "%",
    "ema20slope": "%",
    "ema50slope": "%",
    "ema_spread": "%",
    "vs_ema200": "%",
    "atr14": "%",
    "bb_width": "%",
    "roc10": "%",
    "vol_ratio": "x",
    "vwap_dev": "%",
    "dist_high20": "%",
    "dist_low20": "%",
    "consec": "根",
    "atr_z": "σ",
}


def _clip(x: float, lo: float = -1.0, hi: float = 1.0) -> float:
    return float(max(lo, min(hi, x)))


def _last(s: pd.Series):
    if s is None or len(s) == 0:
        return None
    v = s.iloc[-1]
    if v is None or (isinstance(v, float) and not math.isfinite(v)):
        return None
    try:
        return float(v)
    except Exception:
        return None


def _ema(s: pd.Series, n: int) -> pd.Series:
    return s.ewm(span=n, adjust=False).mean()


def _rsi(close: pd.Series, n: int = 14) -> pd.Series:
    d = close.diff()
    up = d.clip(lower=0).ewm(alpha=1 / n, adjust=False).mean()
    dn = (-d.clip(upper=0)).ewm(alpha=1 / n, adjust=False).mean()
    return 100 - 100 / (1 + up / dn.replace(0, np.nan))


def _atr_series(df: pd.DataFrame, n: int = 14) -> pd.Series:
    h, l, c = df["high"], df["low"], df["close"]
    pc = c.shift(1)
    tr = pd.concat([h - l, (h - pc).abs(), (l - pc).abs()], axis=1).max(axis=1)
    return tr.ewm(alpha=1 / n, adjust=False).mean()


def compute(df: pd.DataFrame, timeframe: str) -> list[dict]:
    """计算一个周期的全部指标，返回指标字典列表。"""
    if df is None or len(df) < 30:
        return []

    d = df.copy()
    o, h, l, c = d["open"], d["high"], d["low"], d["close"]
    v = pd.to_numeric(d.get("volume", pd.Series(0.0, index=d.index)), errors="coerce").fillna(0.0)
    n = len(d)

    ema20, ema50 = _ema(c, 20), _ema(c, 50)
    rsi = _rsi(c)
    low14, high14 = l.rolling(14).min(), h.rolling(14).max()
    stoch_k = (c - low14) / (high14 - low14).replace(0, np.nan) * 100
    dif = _ema(c, 12) - _ema(c, 26)
    dea = _ema(dif, 9)
    macd_pct = (dif - dea) * 2 / c * 100
    atr = _atr_series(d)
    mid = c.rolling(20).mean()
    sd = c.rolling(20).std()
    upper, lower = mid + 2 * sd, mid - 2 * sd
    bb_pctb = (c - lower) / (upper - lower).replace(0, np.nan)
    bb_width = (upper - lower) / mid * 100
    roc10 = c.pct_change(10) * 100
    vol_ma20 = v.rolling(20).mean()
    vol_ratio = v / vol_ma20.replace(0, np.nan)
    obv = (np.sign(c.diff().fillna(0)) * v).cumsum()
    obv_slope = (obv - obv.shift(10)) / v.rolling(10).sum().replace(0, np.nan)
    tp = (h + l + c) / 3
    vwap = (tp * v).rolling(100).sum() / v.rolling(100).sum().replace(0, np.nan)
    vwap_dev = (c / vwap - 1) * 100
    mf = tp * v
    pos = mf.where(tp > tp.shift(1), 0.0)
    neg = mf.where(tp < tp.shift(1), 0.0)
    mfi = 100 - 100 / (1 + pos.rolling(14).sum() / neg.rolling(14).sum().replace(0, np.nan))
    cci_ma = tp.rolling(20).mean()
    cci = (tp - cci_ma) / (0.015 * (tp - cci_ma).abs().rolling(20).mean().replace(0, np.nan))
    hh14, ll14 = h.rolling(14).max(), l.rolling(14).min()
    willr = (hh14 - c) / (hh14 - ll14).replace(0, np.nan) * -100
    body = (c - o) / (h - l).replace(0, np.nan)
    upper_wick = (h - pd.concat([o, c], axis=1).max(axis=1)) / (h - l).replace(0, np.nan)
    lower_wick = (pd.concat([o, c], axis=1).min(axis=1) - l) / (h - l).replace(0, np.nan)
    hh100, ll100 = h.rolling(100).max(), l.rolling(100).min()
    range_pos = (c - ll100) / (hh100 - ll100).replace(0, np.nan)
    dist_high20 = (c / h.rolling(20).max() - 1) * 100
    dist_low20 = (c / l.rolling(20).min() - 1) * 100
    sign = np.sign(c.diff())
    run = sign.groupby((sign != sign.shift()).cumsum()).cumcount() + 1
    consec = (run * sign.replace(0, np.nan)).fillna(0)
    atr_pct = atr / c * 100
    atr_z = (atr - atr.rolling(60).mean()) / atr.rolling(60).std().replace(0, np.nan)

    # 原始值（提供给报告展示）
    raw = {
        "rsi14": _last(rsi),
        "stochk14": _last(stoch_k),
        "macdhist": _last(macd_pct),
        "ema20slope": _last((ema20 / ema20.shift(1) - 1) * 100),
        "ema50slope": _last((ema50 / ema50.shift(1) - 1) * 100),
        "ema_spread": _last((ema20 / ema50 - 1) * 100),
        "vs_ema200": _last((c / _ema(c, 200) - 1) * 100) if n >= 200 else None,
        "atr14": _last(atr_pct),
        "bb_pctb": _last(bb_pctb),
        "bb_width": _last(bb_width),
        "roc10": _last(roc10),
        "vol_ratio": _last(vol_ratio),
        "obv_slope": _last(obv_slope),
        "vwap_dev": _last(vwap_dev),
        "mfi14": _last(mfi),
        "cci20": _last(cci),
        "willr14": _last(willr),
        "body_ratio": _last(body),
        "upper_wick": _last(upper_wick),
        "lower_wick": _last(lower_wick),
        "range_pos": _last(range_pos),
        "dist_high20": _last(dist_high20),
        "dist_low20": _last(dist_low20),
        "consec": _last(consec),
        "atr_z": _last(atr_z),
    }

    # 信号归一（固定规则）
    def sg(key):
        x = raw.get(key)
        if x is None:
            return None
        if key == "rsi14":
            return _clip((x - 50) / 30)
        if key == "stochk14":
            return _clip((x - 50) / 50)
        if key == "macdhist":
            return _clip(x * 4)
        if key in ("ema20slope", "ema50slope"):
            return _clip(x * 2)
        if key == "ema_spread":
            return _clip(x * 1.2)
        if key == "vs_ema200":
            return _clip(x / 10)
        if key in ("atr14", "bb_width", "atr_z"):
            return 0.0
        if key == "bb_pctb":
            return _clip((x - 0.5) * 2)
        if key == "roc10":
            return _clip(x / 1.5)
        if key == "vol_ratio":
            return _clip((x - 1) * 0.5)
        if key == "obv_slope":
            return _clip(x * 2)
        if key == "vwap_dev":
            return _clip(x / 3)
        if key == "mfi14":
            return _clip((x - 50) / 50)
        if key == "cci20":
            return _clip(x / 200)
        if key == "willr14":
            return _clip((x + 50) / 50)
        if key == "body_ratio":
            return _clip(x)
        if key == "upper_wick":
            return _clip(-0.5 * x)
        if key == "lower_wick":
            return _clip(0.5 * x)
        if key == "range_pos":
            return _clip((x - 0.5) * 2)
        if key == "dist_high20":
            return _clip(x / 5)
        if key == "dist_low20":
            return _clip(x / 5)
        if key == "consec":
            return _clip(x * 0.2)
        return 0.0

    out = []
    for key, name in NAMES.items():
        val = raw.get(key)
        sig = sg(key)
        status = "ok" if (val is not None and sig is not None) else "insufficient"
        out.append(
            {
                "id": f"micro.{timeframe}.{key}",
                "group": "micro",
                "timeframe": timeframe,
                "name": f"{name} @{timeframe}",
                "key": key,
                "value": None if val is None else round(val, 4),
                "unit": UNITS.get(key, ""),
                "signal": None if sig is None else round(sig, 4),
                "weight": WEIGHT[key],
                "status": status,
                "source": "sina_kline",
            }
        )
    return out


def weighted_score(sigs: list[dict]) -> tuple[float | None, float, int]:
    """加权平均信号。返回 (分数, 覆盖率, 可用指标数)。"""
    ok = [s for s in sigs if s["status"] == "ok"]
    if not ok:
        return None, 0.0, 0
    w = sum(s["weight"] for s in ok)
    score = sum(s["signal"] * s["weight"] for s in ok) / w
    coverage = len(ok) / len(sigs) if sigs else 0.0
    return round(score, 4), round(coverage, 4), len(ok)


def consistency(sigs: list[dict], direction: int) -> float:
    """与最终方向一致的指标权重占比。"""
    ok = [s for s in sigs if s["status"] == "ok"]
    total = sum(s["weight"] for s in ok)
    if total <= 0:
        return 0.0
    agree = sum(s["weight"] for s in ok if np.sign(s["signal"]) == direction)
    return round(agree / total, 4)