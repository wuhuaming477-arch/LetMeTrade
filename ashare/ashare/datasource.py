# -*- coding: utf-8 -*-
"""行情数据源封装（公开只读接口）。

数据链路：
- 腾讯行情 qt.gtimg.cn        实时快照（价格/涨跌/换手/PE/PB/涨跌停价/量比）
- 新浪行情 hq.sinajs.cn       实时快照备用
- akshare stock_zh_a_daily    个股日线（新浪，前复权）
- akshare stock_zh_index_daily 指数日线（新浪）
- akshare stock_zh_a_minute   30/60 分钟线（新浪）

东方财富 push2 系列接口在部分网络环境会被拒绝，因此不作为主数据源；
所有接口均为公开行情，不涉及任何账户与交易能力。
"""

from __future__ import annotations

import datetime as dt

import akshare as ak
import pandas as pd
import requests

from . import cache, config

INDEX_PREFIX_RULES = (
    ("sh", "000"),  # sh000001 上证指数、sh000300 沪深300
    ("sz", "399"),  # sz399001 深证成指、sz399006 创业板指
)


class DataUnavailable(RuntimeError):
    """数据源不可用（网络/接口变更），调用方应标注“不可用”。"""


def market_of(symbol: str) -> tuple[str, str, str]:
    """返回 (市场前缀, 6位代码, 类型 stock|index)。"""
    s = str(symbol).strip().lower().replace(".", "")
    if s.startswith(("sh", "sz", "bj")):
        prefix, code = s[:2], s[2:]
    else:
        code = s
        if not code.isdigit() or len(code) != 6:
            raise ValueError(f"无法识别的代码: {symbol}")
        if code[0] in "69" or code[0] == "5":
            prefix = "sh"
        elif code[0] in "03" or code[0] == "1":
            prefix = "sz"
        else:
            prefix = "bj"
    kind = "index" if any(prefix == p and code.startswith(c) for p, c in INDEX_PREFIX_RULES) else "stock"
    if kind == "stock":
        if prefix == "sh" and code[:2] in ("51", "56", "58"):
            kind = "etf"
        elif prefix == "sz" and code[:2] in ("15", "16", "18"):
            kind = "etf"
    return prefix, code, kind


def full_symbol(symbol: str) -> str:
    prefix, code, _ = market_of(symbol)
    return f"{prefix}{code}"


def display_code(symbol: str) -> str:
    _, code, _ = market_of(symbol)
    return code


# ---------------------------------------------------------------- 实时快照

def _f(x):
    try:
        v = float(x)
        return v
    except Exception:
        return None


def _tx_quotes(codes: list[str]) -> dict:
    url = "https://qt.gtimg.cn/q=" + ",".join(codes)
    r = requests.get(url, timeout=8)
    r.encoding = "gbk"
    out = {}
    for line in r.text.split(";"):
        if "v_" not in line or "=" not in line:
            continue
        key, val = line.split("=", 1)
        code = key.strip().replace("v_", "")
        p = val.strip().strip('"').split("~")
        if len(p) < 50:
            continue
        out[code] = {
            "symbol": code,
            "name": p[1],
            "price": _f(p[3]),
            "prev_close": _f(p[4]),
            "open": _f(p[5]),
            "pct_chg": _f(p[32]),
            "high": _f(p[33]),
            "low": _f(p[34]),
            "amount": (_f(p[37]) or 0) * 1e4,
            "turnover": _f(p[38]),
            "pe_ttm": _f(p[39]),
            "amplitude": _f(p[43]),
            "float_mktcap": (_f(p[44]) or 0) * 1e8,
            "mktcap": (_f(p[45]) or 0) * 1e8,
            "pb": _f(p[46]),
            "limit_up": _f(p[47]),
            "limit_down": _f(p[48]),
            "vol_ratio": _f(p[49]),
            "avg_price": _f(p[51]),
            "time": p[30],
            "source": "tencent",
        }
    return out


