# -*- coding: utf-8 -*-
"""宏观 / 跨资产 / 资金宽度快照：全部公开只读接口，失败不中断流水线。

数据源
  中国宏观   akshare.macro_china_cpi / ppi / pmi / money_supply / shrzgm / lpr
  利率       akshare.bond_zh_us_rate（中美国债收益率），备用 bond_china_yield
  汇率       腾讯 whUSDCNY（在岸美元人民币），备用 akshare.currency_boc_sina（央行中间价）
  跨资产     新浪 gb_$inx / gb_$ixic / rt_hkHSI / hf_CHA50CFD / hf_GC / hf_CL
  市场宽度   腾讯指数快照（沪深成交额）+ datasource.breadth（涨跌/涨跌停家数）
  资金       同花顺行业资金流（news.sector_flow）
  估值/杠杆  akshare.stock_index_pe_lg（沪深300 PE）、stock_margin_sse（沪市两融）

统一结构：每一项都是 {"available": bool, "as_of": str, "source": str, "reason": str, ...}
取不到就 available=False 并写明原因，绝不填 0 或编造数值。
所有子项带本地文件缓存（10~30 分钟），单接口失败只影响该项。
"""

from __future__ import annotations

import datetime as dt
import time

import pandas as pd
import requests

from . import cache, config, datasource, news

CACHE_TTL = 1800   # 宏观月度数据/利率/估值：30 分钟
FAST_TTL = 900     # 汇率/跨资产/成交额：15 分钟


def _unavailable(reason: str, source: str = "") -> dict:
    return {"available": False, "as_of": "", "source": source, "reason": reason}


def _cached(key: str, ttl: int, fn):
    """本地文件缓存；缓存损坏或写入失败都不影响调用方。"""
    path = cache.CACHE_DIR / f"macro_{key}.pkl"
    try:
        if path.exists() and time.time() - path.stat().st_mtime <= ttl:
            return pd.read_pickle(path)
    except Exception:
        pass
    val = fn()
    try:
        cache.CACHE_DIR.mkdir(parents=True, exist_ok=True)
        pd.to_pickle(val, path)
    except Exception:
        pass
    return val


def _f(x):
    try:
        v = float(x)
        return None if pd.isna(v) else v
    except Exception:
        return None


def _r(v, n: int = 2):
    return None if v is None else round(float(v), n)


def _fmt_ts(s) -> str:
    """把 20261204161427 / 20261204 这类紧凑时间转成可读形式，无法识别则原样返回。"""
    s = str(s or "").strip()
    if len(s) == 14 and s.isdigit():
        return f"{s[0:4]}-{s[4:6]}-{s[6:8]} {s[8:10]}:{s[10:12]}"
    if len(s) == 8 and s.isdigit():
        return f"{s[0:4]}-{s[4:6]}-{s[6:8]}"
    return s


# ---------------------------------------------------------------- 中国宏观

def _cpi() -> dict:
    import akshare as ak

    df = ak.macro_china_cpi()
    rows = []
    for _, r in df.head(2).iloc[::-1].iterrows():
        rows.append({
            "period": str(r["月份"]),
            "yoy": _f(r["全国-同比增长"]),
            "mom": _f(r["全国-环比增长"]),
            "index": _f(r["全国-当月"]),
        })
    return {
        "available": bool(rows), "as_of": rows[-1]["period"] if rows else "",
        "source": "akshare.macro_china_cpi（统计月份，接口不提供发布日）", "rows": rows,
    }


def _ppi() -> dict:
    import akshare as ak

    df = ak.macro_china_ppi()
    rows = []
    for _, r in df.head(2).iloc[::-1].iterrows():
        rows.append({"period": str(r["月份"]), "yoy": _f(r["当月同比增长"]), "index": _f(r["当月"])})
    return {
        "available": bool(rows), "as_of": rows[-1]["period"] if rows else "",
        "source": "akshare.macro_china_ppi（统计月份，接口不提供发布日）", "rows": rows,
    }


def _pmi() -> dict:
    import akshare as ak

    df = ak.macro_china_pmi()
    rows = []
    for _, r in df.head(2).iloc[::-1].iterrows():
        rows.append({
            "period": str(r["月份"]),
            "mfg": _f(r["制造业-指数"]),
            "non_mfg": _f(r["非制造业-指数"]),
        })
    return {
        "available": bool(rows), "as_of": rows[-1]["period"] if rows else "",
        "source": "akshare.macro_china_pmi（统计月份，接口不提供发布日）", "rows": rows,
    }


