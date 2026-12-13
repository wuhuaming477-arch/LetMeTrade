# -*- coding: utf-8 -*-
"""行情数据：现价与多周期K线，全部走多源镜像。品种由 config.symbol() 决定。

镜像顺序
  现价：币安 → OKX → 火币 → Coinbase → Yahoo
  K线：币安 → 币安备用域名 → OKX → Yahoo → Coinbase

现价与K线可能落在不同交易所，两者之差作为基差；指标价位统一平移同一基差，
保证邮件里的所有价格与现价同口径。任一源失败都会自动换下一个，全部失败才报错。
"""

from __future__ import annotations

import datetime as dt
import json
import time

import pandas as pd
import requests

from . import config
from .net import first_ok, limited

TZ = "Asia/Shanghai"
UA = {"User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
                    "(KHTML, like Gecko) Chrome/142.0.0.0 Safari/537.36"}

BINANCE = "https://api.binance.com/api/v3"
BINANCE_VISION = "https://data-api.binance.vision/api/v3"
OKX = "https://www.okx.com/api/v5/market"
HTX = "https://api.huobi.pro"
COINBASE = "https://api.exchange.coinbase.com"
YAHOO_BASE = "https://query1.finance.yahoo.com/v8/finance/chart/"


def _yahoo_url() -> str:
    return YAHOO_BASE + config.meta()["yahoo"]

OKX_BAR = {"15m": "15m", "1h": "1H", "1d": "1D", "1w": "1W"}
YAHOO_RANGE = {"15m": ("15m", "1mo"), "1h": ("60m", "3mo"), "1d": ("1d", "2y"), "1w": ("1wk", "5y")}
CB_GRAN = {"15m": 900, "1h": 3600, "1d": 86400}

LAST_KLINE_SOURCE = ""
_MEM: dict = {}
_MEM_TTL = 300


class DataUnavailable(RuntimeError):
    pass


def _fmt(ts_ms: int) -> str:
    return dt.datetime.fromtimestamp(ts_ms / 1000).strftime("%Y-%m-%d %H:%M:%S")


# ---------------------------------------------------------------- K 线镜像

def _kl_binance(interval: str, limit: int, base: str = BINANCE) -> pd.DataFrame:
    r = requests.get(f"{base}/klines", params={"symbol": config.symbol(), "interval": interval, "limit": limit},
                     headers=UA, timeout=15)
    rows = r.json()
    if not isinstance(rows, list) or not rows:
        raise DataUnavailable("币安K线无数据")
    df = pd.DataFrame(rows).iloc[:, :6]
    df.columns = ["open_time", "open", "high", "low", "close", "volume"]
    for c in ("open", "high", "low", "close", "volume"):
        df[c] = df[c].astype(float)
    df["ts"] = df["open_time"].astype("int64") // 1000
    df["dt"] = pd.to_datetime(df["ts"], unit="s", utc=True).dt.tz_convert(TZ)
    return df[["ts", "open", "high", "low", "close", "volume", "dt"]].sort_values("dt").reset_index(drop=True)


def _kl_okx(interval: str, limit: int) -> pd.DataFrame:
    r = requests.get(f"{OKX}/candles",
                     params={"instId": config.meta()["okx"], "bar": OKX_BAR[interval], "limit": str(limit)},
                     headers=UA, timeout=15)
    rows = r.json().get("data") or []
    if not rows:
        raise DataUnavailable("OKX K线无数据")
    df = pd.DataFrame(rows).iloc[:, :6]
    df.columns = ["ts", "open", "high", "low", "close", "volume"]
    for c in ("open", "high", "low", "close", "volume"):
        df[c] = df[c].astype(float)
    df["ts"] = df["ts"].astype("int64") // 1000
    df["dt"] = pd.to_datetime(df["ts"], unit="s", utc=True).dt.tz_convert(TZ)
    return df[["ts", "open", "high", "low", "close", "volume", "dt"]].sort_values("dt").reset_index(drop=True)