def _sina_quotes(codes: list[str]) -> dict:
    url = "https://hq.sinajs.cn/list=" + ",".join(codes)
    r = requests.get(url, headers={"Referer": "https://finance.sina.com.cn"}, timeout=8)
    r.encoding = "gbk"
    out = {}
    for line in r.text.split(";"):
        if "hq_str_" not in line or "=" not in line:
            continue
        key, val = line.split("=", 1)
        code = key.strip().replace("var hq_str_", "")
        p = val.strip().strip('"').split(",")
        if len(p) < 10:
            continue
        out[code] = {
            "symbol": code,
            "name": p[0],
            "open": _f(p[1]),
            "prev_close": _f(p[2]),
            "price": _f(p[3]),
            "high": _f(p[4]),
            "low": _f(p[5]),
            "time": f"{p[30]} {p[31]}" if len(p) > 31 else "",
            "source": "sina",
        }
    return out


def quotes(symbols: list[str]) -> dict:
    """批量实时快照，返回 {带前缀代码: 字段dict}。"""
    ttl = config.load()["cache_ttl"]["quote"]
    codes = [full_symbol(s) for s in symbols]
    cached = cache.load("quotes", ttl)
    if cached is not None:
        cached = {k: v for k, v in cached.items() if k in codes}
        if len(cached) == len(codes):
            return cached

    result = {}
    try:
        result.update(_tx_quotes(codes))
    except Exception:
        pass
    missing = [c for c in codes if c not in result]
    if missing:
        try:
            result.update(_sina_quotes(missing))
        except Exception:
            pass
    if not result:
        raise DataUnavailable("实时行情不可用：腾讯/新浪接口均无响应")
    cache.save("quotes", result)
    return result


def quote(symbol: str) -> dict:
    prefix, code, kind = market_of(symbol)
    try:
        return quotes([symbol])[f"{prefix}{code}"]
    except KeyError:
        raise DataUnavailable(f"{full_symbol(symbol)} 行情不可用")


def quote_stamp(q: dict) -> dt.datetime | None:
    """解析快照里的行情时间（腾讯 20261207150000 / 新浪 2026-12-07 15:00:00）。"""
    digits = "".join(ch for ch in str((q or {}).get("time") or "") if ch.isdigit())
    if len(digits) < 14:
        return None
    try:
        return dt.datetime.strptime(digits[:14], "%Y%m%d%H%M%S")
    except ValueError:
        return None


def is_live(q: dict, now: dt.datetime | None = None) -> bool:
    """报价是否为今天已开盘的数据；盘前接口返回的其实是上一交易日收盘价。"""
    stamp = quote_stamp(q)
    if stamp is None:
        return False
    now = now or dt.datetime.now()
    return stamp.date() == now.date() and stamp.time() >= dt.time(9, 30)


# ---------------------------------------------------------------- 历史K线

_COLS = ["date", "open", "high", "low", "close", "volume", "amount"]


def _clean(df: pd.DataFrame, extra: list[str] | None = None) -> pd.DataFrame:
    cols = _COLS + [c for c in (extra or []) if c in df.columns]
    df = df[[c for c in cols if c in df.columns]].copy()
    df["date"] = pd.to_datetime(df["date"]).dt.strftime("%Y-%m-%d")
    for c in ["open", "high", "low", "close", "volume", "amount"]:
        if c in df.columns:
            df[c] = pd.to_numeric(df[c], errors="coerce")
    df = df.dropna(subset=["close", "open", "high", "low"]).sort_values("date")
    if "volume" not in df.columns:
        df["volume"] = 0.0
    return df.reset_index(drop=True)


