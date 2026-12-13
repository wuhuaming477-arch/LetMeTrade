# -*- coding: utf-8 -*-
"""合约与情绪数据：资金费率、持仓量、多空比、恐惧贪婪指数、BTC 主导率、宏观事件。

每个指标都有主源 + 备源；全部失败时退回过期缓存，绝不阻塞日报生成。
"""

from __future__ import annotations

import datetime as dt
import json
import time

import requests

from . import config
from .net import first_ok, limited

CACHE = config.ROOT / "cache"
UA = {"User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
                    "(KHTML, like Gecko) Chrome/142.0.0.0 Safari/537.36"}

FNG_CN = {"Extreme Fear": "极度恐惧", "Fear": "恐惧", "Neutral": "中性",
          "Greed": "贪婪", "Extreme Greed": "极度贪婪"}


def _cached(name: str, ttl: int, fn, timeout: float | None = None, empty=None):
    CACHE.mkdir(parents=True, exist_ok=True)
    p = CACHE / f"{name}.json"
    stale = None
    if p.exists():
        try:
            stale = json.loads(p.read_text(encoding="utf-8"))
        except Exception:
            stale = None
        if stale and time.time() - p.stat().st_mtime < ttl:
            return stale
    try:
        data = limited(fn, timeout) if timeout else fn()
    except Exception:
        data = None
    if data:
        try:
            p.write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")
        except Exception:
            pass
        return data
    return stale if stale else (empty if empty is not None else {})


# ---------------------------------------------------------------- 资金费率

def _fr_binance() -> dict:
    j = requests.get("https://fapi.binance.com/fapi/v1/premiumIndex",
                     params={"symbol": "BTCUSDT"}, headers=UA, timeout=10).json()
    return {"rate_pct": round(float(j["lastFundingRate"]) * 100, 4),
            "mark": round(float(j["markPrice"]), 2),
            "index": round(float(j["indexPrice"]), 2),
            "src": "币安合约"}


def _fr_okx() -> dict:
    j = requests.get("https://www.okx.com/api/v5/public/funding-rate",
                     params={"instId": "BTC-USDT-SWAP"}, headers=UA, timeout=10).json()
    d = (j.get("data") or [{}])[0]
    return {"rate_pct": round(float(d["fundingRate"]) * 100, 4), "mark": None, "index": None,
            "src": "OKX 合约"}


def funding_rate() -> dict:
    def fetch():
        v, src, _ = first_ok((("币安", _fr_binance), ("OKX", _fr_okx)), seconds=12)
        return v or {}

    return _cached("funding", 900, fetch, timeout=25, empty={})


# ---------------------------------------------------------------- 持仓量

def _oi_binance() -> dict:
    cur = requests.get("https://fapi.binance.com/fapi/v1/openInterest",
                       params={"symbol": "BTCUSDT"}, headers=UA, timeout=10).json()
    hist = requests.get("https://fapi.binance.com/futures/data/openInterestHist",
                        params={"symbol": "BTCUSDT", "period": "1d", "limit": "2"},
                        headers=UA, timeout=10).json()
    oi = float(cur["openInterest"])
    chg = None
    if isinstance(hist, list) and len(hist) >= 2:
        prev = float(hist[-2]["sumOpenInterest"])
        if prev:
            chg = round((oi / prev - 1) * 100, 2)
    return {"contracts": round(oi, 1), "chg_1d_pct": chg, "src": "币安合约"}


def _oi_okx() -> dict:
    j = requests.get("https://www.okx.com/api/v5/public/open-interest",
                     params={"instType": "SWAP", "instId": "BTC-USDT-SWAP"},
                     headers=UA, timeout=10).json()
    d = (j.get("data") or [{}])[0]
    return {"contracts": round(float(d.get("oiCcy") or 0), 1), "chg_1d_pct": None, "src": "OKX 合约"}


def open_interest() -> dict:
    def fetch():
        v, src, _ = first_ok((("币安", _oi_binance), ("OKX", _oi_okx)), seconds=15)
        return v or {}

    return _cached("oi", 900, fetch, timeout=30, empty={})


# ---------------------------------------------------------------- 多空账户比