def _kl_yahoo(interval: str, limit: int) -> pd.DataFrame:
    iv, rng = YAHOO_RANGE[interval]
    r = requests.get(_yahoo_url(), params={"interval": iv, "range": rng}, headers=UA, timeout=20)
    j = r.json()["chart"]["result"][0]
    q = j["indicators"]["quote"][0]
    df = pd.DataFrame({"ts": j["timestamp"], "open": q["open"], "high": q["high"],
                       "low": q["low"], "close": q["close"]}).dropna()
    if df.empty:
        raise DataUnavailable("Yahoo K线无数据")
    df["dt"] = pd.to_datetime(df["ts"], unit="s", utc=True).dt.tz_convert(TZ)
    return df[["ts", "open", "high", "low", "close", "dt"]].sort_values("dt").reset_index(drop=True)


def _kl_coinbase(interval: str, limit: int) -> pd.DataFrame:
    if interval not in CB_GRAN:
        raise DataUnavailable("Coinbase 不支持该周期")
    r = requests.get(f"{COINBASE}/products/{config.meta()['coinbase']}/candles",
                     params={"granularity": CB_GRAN[interval]}, headers=UA, timeout=15)
    rows = r.json()
    if not isinstance(rows, list) or not rows:
        raise DataUnavailable("Coinbase K线无数据")
    df = pd.DataFrame(rows).iloc[:, :6]
    df.columns = ["ts", "low", "high", "open", "close", "volume"]
    for c in ("open", "high", "low", "close", "volume"):
        df[c] = df[c].astype(float)
    df["ts"] = df["ts"].astype("int64")
    df["dt"] = pd.to_datetime(df["ts"], unit="s", utc=True).dt.tz_convert(TZ)
    return df[["ts", "open", "high", "low", "close", "volume", "dt"]].sort_values("dt").reset_index(drop=True)


KLINE_SOURCES = (
    ("币安", lambda i, n: _kl_binance(i, n, BINANCE)),
    ("币安备用", lambda i, n: _kl_binance(i, n, BINANCE_VISION)),
    ("OKX", _kl_okx),
    ("Yahoo", _kl_yahoo),
    ("Coinbase", _kl_coinbase),
)


def bars(interval: str, limit: int = 400) -> pd.DataFrame:
    """多周期K线，带 5 分钟内存缓存与多源镜像。"""
    global LAST_KLINE_SOURCE
    key = (config.symbol(), interval, limit)
    hit = _MEM.get(key)
    if hit and time.time() - hit[0] < _MEM_TTL:
        LAST_KLINE_SOURCE = hit[1]
        return hit[2]
    errors = []
    for name, fn in KLINE_SOURCES:
        try:
            df = limited(lambda: fn(interval, limit), 20)
        except Exception as e:
            errors.append(f"{name}: {type(e).__name__} {str(e)[:50]}")
            continue
        if df is not None and len(df) >= 30:
            _MEM[key] = (time.time(), name, df)
            LAST_KLINE_SOURCE = name
            return df
        errors.append(f"{name}: 数据不足")
    raise DataUnavailable("K线全部源不可用 → " + " | ".join(errors))


def daily(rng: int = 400) -> pd.DataFrame:
    return bars("1d", rng)


def hourly(rng: int = 400) -> pd.DataFrame:
    return bars("1h", rng)


def m15(rng: int = 400) -> pd.DataFrame:
    return bars("15m", rng)


def weekly(rng: int = 300) -> pd.DataFrame:
    return bars("1w", rng)


# ---------------------------------------------------------------- 现价镜像

def _sp_binance() -> dict:
    j = requests.get(f"{BINANCE}/ticker/24hr", params={"symbol": config.symbol()}, headers=UA, timeout=10).json()
    return {"price": float(j["lastPrice"]), "prev_close": float(j["openPrice"]),
            "high": float(j["highPrice"]), "low": float(j["lowPrice"]),
            "time": _fmt(int(j["closeTime"]))}


def _sp_okx() -> dict:
    j = requests.get(f"{OKX}/ticker", params={"instId": config.meta()["okx"]}, headers=UA, timeout=10).json()
    d = (j.get("data") or [{}])[0]
    return {"price": float(d["last"]), "prev_close": float(d["open24h"]),
            "high": float(d["high24h"]), "low": float(d["low24h"]), "time": _fmt(int(d["ts"]))}


def _sp_htx() -> dict:
    j = requests.get(f"{HTX}/market/detail/merged", params={"symbol": config.meta()["htx"]}, headers=UA, timeout=10).json()
    t = j["tick"]
    return {"price": float(t["close"]), "prev_close": float(t["open"]),
            "high": float(t["high"]), "low": float(t["low"]), "time": _fmt(int(j["ts"]))}


