# -*- coding: utf-8 -*-
"""比特币日内指令：结算昨日 → 采集 → AI 决策 → HTML → 邮件 → 记账。

纪律
  每天最多一个方向（做多 / 做空 / 空仓），带杠杆、入场区、止损、止盈；
  次日按当日K线核对：未触及入场区间 = 当日未交易。
  BTC 24 小时连续交易，但仍按“自然日一笔、不留隔夜”的纪律执行。
"""

from __future__ import annotations

import datetime as dt

from . import ai, config, datasource, flows, indicators, ledger, mailer, news, report_html

ACTION_CN = {"LONG": "做多", "SHORT": "做空", "FLAT": "空仓"}
SYMBOL = "BTCUSDT"


def today_str() -> str:
    return dt.date.today().isoformat()


# ---------------------------------------------------------------- 结算

def settle() -> list[dict]:
    out = []
    for rec in ledger.pending():
        try:
            bars = datasource.daily()
            row = bars[bars["dt"].dt.date.astype(str) == rec["date"]]
            if row.empty:
                continue
            r = row.iloc[0]
            basis = float(rec.get("basis") or 0)
            hi = float(r["high"]) + basis
            lo = float(r["low"]) + basis
            op = float(r["open"]) + basis

            act = rec["action"]
            if act == "FLAT":
                ledger.update(rec["date"], status="no_entry", note="当日无指令，不计入胜率")
                continue

            elo, ehi = float(rec["entry_low"]), float(rec["entry_high"])
            sl, tp = float(rec["stop"]), float(rec["tp"])
            lev = float(rec.get("leverage") or 1)

            if act == "LONG":
                entered = lo <= ehi and hi >= elo
                fill = min(max(op, elo), ehi)
                stop_hit = entered and lo <= sl
                tp_hit = entered and hi >= tp
                if not entered:
                    ledger.update(rec["date"], status="no_entry", note="未触及入场区间，当日未交易")
                    out.append({**rec, "status": "no_entry"})
                    continue
                if stop_hit:  # 同日双触发按止损计（保守）
                    pnl = (sl / fill - 1) * lev * 100
                    upd = dict(status="lost", entry_price=round(fill, 2), exit_price=sl,
                               pnl_pct=round(pnl, 2), note="止损")
                elif tp_hit:
                    pnl = (tp / fill - 1) * lev * 100
                    upd = dict(status="won", entry_price=round(fill, 2), exit_price=tp,
                               pnl_pct=round(pnl, 2), note="止盈")
                else:
                    upd = dict(status="no_entry", note="入场后未触及止盈止损")
            else:
                entered = hi >= elo and lo <= ehi
                fill = max(min(op, ehi), elo)
                stop_hit = entered and hi >= sl
                tp_hit = entered and lo <= tp
                if not entered:
                    ledger.update(rec["date"], status="no_entry", note="未触及入场区间，当日未交易")
                    out.append({**rec, "status": "no_entry"})
                    continue
                if stop_hit:
                    pnl = (1 - sl / fill) * lev * 100
                    upd = dict(status="lost", entry_price=round(fill, 2), exit_price=sl,
                               pnl_pct=round(pnl, 2), note="止损")
                elif tp_hit:
                    pnl = (1 - tp / fill) * lev * 100
                    upd = dict(status="won", entry_price=round(fill, 2), exit_price=tp,
                               pnl_pct=round(pnl, 2), note="止盈")
                else:
                    upd = dict(status="no_entry", note="入场后未触及止盈止损")

            ledger.update(rec["date"], **upd)
            out.append({**rec, **upd})
        except Exception as e:
            ledger.update(rec["date"], status="error", note=f"结算异常: {e}")
    return out


# ---------------------------------------------------------------- 采集

def snapshot() -> dict:
    q = datasource.quote()
    d = datasource.daily()
    h = datasource.hourly()
    m = datasource.m15()
    w = datasource.weekly()
    ind = indicators.analyze(d, h, m, w, q["price"], q["basis"])
    nw = news.headlines()
    cross = datasource.cross_assets()
    evs = flows.events(3)
    for e in evs:
        e["hours"] = flows.hours_until(e["date"], e["time"])
    return {
        "generated_at": dt.datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
        "today": today_str(),
        "quote": q,
        "tech": ind,
        "news": nw,
        "cross": cross,
        "flows": {
            "funding": flows.funding_rate(),
            "oi": flows.open_interest(),
            "longshort": flows.long_short(),
            "fng": flows.fear_greed(),
            "dominance": flows.dominance(),
            "events": evs[:12],
        },
    }