def _m2() -> dict:
    import akshare as ak

    df = ak.macro_china_money_supply()
    cols = df.columns
    yoy = [c for c in cols if "M2" in c and "同比" in c][0]
    mom = [c for c in cols if "M2" in c and "环比" in c][0]
    val = [c for c in cols if "M2" in c and "数量" in c][0]
    rows = []
    for _, r in df.head(2).iloc[::-1].iterrows():
        rows.append({
            "period": str(r["月份"]), "yoy": _f(r[yoy]), "mom": _f(r[mom]), "stock_yi": _f(r[val]),
        })
    return {
        "available": bool(rows), "as_of": rows[-1]["period"] if rows else "",
        "source": "akshare.macro_china_money_supply（统计月份，接口不提供发布日）", "rows": rows,
    }


def _shrzgm() -> dict:
    """社会融资规模增量（亿元），接口按月份升序返回。"""
    import akshare as ak

    df = ak.macro_china_shrzgm()
    rows = []
    for _, r in df.tail(2).iterrows():
        period = str(r["月份"])
        label = f"{period[:4]}年{period[4:6]}月" if len(period) == 6 and period.isdigit() else period
        rows.append({"period": label, "amount_yi": _f(r["社会融资规模增量"]),
                     "rmb_loan_yi": _f(r.get("其中-人民币贷款"))})
    return {
        "available": bool(rows), "as_of": rows[-1]["period"] if rows else "",
        "source": "akshare.macro_china_shrzgm（月度增量，统计月份）", "rows": rows,
    }


def _lpr() -> dict:
    import akshare as ak

    df = ak.macro_china_lpr()
    rows = []
    for _, r in df.tail(2).iterrows():
        rows.append({"date": str(r["TRADE_DATE"])[:10], "lpr1y": _f(r["LPR1Y"]), "lpr5y": _f(r["LPR5Y"])})
    return {
        "available": bool(rows), "as_of": rows[-1]["date"] if rows else "",
        "source": "akshare.macro_china_lpr（每月 20 日报价日）", "rows": rows,
    }


# ---------------------------------------------------------------- 利率与汇率

def _bond() -> dict:
    """10 年期国债收益率（中国）+ 近 5 日变化；顺带给出美债 10 年。"""
    import akshare as ak

    df = ak.bond_zh_us_rate()
    col = "中国国债收益率10年"
    sub = df[["日期", col, "美国国债收益率10年"]].copy()
    sub[col] = pd.to_numeric(sub[col], errors="coerce")
    sub = sub.dropna(subset=[col])
    if sub.empty:
        return _unavailable("bond_zh_us_rate 无有效中国 10 年期数据", "akshare.bond_zh_us_rate")
    last = sub.iloc[-1]
    chg5 = None
    if len(sub) >= 6:
        chg5 = _r(float(last[col]) - float(sub.iloc[-6][col]), 4)
    us = _f(last["美国国债收益率10年"])
    return {
        "available": True, "as_of": str(last["日期"])[:10],
        "source": "akshare.bond_zh_us_rate",
        "cn10y": _r(last[col], 4), "cn10y_chg5d": chg5, "us10y": _r(us, 4),
    }


def _usdcny() -> dict:
    """在岸美元人民币：腾讯 whUSDCNY，失败退回中行/央行中间价（口径不同，会标注）。"""
    try:
        r = requests.get("https://qt.gtimg.cn/q=whUSDCNY", timeout=8)
        r.encoding = "gbk"
        body = r.text.split("=", 1)[1].strip().strip(";").strip('"')
        p = body.split("~")
        price, prev = _f(p[3]), _f(p[6])
        if price:
            return {
                "available": True, "as_of": f"{p[5][:4]}-{p[5][4:6]}-{p[5][6:8]} {p[5][8:10]}:{p[5][10:12]}",
                "source": "腾讯 whUSDCNY（在岸即期）",
                "pair": "USDCNY", "price": _r(price, 4),
                "pct": _r(_f(p[13]), 2), "chg": _r(_f(p[12]), 4), "prev": _r(prev, 4),
            }
    except Exception:
        pass
    try:
        import akshare as ak

        today = dt.date.today()
        df = ak.currency_boc_sina(
            symbol="美元",
            start_date=(today - dt.timedelta(days=20)).strftime("%Y%m%d"),
            end_date=today.strftime("%Y%m%d"),
        )
        df = df.dropna(subset=["央行中间价"])
        if df.empty:
            return _unavailable("腾讯 whUSDCNY 与 currency_boc_sina 均无数据")
        last = df.iloc[-1]
        return {
            "available": True, "as_of": str(last["日期"])[:10],
            "source": "akshare.currency_boc_sina（央行中间价，非在岸即期）",
            "pair": "USDCNY", "price": _r(float(last["央行中间价"]) / 100, 4),
            "note": "中间价口径，仅作参考",
        }
    except Exception as e:
        return _unavailable(f"美元人民币不可用：{e}")