def _sp_coinbase() -> dict:
    j = requests.get(f"{COINBASE}/products/{config.meta()['coinbase']}/ticker", headers=UA, timeout=10).json()
    return {"price": float(j["price"]), "prev_close": None, "high": None, "low": None, "time": ""}


def _sp_yahoo() -> dict:
    j = requests.get(_yahoo_url(), params={"interval": "1d", "range": "5d"}, headers=UA, timeout=15).json()
    meta = j["chart"]["result"][0]["meta"]
    return {"price": float(meta["regularMarketPrice"]), "prev_close": float(meta.get("chartPreviousClose") or 0) or None,
            "high": float(meta.get("regularMarketDayHigh") or 0) or None,
            "low": float(meta.get("regularMarketDayLow") or 0) or None,
            "time": _fmt(int(meta["regularMarketTime"]) * 1000)}


PRICE_SOURCES = (
    ("币安", _sp_binance),
    ("OKX", _sp_okx),
    ("火币", _sp_htx),
    ("Coinbase", _sp_coinbase),
    ("Yahoo", _sp_yahoo),
)


def quote() -> dict:
    """现价 + 昨收 + 24h 高低 + 基差，附带命中源与镜像明细。"""
    d = daily()
    spot, src, errors = first_ok(PRICE_SOURCES, seconds=12)
    gc_price = float(d["close"].iloc[-1])
    if spot:
        price = spot["price"]
        basis = price - gc_price
        prev_close = spot.get("prev_close") or (float(d["close"].iloc[-2]) + basis if len(d) > 1 else price)
        high = spot.get("high") or float(d["high"].iloc[-1]) + basis
        low = spot.get("low") or float(d["low"].iloc[-1]) + basis
        when = spot.get("time") or dt.datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    else:
        price = gc_price
        basis = 0.0
        prev_close = float(d["close"].iloc[-2]) if len(d) > 1 else price
        high, low = float(d["high"].iloc[-1]), float(d["low"].iloc[-1])
        when = dt.datetime.fromtimestamp(d["ts"].iloc[-1]).strftime("%Y-%m-%d %H:%M:%S")
    return {
        "price": round(price, 2),
        "prev_close": round(prev_close, 2),
        "high": round(high, 2),
        "low": round(low, 2),
        "basis": round(basis, 2),
        "gc_price": round(gc_price, 2),
        "time": when,
        "source": f"{src or 'K线兜底'}({LAST_KLINE_SOURCE})",
        "mirror_errors": errors,
    }


# ---------------------------------------------------------------- 跨资产

CROSS = {
    "美元指数": "DX-Y.NYB",
    "纳指": "^IXIC",
    "标普500": "^GSPC",
    "美债10Y": "^TNX",
    "黄金": "GC=F",
    "VIX": "^VIX",
}

# 交易品种的对照资产（交易 ETH 看 BTC，交易 BTC 看 ETH）
PEER = {"BTCUSDT": ("以太坊", "ETH-USD"), "ETHUSDT": ("比特币", "BTC-USD")}


def cross_assets(ttl: int = 180) -> dict:
    """跨资产涨跌（美元/利率/风险偏好 + 对手币），失败退回过期缓存。"""
    items = dict(CROSS)
    peer = PEER.get(config.symbol())
    if peer:
        items[peer[0]] = peer[1]
    cache_file = config.ROOT / "cache" / f"cross_{config.symbol()}.json"
    cache_file.parent.mkdir(parents=True, exist_ok=True)
    stale = None
    if cache_file.exists():
        try:
            stale = json.loads(cache_file.read_text(encoding="utf-8"))
        except Exception:
            stale = None
        if stale and time.time() - cache_file.stat().st_mtime < ttl:
            return stale

    out = {}
    for name, sym in items.items():
        try:
            r = requests.get(f"https://query1.finance.yahoo.com/v8/finance/chart/{sym}",
                             params={"interval": "1d", "range": "1mo"}, headers=UA, timeout=10)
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
            cache_file.write_text(json.dumps(out, ensure_ascii=False), encoding="utf-8")
        except Exception:
            pass
        return out
    return stale or {}