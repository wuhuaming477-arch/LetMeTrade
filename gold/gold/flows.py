# -*- coding: utf-8 -*-
"""机构持仓、ETF 资金流、央行储备、财经日历（全部公开数据）。"""

from __future__ import annotations

import datetime as dt
import json
import re
import threading
import time

import requests

from . import config

CACHE = config.ROOT / "cache"
UA = {"User-Agent": "Mozilla/5.0"}

# 金十 ETF 报表（akshare macro_cons_gold 的底层接口），支持 max_date 向前翻页
JIN10_URL = "https://datacenter-api.jin10.com/reports/list_v2"
JIN10_HEAD = {
    "user-agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
                  "(KHTML, like Gecko) Chrome/107.0.0.0 Safari/537.36",
    "x-app-id": "rU6QIu7JHe2gOUeR",
    "x-csrf-token": "x-csrf-token",
    "x-version": "1.0.0",
}


def _limited(fn, seconds: float):
    """守护线程内执行，超时返回 None：部分上游库（akshare）内部请求没有超时，会长期挂住。"""
    box: dict = {}

    def run():
        try:
            box["v"] = fn()
        except Exception as e:  # 交给调用方按“取不到数据”处理
            box["e"] = e

    th = threading.Thread(target=run, daemon=True)
    th.start()
    th.join(seconds)
    if th.is_alive():
        return None
    if "e" in box:
        raise box["e"]
    return box.get("v")


def _cached(name: str, ttl: int, fn, timeout: float | None = None, empty=None):
    """带 TTL 的缓存；取数失败或超时时退回过期缓存（宁可展示旧数据，也不要卡住整个日报）。"""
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
        data = _limited(fn, timeout) if timeout else fn()
    except Exception:
        data = None
    if data:
        try:
            p.write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")
        except Exception:
            pass
        return data
    return stale if stale else (empty if empty is not None else {})


def cftc_gold() -> dict:
    """CFTC 黄金期货持仓（周频，CFTC 官网旧版报表，无需密钥）。"""

    def fetch():
        r = requests.get("https://www.cftc.gov/dea/futures/deacmxsf.htm", headers=UA, timeout=25)
        t = r.text
        i = t.find("GOLD - COMMODITY EXCHANGE INC.")
        if i < 0:
            return {}
        seg = t[i : i + 2500]
        date_m = re.search(r"POSITIONS AS OF\s+([\d/]+)", seg)
        oi_m = re.search(r"OPEN INTEREST:\s*([\d,]+)", seg)
        lines = seg.splitlines()
        vals = None
        for idx, line in enumerate(lines):
            if "COMMITMENTS" in line:
                for l2 in lines[idx + 1 : idx + 4]:
                    nums = re.findall(r"-?\d[\d,]*", l2)
                    if len(nums) >= 9:
                        vals = [int(x.replace(",", "")) for x in nums[:9]]
                        break
            if vals:
                break
        chg = None
        for idx, line in enumerate(lines):
            if "CHANGES FROM" in line:
                for l2 in lines[idx + 1 : idx + 4]:
                    nums = re.findall(r"-?\d[\d,]*", l2)
                    if len(nums) >= 9:
                        chg = [int(x.replace(",", "")) for x in nums[:9]]
                        break
            if chg:
                break
        if not vals:
            return {}
        return {
            "date": date_m.group(1) if date_m else "",
            "open_interest": int(oi_m.group(1).replace(",", "")) if oi_m else None,
            "nc_long": vals[0], "nc_short": vals[1], "nc_spreads": vals[2],
            "nc_net": vals[0] - vals[1],
            "nc_net_chg": (chg[0] - chg[1]) if chg else None,
            "comm_long": vals[3], "comm_short": vals[4],
        }

    return _cached("cftc", 21600, fetch)


def _jin10_etf_rows(pages: int = 2) -> list:
    """只向前翻 pages 页（每页 20 条，足够覆盖 25 个交易日）。

    akshare 的 macro_cons_gold 会从 2004 年逐页翻到现在（约 280 次请求），
    单页就要数秒，整体等于卡死；这里直接打同一个接口，只取最近的部分。
    """
    rows: list = []
    max_date = ""
    for _ in range(pages):
        r = requests.get(
            JIN10_URL,
            params={"category": "etf", "attr_id": "1", "max_date": max_date,
                    "_": str(int(time.time() * 1000))},
            headers=JIN10_HEAD, timeout=10,
        )
        r.raise_for_status()
        vals = ((r.json().get("data") or {}).get("values")) or []
        if not vals:
            break
        rows.extend(vals)
        prev_day = dt.datetime.strptime(str(vals[-1][0]), "%Y-%m-%d") - dt.timedelta(days=1)
        max_date = prev_day.date().isoformat()
    return rows


def etf_holdings() -> dict:
    """全球黄金 ETF 总库存（吨）与日增减。直连金十限页取数，失败退回过期缓存。"""

    def fetch():
        rows = sorted(_jin10_etf_rows(), key=lambda x: str(x[0]))[-25:]
        if len(rows) < 7:
            return {}
        last = rows[-1]
        return {
            "date": str(last[0]),
            "tonnes": round(float(last[1]), 2),
            "chg_1d": round(float(last[2]), 2),
            "chg_5d": round(float(last[1]) - float(rows[-6][1]), 2),
            "chg_20d": round(float(last[1]) - float(rows[0][1]), 2),
            "value_usd_bn": round(float(last[3]) / 1e8, 1),
        }

    return _cached("etf", 3600, fetch, timeout=40, empty={})


def cb_gold_reserve() -> dict:
    """中国央行黄金储备（月度，万盎司）。akshare 无超时，这里限时并退回过期缓存。"""

    def fetch():
        import akshare as ak

        df = ak.macro_china_foreign_exchange_gold().tail(3)
        last, prev = df.iloc[-1], df.iloc[-2]
        return {
            "month": str(last["统计时间"]),
            "value": float(last["黄金储备"]),
            "chg_mom": round(float(last["黄金储备"]) - float(prev["黄金储备"]), 2),
        }

    return _cached("cb_gold", 86400, fetch, timeout=20, empty={})


HIGH_KW = ["非农", "CPI", "PPI", "GDP", "利率决议", "FOMC", "鲍威尔", "零售", "PCE",
           "失业", "PMI", "ISM", "初请", "消费者信心", "耐用品", "贸易帐", "通胀", "加息", "降息"]


def events(days: int = 3) -> list[dict]:
    """未来财经事件（百度股市通日历，取美国/欧元区/中国/日本）。"""

    def fetch():
        h = {
            "user-agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
                          "(KHTML, like Gecko) Chrome/142.0.0.0 Safari/537.36"
        }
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
                        "date": item.get("date", ""),
                        "time": item.get("time", ""),
                        "region": item.get("region", ""),
                        "title": item.get("title", ""),
                        "star": item.get("star", ""),
                        "forecast": item.get("indicateVal", ""),
                        "former": item.get("formerVal", ""),
                    })
            except Exception:
                continue
        for it in out:
            it["important"] = any(k in it["title"] for k in HIGH_KW)
        out.sort(key=lambda x: (not x["important"], x["date"], x["time"]))
        important = [x for x in out if x["important"]]
        return (important + [x for x in out if not x["important"]])[:30]

    return _cached("events", 1800, fetch, timeout=60, empty=[])


def hours_until(date_s: str, time_s: str) -> float | None:
    try:
        target = dt.datetime.strptime(f"{date_s} {time_s}", "%Y-%m-%d %H:%M")
        return round((target - dt.datetime.now()).total_seconds() / 3600, 1)
    except Exception:
        return None