def _dxy() -> dict:
    return _unavailable(
        "美元指数无公开可用接口：新浪 hf_DINIW/hf_DX、腾讯 usDINIW、百度外汇榜均返回空",
        "sina/tencent/baidu",
    )


# ---------------------------------------------------------------- 海外风险资产

_SINA_MAP = {
    "gb_$inx": "标普500",
    "gb_$ixic": "纳斯达克",
    "rt_hkHSI": "恒生指数",
    "hf_CHA50CFD": "富时中国A50期货",
    "hf_GC": "COMEX黄金",
    "hf_CL": "WTI原油",
}


def _parse_sina_line(code: str, raw: str) -> dict | None:
    p = raw.split(",")
    if code.startswith("gb_"):
        if len(p) < 5:
            return None
        return {"price": _f(p[1]), "pct": _f(p[2]), "change": _f(p[4]), "as_of": p[3]}
    if code.startswith("rt_hk"):
        if len(p) < 19:
            return None
        price, prev = _f(p[6]), _f(p[3])
        chg = _f(p[7])
        pct = _f(p[8])
        if pct is None and price and prev:
            pct = (price / prev - 1) * 100
        return {"price": price, "pct": pct, "change": chg, "as_of": f"{p[17]} {p[18]}".strip()}
    if code.startswith("hf_"):
        if len(p) < 13:
            return None
        price, prev = _f(p[0]), _f(p[7])
        pct = (price / prev - 1) * 100 if price and prev else None
        return {"price": price, "pct": pct, "change": (price - prev) if (price and prev) else None,
                "as_of": f"{p[12]} {p[6]}"}
    return None


def _cross_asset() -> dict:
    try:
        r = requests.get("https://hq.sinajs.cn/list=" + ",".join(_SINA_MAP),
                         headers={"Referer": "https://finance.sina.com.cn"}, timeout=10)
        r.encoding = "gbk"
        parsed = {}
        for line in r.text.split(";"):
            if "hq_str_" not in line or "=" not in line:
                continue
            key, val = line.split("=", 1)
            code = key.split("hq_str_")[-1].strip()
            if code not in _SINA_MAP:
                continue
            body = val.strip().strip('"')
            if not body:
                continue
            item = _parse_sina_line(code, body)
            if item and item.get("price"):
                parsed[code] = item
    except Exception as e:
        return {"available": False, "reason": f"新浪海外行情不可用：{e}", "items": []}
    items = []
    for code, label in _SINA_MAP.items():
        it = parsed.get(code)
        if it:
            items.append({"name": label, "price": _r(it["price"], 2), "pct": _r(it["pct"], 2),
                          "change": _r(it.get("change"), 2), "as_of": it.get("as_of")})
    missing = [label for code, label in _SINA_MAP.items() if code not in parsed]
    return {"available": bool(items), "items": items,
            "reason": ("" if not missing else "未取到：" + "、".join(missing)),
            "as_of": dt.datetime.now().strftime("%Y-%m-%d %H:%M"), "source": "新浪 gb_/hf_/rt_hk 行情"}


# ---------------------------------------------------------------- 宽度 / 资金

def _liquidity() -> dict:
    """沪深两市成交额（元→亿元）+ 涨跌家数/涨跌停家数。"""
    out = {"available": False}
    try:
        qs = datasource.quotes(["sh000001", "sz399001"])
        amt = 0.0
        got = 0
        for code in ("sh000001", "sz399001"):
            q = qs.get(code) or {}
            if q.get("amount"):
                amt += float(q["amount"])
                got += 1
        if got and amt > 0:
            out["available"] = True
            out["amount_yi"] = round(amt / 1e8, 2)
            out["amount_as_of"] = _fmt_ts((qs.get("sh000001") or {}).get("time") or "")
            out["source"] = "腾讯指数快照（上证+深证成指成交额合计）"
    except Exception as e:
        out["reason"] = f"成交额不可用：{e}"
    try:
        b = datasource.breadth()
        if b.get("available"):
            out.update({
                "up": b.get("up"), "down": b.get("down"), "flat": b.get("flat"),
                "limit_up": b.get("limit_up"), "limit_down": b.get("limit_down"),
                "median_pct": b.get("median_pct"), "total": b.get("total"),
                "breadth_as_of": dt.datetime.now().strftime("%H:%M"),
            })
            out["available"] = True
        else:
            out["breadth_reason"] = "全市场快照不可用，涨跌家数缺失"
    except Exception as e:
        out["breadth_reason"] = f"涨跌家数不可用：{e}"
    return out