# ---------------------------------------------------------------- 决策

def _flat(reason: str, snap: dict) -> dict:
    return {
        "date": snap["today"], "action": "FLAT", "entry_low": None, "entry_high": None,
        "stop": None, "tp": None, "leverage": 0, "margin_pct": 0.0, "rr": None,
        "regime": "", "bias_h1": "", "bias_daily": "",
        "drivers": [], "bull_case": "", "bear_case": "", "scenarios": [],
        "reason": reason, "macro_summary": "", "cross_asset_summary": "",
        "news_summary": "", "technical_summary": "", "positioning_summary": "",
        "institutional_summary": "", "event_risk": "",
        "risk": "", "invalidation": "", "hold_hours": None,
        "confidence": 0.0, "basis": snap["quote"]["basis"],
        "price_at_issue": snap["quote"]["price"], "source": "rule", "status": "pending",
    }


def rule_plan(snap: dict) -> dict:
    t = snap["tech"]
    price = t["price"]
    atr = t["atr_h1"]
    sup = t["levels"]["supports"][0]
    res = t["levels"]["resistances"][0]
    if t["trend"] == "多头" and t["rsi_h1"] < 50 and price - sup < 0.8 * atr:
        lev = 5
        stop = round(sup - 0.8 * atr, 2)
        tp = round(price + 1.6 * atr, 2)
        return {
            **_flat("", snap), "action": "LONG", "entry_low": round(price - 0.2 * atr, 2),
            "entry_high": round(price + 0.2 * atr, 2), "stop": stop, "tp": tp, "leverage": lev,
            "margin_pct": round(0.5 / (lev * (price - stop) / price), 2),
            "rr": round((tp - price) / (price - stop), 2), "reason": "多头排列 + 价格贴近支撑，规则开多",
            "confidence": 0.55,
        }
    if t["trend"] == "空头" and t["rsi_h1"] > 50 and res - price < 0.8 * atr:
        lev = 5
        stop = round(res + 0.8 * atr, 2)
        tp = round(price - 1.6 * atr, 2)
        return {
            **_flat("", snap), "action": "SHORT", "entry_low": round(price - 0.2 * atr, 2),
            "entry_high": round(price + 0.2 * atr, 2), "stop": stop, "tp": tp, "leverage": lev,
            "margin_pct": round(0.5 / (lev * (stop - price) / price), 2),
            "rr": round((price - tp) / (stop - price), 2), "reason": "空头排列 + 价格贴近阻力，规则开空",
            "confidence": 0.55,
        }
    return _flat("规则引擎无优势信号，今日空仓", snap)


