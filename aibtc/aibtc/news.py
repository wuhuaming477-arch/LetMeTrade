# -*- coding: utf-8 -*-
"""消息面：国内 + 国外多源镜像，任一源失效自动跳过，全部失效退回上次缓存。

国内：同花顺快讯、新浪快讯、东财快讯（akshare 全球快讯，按关键词过滤）、OKX 中文公告
国外：Cointelegraph、Decrypt、TheBlock、CoinDesk、币安公告

设计要点
  - 每个源独立 try/限时，互不影响；
  - 国内、国外各取一半，避免一边失效后整封邮件没有消息；
  - 返回结果带 mirror 明细，邮件里能看到哪些源活着、哪些失效。
"""

from __future__ import annotations

import json
import re
import time
import xml.etree.ElementTree as ET
from email.utils import parsedate_to_datetime
from pathlib import Path

import requests

from . import config
from .net import limited

CACHE = config.ROOT / "cache"
TTL = 600
UA = {"User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
                    "(KHTML, like Gecko) Chrome/142.0.0.0 Safari/537.36"}

# 中英文关键词：中文源看中文，英文源看英文
KW_CN = [
    "比特币", "BTC", "以太坊", "ETH", "加密货币", "数字货币", "币圈", "稳定币", "USDT", "USDC",
    "现货ETF", "ETF", "减半", "矿工", "算力", "链上", "爆仓", "清算", "资金费率", "合约",
    "交易所", "SEC", "监管", "美联储", "降息", "加息", "利率", "通胀", "CPI", "非农",
    "美元", "美债", "地缘", "制裁", "关税", "灰度", "微策略", "钱包", "黑客", "托管",
]
KW_EN = [
    "bitcoin", "btc", "crypto", "ethereum", "ether", "etf", "stablecoin", "tether",
    "halving", "miner", "hashrate", "on-chain", "onchain", "liquidation", "funding",
    "sec", "regulation", "fed", "rate", "cpi", "inflation", "treasury", "dollar",
    "blackrock", "grayscale", "microstrategy", "binance", "coinbase", "wallet", "hack",
]

# 按交易品种加权：命中的新闻排到前面，保证提示词里本币种消息优先
SYM_KW = {
    "BTCUSDT": (("比特币", "btc", "大饼", "灰度", "微策略"),
                ("bitcoin", "btc", "grayscale", "microstrategy")),
    "ETHUSDT": (("以太坊", "eth", "二饼", "v神", "vitalik", "质押", "layer2", "l2", "坎昆"),
                ("ethereum", "ether", "eth", "vitalik", "staking", "layer 2", "layer2")),
}


def _sym_hit(text: str) -> bool:
    cn, en = SYM_KW.get(config.symbol(), ((), ()))
    low = text.lower()
    if any(k.lower() in low for k in cn):
        return True
    return any(re.search(rf"\b{re.escape(k)}\b", low) for k in en)


# ---------------------------------------------------------------- 国内源

def _cn_ths(limit: int) -> list[dict]:
    import akshare as ak

    df = ak.stock_info_global_ths()
    return [{"time": str(r.get("发布时间") or "")[:19],
             "text": f"{r.get('标题') or ''} {r.get('内容') or ''}".strip()[:220],
             "src": "同花顺"} for _, r in df.head(limit).iterrows()]


def _cn_sina(limit: int) -> list[dict]:
    import akshare as ak

    df = ak.stock_info_global_sina()
    return [{"time": str(r.get("时间") or "")[:19], "text": str(r.get("内容") or "")[:220],
             "src": "新浪"} for _, r in df.head(limit).iterrows()]


def _cn_em(limit: int) -> list[dict]:
    import akshare as ak

    df = ak.stock_info_global_em()
    return [{"time": str(r.get("发布时间") or "")[:19],
             "text": f"{r.get('标题') or ''} {r.get('摘要') or ''}".strip()[:220],
             "src": "东财"} for _, r in df.head(limit).iterrows()]


def _cn_okx(limit: int) -> list[dict]:
    r = requests.get("https://www.okx.com/api/v5/support/announcements",
                     params={"limit": str(limit)}, headers=UA, timeout=12)
    rows = ((r.json().get("data") or [{}])[0].get("details")) or []
    out = []
    for it in rows:
        ts = it.get("pTime")
        when = ""
        if ts:
            import datetime as dt

            when = dt.datetime.fromtimestamp(int(ts) / 1000).strftime("%Y-%m-%d %H:%M:%S")
        out.append({"time": when, "text": str(it.get("title") or "")[:220], "src": "OKX公告"})
    return out


# ---------------------------------------------------------------- 国外源