def _industry_flow(top: int = 5) -> dict:
    """行业主力资金流；akshare 偶发列数变动，失败重试一次。"""
    last = "行业资金流不可用"
    for _ in range(2):
        try:
            f = news.sector_flow(top=top)
            if f.get("available"):
                return {"available": True, "inflow": f.get("inflow") or [], "outflow": f.get("outflow") or [],
                        "as_of": dt.datetime.now().strftime("%H:%M"),
                        "source": "akshare.stock_fund_flow_industry"}
            last = f.get("error") or "行业资金流不可用"
        except Exception as e:
            last = str(e)
    return {"available": False, "reason": f"{last}（已重试 1 次）", "inflow": [], "outflow": []}


def _valuation() -> dict:
    """沪深300 滚动 PE + 历史分位；沪市两融余额（深市接口不可用）。"""
    out = {}
    try:
        import akshare as ak

        df = ak.stock_index_pe_lg(symbol="沪深300")
        hist = pd.to_numeric(df["滚动市盈率"], errors="coerce").dropna()
        if hist.empty:
            out["hs300_pe"] = _unavailable("stock_index_pe_lg 返回空", "akshare.stock_index_pe_lg")
        else:
            latest = float(hist.iloc[-1])
            pct = float((hist <= latest).mean() * 100)
            out["hs300_pe"] = {
                "available": True, "as_of": str(df.iloc[-1]["日期"])[:10],
                "source": "akshare.stock_index_pe_lg(沪深300)",
                "pe": round(latest, 2), "pct_rank": round(pct, 1), "sample_n": int(len(hist)),
            }
    except Exception as e:
        out["hs300_pe"] = _unavailable(f"沪深300 PE 不可用：{e}")
    try:
        import akshare as ak

        end = dt.date.today()
        df = ak.stock_margin_sse(start_date=(end - dt.timedelta(days=30)).strftime("%Y%m%d"),
                                 end_date=end.strftime("%Y%m%d"))
        if df is None or df.empty:
            raise RuntimeError("返回为空")
        last = df.iloc[0]
        out["margin"] = {
            "available": True, "as_of": _fmt_ts(last["信用交易日期"]),
            "source": "akshare.stock_margin_sse（仅上交所，深市接口不可用）",
            "sh_balance_yi": round(float(last["融资融券余额"]) / 1e8, 2),
            "sh_fin_balance_yi": round(float(last["融资余额"]) / 1e8, 2),
            "scope": "沪市",
        }
    except Exception as e:
        out["margin"] = _unavailable(f"两融余额不可用：{e}")
    try:
        import akshare as ak

        df = ak.stock_a_ttm_lyr().dropna(subset=["middlePETTM"])
        last = df.iloc[-1]

        def _q10(col):
            v = pd.to_numeric(last.get(col), errors="coerce")
            return None if pd.isna(v) else round(float(v) * 100, 1)

        out["all_a_pe"] = {
            "available": True, "as_of": str(last["date"])[:10],
            "source": "akshare.stock_a_ttm_lyr（全A）",
            "pe_median": round(float(last["middlePETTM"]), 2),
            "pe_weighted": _f(last.get("averagePETTM")),
            "pct_10y_median": _q10("quantileInRecent10YearsMiddlePeTtm"),
            "pct_all_median": _q10("quantileInAllHistoryMiddlePeTtm"),
            "sample_n": int(len(df)),
        }
    except Exception as e:
        out["all_a_pe"] = _unavailable(f"全A PE 不可用：{e}")

    boards = {}
    for name in ("上证", "深证", "创业板", "科创板"):
        try:
            import akshare as ak

            df = ak.stock_market_pe_lg(symbol=name)
            col = "平均市盈率" if "平均市盈率" in df.columns else "市盈率"
            hist = pd.to_numeric(df[col], errors="coerce").dropna()
            if hist.empty:
                raise RuntimeError("返回空")
            latest = float(hist.iloc[-1])
            boards[name] = {
                "available": True, "pe": round(latest, 2),
                "pct_rank": round(float((hist <= latest).mean() * 100), 1),
                "as_of": str(df.iloc[-1]["日期"])[:10], "sample_n": int(len(hist)),
            }
        except Exception as e:
            boards[name] = _unavailable(f"{name} PE 不可用：{e}")
    out["boards"] = boards
    return out