def _validate(d: dict, snap: dict) -> dict:
    cfg = config.load()
    t = snap["tech"]
    price = float(t["price"])
    action = str(d.get("action", "FLAT")).upper()
    if action not in ("LONG", "SHORT"):
        return _flat(str(d.get("reason") or "无优势机会，空仓"), snap)

    try:
        elo, ehi = float(d["entry_low"]), float(d["entry_high"])
        sl, tp = float(d["stop"]), float(d["tp"])
    except Exception:
        return _flat("指令字段不完整，降级为空仓", snap)
    if not (0 < elo <= ehi):
        return _flat("入场区间无效，降级为空仓", snap)
    if abs(elo / price - 1) > 0.015 or abs(ehi / price - 1) > 0.015:
        return _flat("入场区偏离现价超过 1.5%，降级为空仓", snap)

    mid = (elo + ehi) / 2
    dist = abs(mid - sl) / mid
    if dist < 0.002 or dist * 100 > cfg["max_stop_pct"]:
        return _flat("止损距离不合理，降级为空仓", snap)
    if action == "LONG" and not (sl < elo and tp > ehi):
        return _flat("多头止损/止盈方向错误，降级为空仓", snap)
    if action == "SHORT" and not (sl > ehi and tp < elo):
        return _flat("空头止损/止盈方向错误，降级为空仓", snap)

    rr = abs(tp - mid) / abs(mid - sl)
    if rr < cfg["min_rr"]:
        return _flat(f"盈亏比 {rr:.2f} 低于 {cfg['min_rr']}，降级为空仓", snap)

    lev = int(max(1, min(cfg["max_leverage"], float(d.get("leverage") or 1))))
    margin = cfg["risk_budget_pct"] / (lev * dist)
    if margin > 100:
        return _flat("按风险预算计算的保证金占用超过 100%，降级为空仓", snap)

    return {
        "date": snap["today"], "action": action,
        "entry_low": round(elo, 2), "entry_high": round(ehi, 2),
        "stop": round(sl, 2), "tp": round(tp, 2), "leverage": lev,
        "margin_pct": round(margin, 2), "rr": round(rr, 2),
        "regime": str(d.get("regime") or ""),
        "bias_h1": str(d.get("bias_h1") or ""), "bias_daily": str(d.get("bias_daily") or ""),
        "drivers": d.get("drivers") or [],
        "bull_case": str(d.get("bull_case") or ""), "bear_case": str(d.get("bear_case") or ""),
        "scenarios": d.get("scenarios") or [],
        "reason": str(d.get("reason") or ""),
        "macro_summary": str(d.get("macro_summary") or ""),
        "cross_asset_summary": str(d.get("cross_asset_summary") or ""),
        "news_summary": str(d.get("news_summary") or ""),
        "technical_summary": str(d.get("technical_summary") or ""),
        "positioning_summary": str(d.get("positioning_summary") or ""),
        "institutional_summary": str(d.get("institutional_summary") or ""),
        "event_risk": str(d.get("event_risk") or ""),
        "risk": str(d.get("risk") or ""),
        "invalidation": str(d.get("invalidation") or ""),
        "hold_hours": d.get("hold_hours"),
        "confidence": float(d.get("confidence") or 0),
        "basis": snap["quote"]["basis"], "price_at_issue": price,
        "source": d.get("source") or "ai", "status": "pending",
    }


def _recheck(snap: dict, out: dict) -> dict:
    """同一快照再问一次模型：两次方向不一致说明信号不稳，按纪律空仓（保留文字分析）。"""
    try:
        again = ai.ask(build_prompt(snap))
    except Exception:
        return out
    second = str(again.get("action", "")).upper()
    if second == out["action"]:
        return out
    out.update({
        "action": "FLAT", "entry_low": None, "entry_high": None, "stop": None, "tp": None,
        "leverage": 0, "margin_pct": 0.0, "rr": None, "confidence": 0.0, "hold_hours": 0,
        "reason": f"模型两次判断不一致（{out['action']} / {second}），按纪律空仓",
    })
    return out


def _intraday_prompt(snap: dict) -> list[str]:
    """把当天已发出的每一条指令按时间顺序写进提示词，保证同一交易日内连贯。"""
    rows = snap.get("intraday") or []
    cur = float((snap.get("quote") or {}).get("price") or 0)
    if not rows:
        return ["", "## 今日指令时间线", "- 今天还没有发出过指令，这是第一笔，请建立基准。"]
    out = [
        "",
        "## 今日指令时间线（按时间正序）",
        "下面是你今天已经发出的每一次指令。必须与之连贯：方向仍有效就优先延续，不要无故反复改口；"
        "若价格已使原计划失效，必须明确指出失效原因，并给出替代动作。",
    ]
    for r in rows[-12:]:
        px = r.get("price_at_issue")
        delta = f"{(cur / float(px) - 1) * 100:+.2f}%" if px else "-"
        rng = (f"{r.get('entry_low')}~{r.get('entry_high')}"
               if r.get("entry_low") is not None else "-")
        out.append(
            f"- {r.get('ts') or '--:--'} {r.get('action')} 区间 {rng} "
            f"止损 {r.get('stop') if r.get('stop') is not None else '-'} "
            f"止盈 {r.get('tp') if r.get('tp') is not None else '-'} "
            f"发出价 {px if px is not None else '-'}（至今 {delta}）"
            f"｜ 理由：{(r.get('reason') or '')[:120]}"
        )
    last = rows[-1]
    out.append(f"- 最近一次：{last.get('action')}，现价 {cur}，请先判断它是否仍然有效。")
    return out