def _rss(url: str, src: str, limit: int) -> list[dict]:
    r = requests.get(url, headers=UA, timeout=15)
    r.raise_for_status()
    root = ET.fromstring(r.content)
    out = []
    for item in root.iter("item"):
        title = (item.findtext("title") or "").strip()
        desc = re.sub(r"<[^>]+>", "", item.findtext("description") or "").strip()
        pub = item.findtext("pubDate") or ""
        when = ""
        if pub:
            try:
                when = parsedate_to_datetime(pub).astimezone().strftime("%Y-%m-%d %H:%M:%S")
            except Exception:
                when = ""
        out.append({"time": when, "text": f"{title} {desc}".strip()[:220], "src": src})
        if len(out) >= limit:
            break
    return out


def _us_cointelegraph(limit: int) -> list[dict]:
    return _rss("https://cointelegraph.com/rss", "Cointelegraph", limit)


def _us_decrypt(limit: int) -> list[dict]:
    return _rss("https://decrypt.co/feed", "Decrypt", limit)


def _us_theblock(limit: int) -> list[dict]:
    return _rss("https://www.theblock.co/rss.xml", "TheBlock", limit)


def _us_coindesk(limit: int) -> list[dict]:
    return _rss("https://www.coindesk.com/arc/outboundfeeds/rss/", "CoinDesk", limit)


def _us_binance(limit: int) -> list[dict]:
    r = requests.get("https://www.binance.com/bapi/composite/v1/public/cms/article/list/query",
                     params={"type": "1", "pageNo": "1", "pageSize": str(limit)}, headers=UA, timeout=12)
    rows = ((r.json().get("data") or {}).get("catalogs") or [])
    out = []
    for c in rows:
        for a in (c.get("articles") or [])[:limit]:
            out.append({"time": "", "text": str(a.get("title") or "")[:220], "src": "币安公告"})
    return out[:limit]


SOURCES_CN = (("同花顺", _cn_ths), ("新浪", _cn_sina), ("东财", _cn_em), ("OKX公告", _cn_okx))
SOURCES_US = (("Cointelegraph", _us_cointelegraph), ("Decrypt", _us_decrypt),
              ("TheBlock", _us_theblock), ("CoinDesk", _us_coindesk), ("币安公告", _us_binance))


# ---------------------------------------------------------------- 合并

def _hit(text: str, en: bool) -> bool:
    low = text.lower()
    if any(k.lower() in low for k in KW_CN):
        return True
    return en and any(k in low for k in KW_EN)


def _dedupe_key(text: str) -> str:
    return re.sub(r"[^\u4e00-\u9fa5A-Za-z0-9]", "", text)[:48]


def _collect(group, en: bool, limit: int, errors: list) -> tuple[list[dict], list[str]]:
    items, alive = [], []
    for name, fn in group:
        try:
            rows = limited(lambda: fn(limit * 4), 30) or []
        except Exception as e:
            errors.append(f"{name}: {type(e).__name__} {str(e)[:40]}")
            continue
        if not rows:
            errors.append(f"{name}: 空数据")
            continue
        alive.append(name)
        for it in rows:
            if not it.get("text") or not _hit(it["text"], en):
                continue
            items.append({**it, "sym_hit": _sym_hit(it["text"])})
    return items, alive


def _fetch(limit: int) -> dict:
    errors: list = []
    cn, cn_alive = _collect(SOURCES_CN, False, limit, errors)
    us, us_alive = _collect(SOURCES_US, True, limit, errors)

    seen, merged = set(), []
    # 国内外交替合并，避免单边新闻淹没另一半
    half = max(1, limit // 2)
    head_cn, head_us = cn[:half], us[:half]
    rest = cn[half:] + us[half:]
    for it in head_cn + head_us + sorted(rest, key=lambda x: x["time"], reverse=True):
        key = _dedupe_key(it["text"])
        if not key or key in seen:
            continue
        seen.add(key)
        merged.append(it)

    merged.sort(key=lambda x: not x.get("sym_hit"))

    return {
        "available": bool(merged),
        "symbol": config.symbol(),
        "items": merged[:limit],
        "mirror": {"国内": cn_alive, "国外": us_alive, "失败": errors},
    }


def headlines(limit: int = 24) -> dict:
    p = CACHE / f"news_{config.symbol()}.json"
    CACHE.mkdir(parents=True, exist_ok=True)
    stale = None
    if p.exists():
        try:
            stale = json.loads(p.read_text(encoding="utf-8"))
        except Exception:
            stale = None
        if stale and time.time() - p.stat().st_mtime < TTL:
            out = dict(stale)
            out["cached"] = True
            return out
    try:
        res = _fetch(limit)
    except Exception as e:
        res = {"available": False, "items": [], "mirror": {"失败": [str(e)[:80]]}}
    if res.get("items"):
        try:
            p.write_text(json.dumps(res, ensure_ascii=False), encoding="utf-8")
        except Exception:
            pass
        return res
    if stale:
        out = dict(stale)
        out["cached"] = True
        out["stale"] = True
        return out
    return res