# ---------------------------------------------------------------- 汇总

def _safe(key: str, ttl: int, fn) -> dict:
    try:
        return _cached(key, ttl, fn)
    except Exception as e:
        return _unavailable(f"{type(e).__name__}: {e}", key)


def macro_snapshot() -> dict:
    """一次性汇总全部宏观/跨资产维度，任何子项失败只返回 available=False。"""
    china = {
        "cpi": _safe("cpi", CACHE_TTL, _cpi),
        "ppi": _safe("ppi", CACHE_TTL, _ppi),
        "pmi": _safe("pmi", CACHE_TTL, _pmi),
        "m2": _safe("m2", CACHE_TTL, _m2),
        "shrzgm": _safe("shrzgm", CACHE_TTL, _shrzgm),
        "lpr": _safe("lpr", CACHE_TTL, _lpr),
    }
    rates = {
        "cn10y": _safe("bond", CACHE_TTL, _bond),
        "usdcny": _safe("usdcny", FAST_TTL, _usdcny),
        "dxy": _safe("dxy", FAST_TTL, _dxy),
    }
    return {
        "as_of": dt.datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
        "china": china,
        "rates": rates,
        "cross_asset": _safe("cross_asset", FAST_TTL, _cross_asset),
        "liquidity": _safe("liquidity", FAST_TTL, _liquidity),
        "fund_flow": _safe("fund_flow", FAST_TTL, _industry_flow),
        "valuation": _safe("valuation", CACHE_TTL, _valuation),
    }


# ---------------------------------------------------------------- 提示词渲染

def _fmt_pct(v, digits: int = 2) -> str:
    return "不可用" if v is None else f"{float(v):+.{digits}f}%"