def build_prompt(snap: dict) -> str:
    q, t, nw = snap["quote"], snap["tech"], snap["news"]
    lv, lvd = t["levels"], t["levels_daily"]
    fl = snap.get("flows") or {}
    L = [
        "你是严格执行纪律的比特币日内交易助理（标的 BTCUSDT，可多可空，可加杠杆）。",
        "每次只允许一个动作：LONG / SHORT / FLAT。你每小时被调用一次，只做当日短线，不留隔夜。",
        "同一天内必须保持连贯：若已发出的指令仍然有效，优先延续（可维持方向与价位）；只有出现明确反证时才改变方向，并在 reason 里说明相较上一次改口的原因。",
        "BTC 24 小时连续交易，没有休市，但仍按自然日结算一笔。理由必须引用具体数值。",
        "输出严格 JSON，不要 markdown。",
        "",
        f"## 时间\n{snap['generated_at']}  交易日 {snap['today']}",
        *_intraday_prompt(snap),
        "## 报价",
        f"现价 {q['price']} 24h开盘 {q['prev_close']} 24h高 {q['high']} 24h低 {q['low']} "
        f"24h振幅 {round((q['high'] - q['low']) / max(1e-9, q['prev_close']) * 100, 2)}%",
        f"基差（现价-K线收盘）{q['basis']:+.2f}，K线基准 {q['gc_price']:.2f}，数据时间 {q['time']}，"
        f"报价源 {q['source']}",
        f"涨跌：1日 {t['chg_1d']}% 7日 {t['chg_7d']}% 30日 {t['chg_30d']}% 90日 {t['chg_90d']}%",
        f"波动状态 {t['regime']}，ATR(日) {t['atr_d']}（{t['atr_pct']}%，历史分位 {t['atr_percentile']}）",
        "",
        "## 多周期技术面",
        "| 周期 | 趋势 | RSI | MACD柱 | ATR | 距EMA20 | 距EMA200 | 5期动量 | 20期动量 | 布林位置 | 20期区间位置 |",
        "|---|---|---|---|---|---|---|---|---|---|---|",
    ]
    for name in ("15m", "1h", "1d", "1w"):
        f = t["tf"][name]
        L.append(
            f"| {name} | {f['trend']} | {f['rsi']} | {f['macd_hist']} | {f['atr']} | "
            f"{f['dist_ema20_pct']}% | {f['dist_ema200_pct']}% | {f['roc5']}% | {f['roc20']}% | "
            f"{f['boll_pos']} | {f['range_pos_20']} |"
        )
    L += [
        f"\n均线：日线 EMA20 {t['ema20']} / EMA50 {t['ema50']} / EMA200 {t['ema200']}；"
        f"60分钟 EMA20 {t['ema20_h1']} / EMA50 {t['ema50_h1']}",
        f"关键位（60分钟摆动）：支撑 {', '.join(map(str, lv['supports']))}；阻力 {', '.join(map(str, lv['resistances']))}",
        f"关键位（日线摆动）：支撑 {', '.join(map(str, lvd['supports']))}；阻力 {', '.join(map(str, lvd['resistances']))}",
        f"区间位置：20日 {t['range_pos_20']}，60日 {t['range_pos_60']}",
        "",
        "## 跨资产（风险偏好 / 美元 / 利率环境）",
    ]
    for name, v in snap["cross"].items():
        L.append(f"- {name} {v['price']} 日涨跌 {v['chg_1d']}% 5日 {v['chg_5d']}%")
    if not snap["cross"]:
        L.append("- 跨资产数据暂不可用")

    L += ["", "## 合约市场与情绪"]
    fr = fl.get("funding") or {}
    if fr:
        L.append(f"- 永续资金费率 {fr.get('rate_pct')}%（正=多头付费，负=空头付费；"
                 f"极端正/负往往对应拥挤与反转风险），标记价 {fr.get('mark') or '-'}，来源 {fr.get('src')}")
    oi = fl.get("oi") or {}
    if oi:
        chg = oi.get("chg_1d_pct")
        L.append(f"- 未平仓合约 {oi.get('contracts')} BTC，24h变化 "
                 f"{'未知' if chg is None else str(chg) + '%'}，来源 {oi.get('src')}")
    ls = fl.get("longshort") or {}
    if ls:
        L.append(f"- 多空账户比 {ls.get('ratio')}（多头账户 {ls.get('long_pct')}% / 空头 {ls.get('short_pct')}%）")
    fng = fl.get("fng") or {}
    if fng:
        L.append(f"- 恐惧贪婪指数 {fng.get('value')}（{fng.get('label_cn')}，"
                 f"较昨日 {fng.get('chg') if fng.get('chg') is not None else '-'}）")
    dm = fl.get("dominance") or {}
    if dm:
        L.append(f"- BTC 市值占比 {dm.get('btc_dominance')}%，全市场市值 {dm.get('total_mcap_bn')} 十亿美元")

    evs = fl.get("events") or []
    if evs:
        L += ["", "## 未来 3 天财经事件（美国/欧元区/中国/日本）"]
        for ev in evs[:10]:
            h = ev.get("hours")
            L.append(
                f"- {ev['date']} {ev['time']} [{ev['region']}] {ev['title']}"
                f"（前值 {ev.get('former') or '-'}，预期 {ev.get('forecast') or '-'}，"
                f"{'已过' if h is not None and h < 0 else f'还有 {h} 小时' if h is not None else ''}）"
            )

    mirror = (nw.get("mirror") or {})
    L += ["", "## 消息面（国内 + 国外多源镜像，已按比特币/宏观关键词过滤）"]
    if nw.get("available") and nw["items"]:
        L.append(f"- 镜像状态：国内 {'/'.join(mirror.get('国内') or []) or '全部失效'}；"
                 f"国外 {'/'.join(mirror.get('国外') or []) or '全部失效'}")
        for it in nw["items"]:
            when = it["time"][11:16] if len(it.get("time") or "") >= 16 else "--:--"
            L.append(f"- {when} [{it.get('src')}] {it['text']}")
    else:
        L.append("- 暂无可用新闻")

    L += [
        "",
        "## 硬约束（违反会被系统改成空仓）",
        "1. entry_low ≤ entry_high，两者都在现价 ±1.5% 内。",
        "2. LONG：stop < entry_low、tp > entry_high；SHORT 相反。",
        f"3. 止损距离 0.2% ~ {config.load()['max_stop_pct']}%；盈亏比 (tp-入场)/|入场-stop| ≥ "
        f"{config.load()['min_rr']}。",
        f"4. leverage 取 1~{config.load()['max_leverage']} 整数；保证金按账户 0.5% 风险预算反推。",
        "5. 无明显优势输出 FLAT；不要为了给建议而交易。",
        "6. BTC 波动大，注意资金费率拥挤、合约爆仓与宏观数据公布的瞬时冲击。",
        "",
        "## 输出 JSON（所有字段必填，中文表述）",
        "{",
        '  "action": "LONG|SHORT|FLAT",',
        '  "entry_low": 0.00, "entry_high": 0.00, "stop": 0.00, "tp": 0.00, "leverage": 5,',
        '  "regime": "趋势|区间|高波动",',
        '  "bias_h1": "多|空|中性", "bias_daily": "多|空|中性",',
        '  "drivers": ["驱动因子1（含数值）", "驱动因子2", "驱动因子3"],',
        '  "bull_case": "支持做多的最强理由，60字内",',
        '  "bear_case": "支持做空的最强理由，60字内",',
        '  "scenarios": [{"name":"基准","prob":50,"target":0.00},{"name":"乐观","prob":25,"target":0.00},{"name":"悲观","prob":25,"target":0.00}],',
        '  "macro_summary": "美元/利率/风险偏好环境，120字内",',
        '  "cross_asset_summary": "跨资产联动解读（美元、美债、纳指、黄金），100字内",',
        '  "news_summary": "消息面要点与影响，100字内",',
        '  "technical_summary": "多周期技术结论，含关键位，100字内",',
        '  "positioning_summary": "资金费率/持仓/多空比/恐惧贪婪反映的情绪，60字内",',
        '  "institutional_summary": "ETF资金流、机构增持、链上与衍生品结构解读，80字内",',
        '  "event_risk": "未来1-3天关键事件与数据风险，60字内",',
        '  "reason": "今天做这个方向的核心理由，80字内",',
        '  "risk": "主要风险，60字内",',
        '  "invalidation": "什么价位/事件出现则判断失效，40字内",',
        '  "hold_hours": 6,',
        '  "confidence": 0.0',
        "}",
    ]
    return "\n".join(L)