def long_short() -> dict:
    def fetch():
        j = requests.get("https://fapi.binance.com/futures/data/globalLongShortAccountRatio",
                         params={"symbol": "BTCUSDT", "period": "1d", "limit": "2"},
                         headers=UA, timeout=10).json()
        if not isinstance(j, list) or not j:
            return {}
        last = j[-1]
        return {"long_pct": round(float(last["longAccount"]) * 100, 2),
                "short_pct": round(float(last["shortAccount"]) * 100, 2),
                "ratio": round(float(last["longShortRatio"]), 2), "src": "币安合约"}

    return _cached("longshort", 1800, fetch, timeout=20, empty={})


# ---------------------------------------------------------------- 恐惧贪婪

def fear_greed() -> dict:
    def fetch():
        j = requests.get("https://api.alternative.me/fng/", params={"limit": "2"},
                         headers=UA, timeout=20).json()
        rows = j.get("data") or []
        if not rows:
            return {}
        cur = rows[0]
        prev = rows[1] if len(rows) > 1 else None
        label = cur.get("value_classification", "")
        return {"value": int(cur["value"]), "label": label,
                "label_cn": FNG_CN.get(label, label),
                "chg": (int(cur["value"]) - int(prev["value"])) if prev else None,
                "src": "alternative.me"}

    return _cached("fng", 21600, fetch, timeout=30, empty={})


# ---------------------------------------------------------------- 主导率

def dominance() -> dict:
    def fetch():
        j = requests.get("https://api.coingecko.com/api/v3/global", headers=UA, timeout=25).json()
        d = j.get("data") or {}
        pct = (d.get("market_cap_percentage") or {}).get("btc")
        mcap = ((d.get("total_market_cap") or {}).get("usd")) or None
        if pct is None:
            return {}
        return {"btc_dominance": round(float(pct), 2),
                "total_mcap_bn": round(mcap / 1e9, 1) if mcap else None,
                "src": "CoinGecko"}

    return _cached("dominance", 21600, fetch, timeout=35, empty={})


# ---------------------------------------------------------------- 宏观日历

HIGH_KW = ["非农", "CPI", "PPI", "GDP", "利率决议", "FOMC", "鲍威尔", "零售", "PCE",
           "失业", "PMI", "ISM", "初请", "消费者信心", "耐用品", "贸易帐", "通胀", "加息", "降息"]


def events(days: int = 3) -> list[dict]:
    """未来财经事件（百度股市通日历）：美国数据对 BTC 同样有直接冲击。"""

    def fetch():
        h = {"user-agent": UA["User-Agent"]}
        s = requests.Session()
        s.headers.update(h)
        try:
            s.get("https://gushitong.baidu.com/calendar", timeout=15)
        except Exception:
            return []
        hh = {**h, "accept": "application/vnd.finance-web.v1+json",
              "origin": "https://gushitong.baidu.com", "referer": "https://gushitong.baidu.com/"}
        out = []
        for d in range(days + 1):
            day = dt.date.today() + dt.timedelta(days=d)
            p = {"start_date": day.isoformat(), "end_date": day.isoformat(), "pn": "0",
                 "rn": "100", "cate": "economic_data", "finClientType": "pc"}
            try:
                j = s.get("https://finance.pae.baidu.com/sapi/v1/financecalendar",
                          params=p, headers=hh, timeout=15).json()
                info = (j.get("Result") or {}).get("calendarInfo") or []
                for item in (info[0].get("list") or []) if info else []:
                    if item.get("region") not in ("美国", "欧元区", "中国", "日本"):
                        continue
                    out.append({
                        "date": item.get("date", ""), "time": item.get("time", ""),
                        "region": item.get("region", ""), "title": item.get("title", ""),
                        "star": item.get("star", ""), "forecast": item.get("indicateVal", ""),
                        "former": item.get("formerVal", ""),
                    })
            except Exception:
                continue
        for it in out:
            it["important"] = any(k in it["title"] for k in HIGH_KW)
        out.sort(key=lambda x: (not x["important"], x["date"], x["time"]))
        imp = [x for x in out if x["important"]]
        return (imp + [x for x in out if not x["important"]])[:30]

    return _cached("events", 1800, fetch, timeout=60, empty=[])


def hours_until(date_s: str, time_s: str) -> float | None:
    try:
        target = dt.datetime.strptime(f"{date_s} {time_s}", "%Y-%m-%d %H:%M")
        return round((target - dt.datetime.now()).total_seconds() / 3600, 1)
    except Exception:
        return None