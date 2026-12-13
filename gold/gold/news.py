# -*- coding: utf-8 -*-
"""消息面：东财全球快讯 + 同花顺全球快讯 + 新浪全球快讯，按黄金关键词固定过滤。

三家都取、合并去重、按时间倒序，最多保留 limit 条；任一源失败不影响其余。
"""

from __future__ import annotations

import json
import time
from pathlib import Path

from . import config

CACHE = config.ROOT / "cache"
TTL = 600

GOLD_KW = [
    "黄金", "金价", "金银", "白银", "贵金属", "央行购金", "SPDR", "金矿",
    "美联储", "鲍威尔", "降息", "加息", "利率", "点阵图", "缩表", "通胀",
    "美元", "美债", "国债收益率", "CPI", "PPI", "非农", "就业", "失业",
    "避险", "地缘", "中东", "俄乌", "关税", "制裁", "央行", "外汇储备",
]


def _cache_path() -> Path:
    CACHE.mkdir(parents=True, exist_ok=True)
    return CACHE / "news.json"


def _from_em(limit: int) -> list[dict]:
    import akshare as ak

    df = ak.stock_info_global_em()
    out = []
    for _, r in df.head(120).iterrows():
        text = f"{r.get('标题') or ''} {r.get('摘要') or ''}".strip()
        out.append({"time": str(r.get("发布时间") or "")[:19], "text": text[:220], "src": "东财"})
    return out[:limit]


def _from_ths(limit: int) -> list[dict]:
    import akshare as ak

    df = ak.stock_info_global_ths()
    out = []
    for _, r in df.iterrows():
        text = f"{r.get('标题') or ''} {r.get('内容') or ''}".strip()
        out.append({"time": str(r.get("发布时间") or "")[:19], "text": text[:220], "src": "同花顺"})
    return out[:limit]


def _from_sina(limit: int) -> list[dict]:
    import akshare as ak

    df = ak.stock_info_global_sina()
    out = []
    for _, r in df.iterrows():
        out.append({"time": str(r.get("时间") or "")[:19], "text": str(r.get("内容") or "")[:220], "src": "新浪"})
    return out[:limit]


def _dedupe_key(text: str) -> str:
    import re

    return re.sub(r"[^\u4e00-\u9fa5A-Za-z0-9]", "", text)[:48]


def _fetch_all(limit: int) -> list[dict]:
    merged, seen = [], set()
    for fn in (_from_em, _from_ths, _from_sina):
        try:
            for it in fn(limit * 3):
                txt = it["text"]
                if not txt or not any(k in txt for k in GOLD_KW):
                    continue
                key = _dedupe_key(txt)
                if key in seen:
                    continue
                seen.add(key)
                merged.append(it)
        except Exception:
            continue
    merged.sort(key=lambda x: x["time"], reverse=True)
    return merged[:limit]


def headlines(limit: int = 24) -> dict:
    p = _cache_path()
    if p.exists() and time.time() - p.stat().st_mtime < TTL:
        try:
            items = json.loads(p.read_text(encoding="utf-8"))
            return {"available": True, "items": items[:limit], "cached": True}
        except Exception:
            pass
    try:
        items = _fetch_all(limit)
        p.write_text(json.dumps(items, ensure_ascii=False), encoding="utf-8")
        return {"available": bool(items), "items": items}
    except Exception as e:
        return {"available": False, "items": [], "error": str(e)}