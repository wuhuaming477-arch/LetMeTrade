# -*- coding: utf-8 -*-
"""消息面采集：固定逻辑、固定字段，不做任何主观筛选。

数据源（全部公开、无需密钥）：
  新浪全球财经快讯   ak.stock_info_global_sina     -> 时间/内容
  同花顺行业资金流   ak.stock_fund_flow_industry    -> 行业/涨跌幅/净额（亿元）
东方财富 push2 在当前网络不可用，故不使用。
"""

from __future__ import annotations

import datetime as dt

from . import cache, config

MACRO_KW = [
    "央行", "降准", "降息", "LPR", "逆回购", "MLF", "美联储", "加息", "缩表", "关税", "财政",
    "GDP", "CPI", "PPI", "PMI", "社融", "汇率", "人民币", "国债", "收益率", "政治局", "国务院",
    "证监会", "发改委", "政策", "监管", "印花税", "IPO", "退市", "外资", "北向",
]
GEO_KW = [
    "美国", "欧洲", "欧盟", "日本", "俄罗斯", "乌克兰", "中东", "以色列", "伊朗", "制裁",
    "选举", "特朗普", "白宫", "国防", "军演", "台海", "南海",
]
SECTOR_KW = [
    "半导体", "芯片", "算力", "人工智能", "AI", "创新药", "医药", "军工", "新能源", "光伏",
    "储能", "白酒", "银行", "券商", "地产", "煤炭", "有色", "黄金", "稀土", "机器人", "汽车",
]


def _classify(text: str) -> str:
    if any(k in text for k in GEO_KW):
        return "国际"
    if any(k in text for k in MACRO_KW):
        return "宏观"
    if any(k in text for k in SECTOR_KW):
        return "行业"
    return "其他"


def headlines(limit: int = 30, ttl: int = 600) -> dict:
    """返回 {available, items:[{time, text, tag}], error}"""
    cached = cache.load("news_sina", ttl)
    if cached is not None:
        return {"available": True, "items": cached[:limit], "cached": True}
    try:
        import akshare as ak

        df = ak.stock_info_global_sina()
        items = []
        for _, r in df.iterrows():
            text = str(r.get("内容") or "").strip()
            if not text:
                continue
            items.append({
                "time": str(r.get("时间") or "")[:19],
                "text": text[:220],
                "tag": _classify(text),
            })
        cache.save("news_sina", items)
        return {"available": True, "items": items[:limit]}
    except Exception as e:
        return {"available": False, "items": [], "error": str(e)}


def sector_flow(top: int = 6, ttl: int = 300) -> dict:
    """行业资金流：净流入前 top 与净流出前 top。"""
    cached = cache.load("sector_flow", ttl)
    if cached is not None:
        return {"available": True, **cached}
    try:
        import akshare as ak

        df = ak.stock_fund_flow_industry(symbol="即时")
        rows = []
        for _, r in df.iterrows():
            try:
                rows.append({
                    "name": str(r.get("行业") or "").strip(),
                    "pct": float(r.get("行业-涨跌幅") or 0),
                    "net": float(r.get("净额") or 0),
                    "leader": str(r.get("领涨股") or "").strip(),
                })
            except Exception:
                continue
        rows.sort(key=lambda x: -x["net"])
        out = {"inflow": rows[:top], "outflow": list(reversed(rows[-top:])), "total": len(rows)}
        cache.save("sector_flow", out)
        return {"available": True, **out}
    except Exception as e:
        return {"available": False, "inflow": [], "outflow": [], "error": str(e)}


def macro_lines(news: dict) -> list[str]:
    """把快讯按标签分组，固定条数上限，避免提示词过长。"""
    buckets = {"宏观": 0, "国际": 0, "行业": 0, "其他": 0}
    cap = {"宏观": 10, "国际": 8, "行业": 8, "其他": 4}
    out = []
    for it in news.get("items", []):
        tag = it.get("tag", "其他")
        if buckets.get(tag, 0) >= cap.get(tag, 4):
            continue
        buckets[tag] = buckets.get(tag, 0) + 1
        out.append(f"[{tag}] {it['time'][11:16]} {it['text']}")
    return out