def daily(symbol: str, adjust: str = "qfq", years: int = 20) -> pd.DataFrame:
    """日线历史（个股前复权；指数不复权），长历史用于月线/年线指标。"""
    prefix, code, kind = market_of(symbol)
    fs = f"{prefix}{code}"
    ttl = config.load()["cache_ttl"]["daily"]
    key = f"daily_{fs}_{kind if kind != 'stock' else adjust}"
    cached = cache.load(key, ttl)
    if cached is not None:
        return cached

    today = dt.date.today().strftime("%Y%m%d")
    start = (dt.date.today() - dt.timedelta(days=365 * years)).strftime("%Y%m%d")
    try:
        if kind == "index":
            raw = ak.stock_zh_index_daily(symbol=fs)
        elif kind == "etf":
            raw = ak.fund_etf_hist_sina(symbol=fs)
        else:
            raw = ak.stock_zh_a_daily(symbol=fs, start_date=start, end_date=today, adjust=adjust)
    except Exception as e:
        raise DataUnavailable(f"{fs} 日线不可用: {e}") from e

    df = _clean(raw)
    if df.empty:
        raise DataUnavailable(f"{fs} 日线返回为空")
    cache.save(key, df)
    return df


def minute(symbol: str, period: str = "30") -> pd.DataFrame:
    """30/60 分钟线（新浪，默认返回最近约 240 个交易日）。"""
    prefix, code, kind = market_of(symbol)
    fs = f"{prefix}{code}"
    ttl = config.load()["cache_ttl"]["minute"]
    key = f"min{period}_{fs}"
    cached = cache.load(key, ttl)
    if cached is not None:
        return cached
    try:
        raw = ak.stock_zh_a_minute(symbol=fs, period=str(period), adjust="qfq")
    except Exception as e:
        raise DataUnavailable(f"{fs} {period}分钟线不可用: {e}") from e
    if raw is None or raw.empty:
        raise DataUnavailable(f"{fs} {period}分钟线返回为空")
    raw = raw.rename(columns={"day": "date"})
    df = _clean(raw)
    cache.save(key, df)
    return df


def resample(df: pd.DataFrame, rule: str) -> pd.DataFrame:
    """日线重采样为周线(W-FRI)/月线(ME)。"""
    if df is None or df.empty:
        return df
    d = df.copy()
    d.index = pd.to_datetime(d["date"])
    agg = {"open": "first", "high": "max", "low": "min", "close": "last", "volume": "sum"}
    if "amount" in d.columns:
        agg["amount"] = "sum"
    out = d.resample(rule).agg(agg).dropna(subset=["close"]).reset_index()
    out["date"] = out["date"].dt.strftime("%Y-%m-%d")
    return out.reset_index(drop=True)


# ---------------------------------------------------------------- 市场层面

def northbound() -> dict:
    """北向资金（沪股通+深股通）当日净买额，单位：亿元。"""
    try:
        df = ak.stock_hsgt_fund_flow_summary_em()
    except Exception:
        return {"available": False}
    try:
        rows = df[df["资金方向"] == "北向"]
        if rows.empty:
            return {"available": False}
        net = pd.to_numeric(rows["成交净买额"], errors="coerce").sum()
        if not net or abs(float(net)) < 1e-9:
            return {"available": False, "reason": "北向净买额已停止实时披露"}
        return {
            "available": True,
            "date": str(rows["交易日"].iloc[0]),
            "net_buy_yi": round(float(net), 2),
        }
    except Exception:
        return {"available": False}


def breadth() -> dict:
    """全市场涨跌家数（首次约 1~2 分钟，之后按 10 分钟缓存）。"""
    ttl = config.load()["cache_ttl"]["breadth"]
    cached = cache.load("spot_all", ttl)
    if cached is not None:
        df = cached
    else:
        try:
            df = ak.stock_zh_a_spot()
        except Exception as e:
            raise DataUnavailable(f"全市场快照不可用: {e}") from e
        if df is None or df.empty:
            raise DataUnavailable("全市场快照返回为空")
        cache.save("spot_all", df)

    pct = pd.to_numeric(df["涨跌幅"], errors="coerce").dropna()
    up = int((pct > 0).sum())
    down = int((pct < 0).sum())
    flat = int((pct == 0).sum())
    return {
        "available": True,
        "up": up,
        "down": down,
        "flat": flat,
        "limit_up": int((pct >= 9.8).sum()),
        "limit_down": int((pct <= -9.8).sum()),
        "median_pct": round(float(pct.median()), 2),
        "total": int(len(pct)),
    }