def decide(snap: dict, use_ai: bool = True) -> dict:
    base = rule_plan(snap)
    if not use_ai or not ai.enabled():
        return base
    try:
        data = ai.ask(build_prompt(snap))
        data["source"] = "ai:" + ai.model()
        out = _validate(data, snap)
        for k in ("regime", "bias_h1", "bias_daily", "bull_case", "bear_case", "reason",
                  "macro_summary", "cross_asset_summary", "news_summary", "technical_summary",
                  "positioning_summary", "institutional_summary", "event_risk", "risk", "invalidation"):
            if not out.get(k) and data.get(k):
                out[k] = str(data[k])
        for k in ("drivers", "scenarios"):
            if not out.get(k) and data.get(k):
                out[k] = data[k]
        if out.get("hold_hours") is None:
            out["hold_hours"] = data.get("hold_hours")
        if out["action"] in ("LONG", "SHORT"):
            out = _recheck(snap, out)
        out["source"] = data["source"]
        return out
    except Exception as e:
        base["risk"] = f"AI 调用失败，已回退规则引擎：{e}"
        base["source"] = "rule(fallback)"
        return base


def run(use_mail: bool = False, use_ai: bool = True, out: str | None = None) -> dict:
    cfg = config.load()
    settled = settle()
    snap = snapshot()
    snap["settled"] = settled
    snap["history"] = ledger.load()
    snap["intraday"] = ledger.load_intraday(snap["today"])
    plan = decide(snap, use_ai)
    now = dt.datetime.now()
    plan["ts"] = now.strftime("%H:%M")

    html = report_html.render_daily(snap, plan)

    from pathlib import Path

    outbox = config.ROOT / "outbox"
    outbox.mkdir(parents=True, exist_ok=True)
    path = Path(out) if out else outbox / f"btc_{dt.datetime.now():%Y%m%d_%H%M}.html"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(html, encoding="utf-8")

    # 当天已发出过可执行指令（LONG/SHORT）时，不再用后续 FLAT 覆盖，
    # 保证日终结算的是当天真正建议过的那一笔，而不是最后一小时的观望。
    rows = ledger.load()
    prev = next((r for r in rows if r.get("date") == plan["date"]), None)
    if not (prev and prev.get("action") in ("LONG", "SHORT") and plan["action"] == "FLAT"):
        rows = [r for r in rows if r.get("date") != plan["date"]]
        rows.append(plan)
        ledger.save(rows)

    # 逐小时流水另存一份，供下一次决策读取
    ledger.append_intraday({
        "date": plan["date"], "ts": plan["ts"], "action": plan["action"],
        "entry_low": plan.get("entry_low"), "entry_high": plan.get("entry_high"),
        "stop": plan.get("stop"), "tp": plan.get("tp"),
        "leverage": plan.get("leverage"), "price_at_issue": plan.get("price_at_issue"),
        "source": plan.get("source"), "reason": (plan.get("reason") or "")[:200],
    })

    subject = f"{cfg['mail']['subject_prefix']}{snap['today']} {plan['ts']} "
    if plan["action"] == "FLAT":
        subject += "空仓"
    else:
        subject += f"{ACTION_CN[plan['action']]} {plan['entry_low']}~{plan['entry_high']} {plan['leverage']}x"

    result = {"html": str(path), "subject": subject, "action": plan["action"],
              "source": plan.get("source"), "sent": False, "settled": len(settled)}
    if use_mail:
        ok, msg = mailer.send_html(subject, html)
        result["sent"] = ok
        result["mail_message"] = msg
    return result