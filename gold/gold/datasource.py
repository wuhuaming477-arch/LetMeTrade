# -*- coding: utf-8 -*-
"""行情数据：伦敦金现价（新浪）+ COMEX 黄金期货K线（Yahoo）。

说明
  - Yahoo 的 XAUUSD=X 无数据，GC=F（COMEX 黄金）可用，充当K线与指标的数据源；
  - 现价取新浪外盘 hf_XAU（伦敦金现货），两者之差作为基差，
    所有价位在输出前统一平移同一基差，保证与现价同口径。
"""

from __future__ import annotations

import datetime as dt
from functools import lru_cache

import pandas as pd
import requests

from . import config

UA = {"User-Agent": "Mozilla/5.0"}
YAHOO = "https://query1.finance.yahoo.com/v8/finance/chart/GC=F"
SINA = "https://hq.sinajs.cn/list=hf_XAU"
TZ = "Asia/Shanghai"


class DataUnavailable(RuntimeError):
    pass


@lru_cache(maxsize=8)
def _bars(interval: str, rng: str, ttl_key: int = 0) -> pd.DataFrame:
    try:
        r = requests.get(YAHOO, params={"interval": interval, "range": rng}, headers=UA, timeout=25)
        j = r.json()["chart"]["result"][0]
        q = j["indicators"]["quote"][0]
        df = pd.DataFrame({
            "ts": j["timestamp"],
            "open": q["open"], "high": q["high"], "low": q["low"], "close": q["close"],
        }).dropna()
        df["dt"] = pd.to_datetime(df["ts"], unit="s", utc=True).dt.tz_convert(TZ)
        return df.reset_index(drop=True)
    except Exception as e:
        raise DataUnavailable(f"Yahoo GC=F {interval} 不可用: {e}") from e


def daily(rng: str = "2y") -> pd.DataFrame:
    return _bars("1d", rng)


def hourly(rng: str = "3mo") -> pd.DataFrame:
    return _bars("60m", rng)


def m15(rng: str = "1mo") -> pd.DataFrame:
    return _bars("15m", rng)


def weekly(rng: str = "5y") -> pd.DataFrame:
    return _bars("1wk", rng)


# 跨资产：美元、美债收益率、股指、白银、原油、黄金ETF、BTC、波动率
CROSS = {
    "美元指数": "DX-Y.NYB",
    "美债10Y": "^TNX",
    "标普500": "^GSPC",
    "白银": "SI=F",
    "原油": "CL=F",
    "黄金ETF": "GLD",
    "比特币": "BTC-USD",
    "VIX": "^VIX",
    "黄金波动率": "^GVZ",
}


def cross_assets(ttl: int = 180) -> dict:
    """跨资产涨跌，用于判断风险偏好与美元/利率环境。"""
    import time

    cache_file = config.ROOT / "cache" / "cross.json"
    cache_file.parent.mkdir(parents=True, exist_ok=True)
    if cache_file.exists() and time.time() - cache_file.stat().st_mtime < ttl:
        try:
            import json

            return json.loads(cache_file.read_text(encoding="utf-8"))
        except Exception:
            pass

    out = {}
    for name, sym in CROSS.items():
        try:
            r = requests.get(
                f"https://query1.finance.yahoo.com/v8/finance/chart/{sym}",
                params={"interval": "1d", "range": "1mo"},
                headers=UA, timeout=20,
            )
            j = r.json()["chart"]["result"][0]
            c = [x for x in j["indicators"]["quote"][0]["close"] if x is not None]
            if len(c) < 2:
                continue
            out[name] = {
                "symbol": sym,
                "price": round(float(c[-1]), 3),
                "chg_1d": round((c[-1] / c[-2] - 1) * 100, 2),
                "chg_5d": round((c[-1] / c[-6] - 1) * 100, 2) if len(c) >= 6 else None,
            }
        except Exception:
            continue
    if out:
        try:
            import json

            cache_file.write_text(json.dumps(out, ensure_ascii=False), encoding="utf-8")
        except Exception:
            pass
    return out


def _sina_spot() -> dict:
    try:
        r = requests.get(SINA, headers={**UA, "Referer": "https://finance.sina.com.cn"}, timeout=10)
        r.encoding = "gbk"
        body = r.text.split('"')[1]
        f = body.split(",")
        return {"price": float(f[0]), "time": f[6], "date": f[12], "raw": f}
    except Exception as e:
        raise DataUnavailable(f"新浪伦敦金报价不可用: {e}") from e


def quote() -> dict:
    """现价 + 昨收 + 当日高低 + 基差。"""
    d = daily()
    h = hourly()
    spot = _sina_spot()
    gc_price = float(h["close"].iloc[-1])
    today = dt.date.today()
    completed = d[d["dt"].dt.date < today]
    day = d[d["dt"].dt.date == today]
    basis = spot["price"] - gc_price
    if len(day):
        bar = day.iloc[-1]
        prev_close = float(completed["close"].iloc[-1]) + basis if len(completed) else float(d["close"].iloc[-2]) + basis
    elif len(completed) >= 2:
        bar = completed.iloc[-1]
        prev_close = float(completed["close"].iloc[-2]) + basis
    else:
        bar = d.iloc[-1]
        prev_close = float(d["close"].iloc[-2]) + basis
    high, low = float(bar["high"]) + basis, float(bar["low"]) + basis
    return {
        "price": round(spot["price"], 2),
        "prev_close": round(prev_close, 2),
        "high": round(high, 2),
        "low": round(low, 2),
        "basis": basis,
        "gc_price": gc_price,
        "time": f"{spot['date']} {spot['time']}",
        "source": "sina+XAU / yahoo GC=F",
    }


def shifted_levels(value: float, basis: float) -> float:
    return round(value + basis, 2)