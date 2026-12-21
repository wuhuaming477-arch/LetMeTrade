# -*- coding: utf-8 -*-
"""每日宏观简报：每天只查一次宏观接口，精简总结后注入当天所有决策上下文。

数据源（均为现有接口，不新增外部依赖）：
  - datasource.cross_assets()  美元 / 利率 / 股指 / VIX / 对手币
  - flows.events()             中美欧日财经日历

缓存：cache/macro_YYYY-MM-DD.json。同一天无论交易任务跑多少轮，
只有第一次真正请求接口；跨天自动重建。AI 精简每天也只调用一次，
失败自动降级为规则版摘要，绝不阻塞交易主流程。
"""

from __future__ import annotations

import datetime as dt
import json
import os

from . import ai, config, datasource, flows, ledger

CACHE = config.ROOT / "cache"


def _path(date: str):
    return CACHE / f"macro_{date}.json"


def _read(date: str) -> dict | None:
    p = _path(date)
    if not p.exists():
        return None
    try:
        d = json.loads(p.read_text(encoding="utf-8"))
        if d.get("date") == date and d.get("summary") is not None:
            return d
    except Exception:
        pass
    return None


def _write(date: str, data: dict) -> None:
    CACHE.mkdir(parents=True, exist_ok=True)
    p = _path(date)
    tmp = p.with_name(p.name + ".tmp")
    try:
        tmp.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")
        os.replace(tmp, p)
    except Exception:
        pass


def _one_line(text, limit: int) -> str:
    return " ".join(str(text or "").split())[:limit]


def _events(limit: int = 6, window: int = 48) -> list[dict]:
    """保留当天与前 6 小时内已公布、以及未来 window 小时的重要事件。"""
    out = []
    for e in flows.events(2):
        h = flows.hours_until(e.get("date", ""), e.get("time", ""))
        if h is None or h < -6 or h > window:
            continue
        if not e.get("important") and h < 0:
            continue
        out.append({"date": e.get("date"), "time": e.get("time"),
                    "region": e.get("region"), "title": _one_line(e.get("title"), 60),
                    "important": bool(e.get("important")),
                    "forecast": e.get("forecast"), "former": e.get("former"),
                    "hours": h})
    out.sort(key=lambda x: (not x["important"], x["hours"]))
    return out[:limit]


def _rule_summary(cross: dict, events: list[dict]) -> tuple[str, str]:
    """无 AI 时的精简摘要：点名风险资产与避险资产，并给出方向倾向。"""
    dxy = (cross.get("美元指数") or {}).get("chg_1d")
    tnx = (cross.get("美债10Y") or {}).get("chg_1d")
    vix = (cross.get("VIX") or {}).get("chg_1d")
    nasdaq = (cross.get("纳指") or {}).get("chg_1d")
    spx = (cross.get("标普500") or {}).get("chg_1d")
    peer = next((v for k, v in cross.items() if k in ("比特币", "以太坊")), None)
    peer_chg = (peer or {}).get("chg_1d")

    def fmt(name: str, v) -> str:
        return f"{name} {v:+.2f}%" if isinstance(v, (int, float)) else f"{name} -"

    parts = [fmt("美元", dxy), fmt("美债10Y", tnx), fmt("VIX", vix),
             fmt("纳指", nasdaq), fmt("标普", spx)]
    if peer_chg is not None:
        parts.append(fmt("对手币", peer_chg))
    risk_off = sum(1 for v in (dxy, tnx, vix) if isinstance(v, (int, float)) and v > 0.3)
    risk_on = sum(1 for v in (nasdaq, spx, peer_chg) if isinstance(v, (int, float)) and v > 0.3)
    if risk_off > risk_on:
        bias = "risk_off"
    elif risk_on > risk_off:
        bias = "risk_on"
    else:
        bias = "mixed"
    text = "；".join(parts) + f"。风险偏好{ {'risk_on': '偏暖', 'risk_off': '偏冷', 'mixed': '混合'} [bias]}。"
    if events:
        e = events[0]
        when = f"{e['date']} {e['time']}"
        text += f" 关注 {when} {e['region']} {e['title']}。"
    return _one_line(text, 260), bias


def _ai_summary(cross: dict, events: list[dict], cfg: dict, rule_text: str) -> tuple[str, str]:
    """每天一次把原始宏观数据压成短摘要；失败返回规则版。"""
    if not ai.enabled():
        return rule_text, "mixed"
    rows = [f"- {k} 日涨跌 {v.get('chg_1d')}% 5日 {v.get('chg_5d')}%"
            for k, v in cross.items() if isinstance(v, dict)]
    evs = [f"- {e['date']} {e['time']} [{e['region']}] {e['title']}"
           + ("（重要）" if e["important"] else "") for e in events]
    prompt = "\n".join([
        "你是加密永续合约交易系统的宏观简报模块。只依据下面数据，不得编造数字或事件。",
        "## 跨资产（美元/利率/股指/波动率/对手币）",
        "\n".join(rows) or "- 无",
        "", "## 今日/未来重要事件", "\n".join(evs) or "- 无",
        "", "任务：写一段 120 字内中文摘要，点名美元、利率、风险资产与对手币的方向，"
        "以及今日最关键事件的时间；给出对加密的风险偏好判断。不要建议具体价位或仓位。",
        "输出纯 JSON：",
        '{"summary":"120字内摘要","risk_bias":"risk_on|risk_off|mixed"}',
    ])
    try:
        data = ai.ask(prompt, system="你是严谨的宏观简报模块，只输出 JSON，禁止空话。", max_tokens=260)
        s = _one_line(data.get("summary"), 220)
        bias = _one_line(data.get("risk_bias"), 12).lower()
        if bias not in ("risk_on", "risk_off", "mixed"):
            bias = "mixed"
        return (s or rule_text), bias
    except Exception:
        return rule_text, "mixed"


def daily_brief(refresh: bool = False, use_ai: bool = True, cfg: dict | None = None) -> dict:
    """当天宏观简报。同一天只查一次接口；当天后续调用直接读缓存。"""
    cfg = cfg or config.load()
    mc = cfg.get("macro") or {}
    date = ledger.today_str()
    if not mc.get("enabled", True):
        return {"date": date, "summary": "", "risk_bias": "", "source": "disabled",
                "cached": True, "cross": {}, "events": []}
    if not refresh:
        hit = _read(date)
        if hit:
            hit["cached"] = True
            return hit
    cross = datasource.cross_assets()
    events = _events(int(mc.get("event_limit") or 6), int(mc.get("event_window_hours") or 48))
    rule_text, rule_bias = _rule_summary(cross, events)
    summary, bias = rule_text, rule_bias
    source = "rule"
    if use_ai and mc.get("ai_summary", True):
        summary, bias = _ai_summary(cross, events, cfg, rule_text)
        source = "ai" if summary != rule_text else "rule"
    if not cross and not events:
        # 宏观接口全挂：不落盘，下一轮再试；至少让当日决策明确知道宏观缺失
        summary, bias, source = "宏观接口暂不可用，本轮无宏观数据。", "unknown", "unavailable"
    data = {"date": date, "generated_at": dt.datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
            "summary": _one_line(summary, int(mc.get("summary_chars") or 220)),
            "risk_bias": bias, "source": source, "cached": False,
            "cross": cross, "events": events}
    if cross or events:
        _write(date, data)
    return data