def to_prompt_lines(m: dict) -> list[str]:
    """把宏观快照渲染成表格化纯文本，供提示词使用。不可用项明确写「不可用」。"""
    L: list[str] = []

    c = (m.get("china") or {})
    L += ["## 中国宏观（逐项标注统计月份 / 报价日）"]
    cpi = c.get("cpi") or {}
    if cpi.get("available"):
        L.append("- CPI：" + "；".join(
            f"{r['period']} 同比{_fmt_pct(r['yoy'])} 环比{_fmt_pct(r['mom'])}" for r in cpi["rows"]))
    else:
        L.append(f"- CPI：不可用（{cpi.get('reason', '未知')}）")
    ppi = c.get("ppi") or {}
    if ppi.get("available"):
        L.append("- PPI：" + "；".join(
            f"{r['period']} 同比{_fmt_pct(r['yoy'])}" for r in ppi["rows"]))
    else:
        L.append(f"- PPI：不可用（{ppi.get('reason', '未知')}）")
    pmi = c.get("pmi") or {}
    if pmi.get("available"):
        L.append("- PMI：" + "；".join(
            f"{r['period']} 制造业{r['mfg']} 非制造业{r['non_mfg']}" for r in pmi["rows"]))
    else:
        L.append(f"- PMI：不可用（{pmi.get('reason', '未知')}）")
    m2 = c.get("m2") or {}
    if m2.get("available"):
        L.append("- M2：" + "；".join(
            f"{r['period']} 同比{_fmt_pct(r['yoy'])} 环比{_fmt_pct(r['mom'])} 余额{r['stock_yi']}亿"
            for r in m2["rows"]))
    else:
        L.append(f"- M2：不可用（{m2.get('reason', '未知')}）")
    srf = c.get("shrzgm") or {}
    if srf.get("available"):
        L.append("- 社融增量：" + "；".join(
            f"{r['period']} {r['amount_yi']}亿" for r in srf["rows"]))
    else:
        L.append(f"- 社融增量：不可用（{srf.get('reason', '未知')}）")
    lpr = c.get("lpr") or {}
    if lpr.get("available"):
        L.append("- LPR：" + "；".join(
            f"{r['date']} 1年{r['lpr1y']}% 5年{r['lpr5y']}%" for r in lpr["rows"]))
    else:
        L.append(f"- LPR：不可用（{lpr.get('reason', '未知')}）")

    r = (m.get("rates") or {})
    L += ["", "## 利率与汇率"]
    b = r.get("cn10y") or {}
    if b.get("available"):
        L.append(f"- 中国10年期国债收益率 {b['cn10y']}%（{b['as_of']}），近5日变化 "
                 f"{b.get('cn10y_chg5d')} 个百分点"
                 + (f"；美债10年 {b['us10y']}%" if b.get("us10y") is not None else ""))
    else:
        L.append(f"- 中国10年期国债收益率：不可用（{b.get('reason', '未知')}）")
    fx = r.get("usdcny") or {}
    if fx.get("available"):
        L.append(f"- USDCNY {fx['price']}（{fx.get('as_of')}，{fx.get('source')}）"
                 + (f" 日变动 {_fmt_pct(fx.get('pct'))}" if fx.get("pct") is not None else ""))
    else:
        L.append(f"- USDCNY：不可用（{fx.get('reason', '未知')}）")
    dxy = r.get("dxy") or {}
    L.append(f"- 美元指数：不可用（{dxy.get('reason', '未知')}）")

    ca = (m.get("cross_asset") or {})
    L += ["", "## 海外风险资产（日涨跌）"]
    if ca.get("available"):
        for it in ca["items"]:
            L.append(f"- {it['name']} {it['price']}（{_fmt_pct(it.get('pct'))}，{it.get('as_of') or '-'}）")
        if ca.get("reason"):
            L.append(f"- 注：{ca['reason']}")
    else:
        L.append(f"- 不可用（{ca.get('reason', '未知')}）")

    lq = (m.get("liquidity") or {})
    L += ["", "## 资金与宽度"]
    if lq.get("available"):
        if lq.get("amount_yi") is not None:
            L.append(f"- 沪深两市成交额 {lq['amount_yi']} 亿元（{lq.get('amount_as_of') or '-'}）")
        if lq.get("up") is not None:
            L.append(f"- 上涨{lq.get('up')}家 下跌{lq.get('down')}家 平盘{lq.get('flat')}家；"
                     f"涨停{lq.get('limit_up')}家 跌停{lq.get('limit_down')}家；"
                     f"涨跌幅中位数 {lq.get('median_pct')}%")
    else:
        L.append(f"- 不可用（{lq.get('reason') or lq.get('breadth_reason') or '未知'}）")
    ff = (m.get("fund_flow") or {})
    if ff.get("available"):
        L.append("- 行业主力净流入前5：" + "；".join(
            f"{x['name']} {float(x['net']):+.2f}亿" for x in ff["inflow"][:5]))
        L.append("- 行业主力净流出前5：" + "；".join(
            f"{x['name']} {float(x['net']):+.2f}亿" for x in ff["outflow"][:5]))
    else:
        L.append(f"- 行业资金流：不可用（{ff.get('reason', '未知')}）")

    v = (m.get("valuation") or {})
    L += ["", "## 估值与杠杆"]
    pe = v.get("hs300_pe") or {}
    if pe.get("available"):
        L.append(f"- 沪深300 滚动PE {pe['pe']}，历史分位 {pe['pct_rank']}%（{pe['as_of']}，"
                 f"样本 {pe['sample_n']} 期）")
    else:
        L.append(f"- 沪深300 PE：不可用（{pe.get('reason', '未知')}）")
    mg = v.get("margin") or {}
    if mg.get("available"):
        L.append(f"- 两融余额（{mg['scope']}）{mg['sh_balance_yi']} 亿元（{mg['as_of']}），"
                 f"融资余额 {mg['sh_fin_balance_yi']} 亿元；深市数据不可用")
    else:
        L.append(f"- 两融余额：不可用（{mg.get('reason', '未知')}）")
    aa = v.get("all_a_pe") or {}
    if aa.get("available"):
        L.append(f"- 全A PE 中位 {aa['pe_median']} / 加权 {aa.get('pe_weighted') or '-'}，"
                 f"近10年分位 {aa.get('pct_10y_median')}%，历史分位 {aa.get('pct_all_median')}%（{aa['as_of']}）")
    else:
        L.append(f"- 全A估值分位：不可用（{aa.get('reason', '未知')}）")
    bd = v.get("boards") or {}
    rows = [f"{k} PE {x['pe']}（分位 {x['pct_rank']}%）" for k, x in bd.items() if x.get("available")]
    if rows:
        L.append("- 板块估值：" + "；".join(rows))
    return L