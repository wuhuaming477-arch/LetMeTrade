# -*- coding: utf-8 -*-
"""报告流水线：采集 → 三周期打分 → AI/规则整理 → HTML → 邮件。"""

from __future__ import annotations

import datetime as dt
import json
import re
from pathlib import Path

import numpy as np

from . import ai, config, datasource, mailer, report_html, score

ROOT = config.ROOT
OUTBOX = ROOT / "outbox"


def session_label(now: dt.datetime | None = None) -> str:
    now = now or dt.datetime.now()
    if now.weekday() >= 5:
        return "休市（周末）"
    t = now.time()
    if t < dt.time(9, 15):
        return "盘前"
    if t < dt.time(9, 30):
        return "集合竞价"
    if t <= dt.time(11, 30) or dt.time(13, 0) <= t <= dt.time(15, 0):
        return "交易中"
    if t < dt.time(13, 0):
        return "午间休市"
    return "已收盘"


def build_snapshot(cfg: dict, symbols: list[str] | None = None, breadth: bool = False) -> dict:
    """采集指数 + 篮子内每只标的的三周期数据。"""
    syms = symbols or cfg.get("basket") or cfg["watchlist"]
    cap = cfg["capital"]
    now = dt.datetime.now()

    # 先批量预热快照缓存，减少后续重复请求
    try:
        datasource.quotes(syms + ["sh000001", "sh000688", "sz399006"])
    except Exception:
        pass

    index = {}
    for code, label in (("sh000001", "上证指数"), ("sh000688", "科创50"), ("sz399006", "创业板指")):
        try:
            q = datasource.quote(code)
            index[label] = {
                "code": code,
                "price": q.get("price"),
                "pct_chg": q.get("pct_chg"),
                "amount": q.get("amount"),
            }
        except Exception:
            index[label] = {"code": code, "price": None, "pct_chg": None}

    items = []
    for i, sym in enumerate(syms):
        try:
            a = score.build_advice(sym, cap, include_market_ref=(i == 0))
            items.append(a)
        except Exception as e:
            items.append({"symbol": datasource.display_code(sym), "error": str(e)})

    market = {}
    if breadth:
        try:
            market["breadth"] = datasource.breadth()
        except Exception as e:
            market["breadth"] = {"available": False, "error": str(e)}

    return {
        "generated_at": now.strftime("%Y-%m-%d %H:%M:%S"),
        "session": session_label(now),
        "capital": cap,
        "index": index,
        "items": items,
        "market": market,
        "limits": cfg["risk"],
    }


def _avg(scores: list[dict], key: str):
    vals = [s["score"] for s in scores if s.get("score") is not None]
    if not vals:
        return None, 0
    return round(float(np.mean(vals)), 4), len(vals)


def aggregate(snapshot: dict) -> dict:
    """把篮子内各标的的分数等权聚合为组合层面的三周期分数。"""
    vals = {"short": [], "mid": [], "long": []}
    for it in snapshot["items"]:
        if it.get("error"):
            continue
        for s in it.get("scores", []):
            if s["key"] in vals and s.get("score") is not None:
                vals[s["key"]].append(s)
    out = {}
    for k, lst in vals.items():
        sc, n = _avg(lst, k)
        conf = round(float(np.mean([x.get("confidence") or 0 for x in lst])), 4) if lst else 0.0
        out[k] = {"score": sc, "direction": score.direction(sc), "confidence": conf, "n": n}
    return out


def _pct_for(score_value: float | None, max_pct: float) -> int:
    """按分数线性映射仓位：-0.35 以下 0，+0.35 以上给满。"""
    if score_value is None:
        return 0
    ratio = max(0.0, min(1.0, (score_value + 0.35) / 0.7))
    return int(round(max_pct * ratio))


def rule_decision(snapshot: dict) -> dict:
    agg = aggregate(snapshot)
    cap = snapshot["capital"]
    lim = snapshot["limits"]
    sh = _pct_for(agg["short"]["score"], lim["short_max_pct"])
    mid = _pct_for(agg["mid"]["score"], lim["mid_max_pct"])
    lo = _pct_for(agg["long"]["score"], lim["long_max_pct"])

    stances = {}
    for k, label in (("short", "短线(1~3日)"), ("mid", "中线(1~3月)"), ("long", "长线(6~12月)")):
        a = agg[k]
        if a["score"] is None:
            txt = "数据不足，暂不参与"
        elif a["score"] > 0.35:
            txt = "趋势偏强，可按计划分段参与"
        elif a["score"] > 0.15:
            txt = "偏强但未确认，回踩再买、不追高"
        elif a["score"] >= -0.15:
            txt = "震荡，等待方向选择，只做小仓位试探"
        elif a["score"] >= -0.35:
            txt = "偏弱，控制仓位、以观察为主"
        else:
            txt = "趋势向下，空仓等待，A股无法做空"
        stances[k] = {"stance": txt, "score": a["score"], "direction": a["direction"],
                      "confidence": a["confidence"], "position_pct": {"short": sh, "mid": mid, "long": lo}[k]}

    # 选股：按三周期均值排序，取前 3 只给出参与建议
    ranked = []
    for it in snapshot["items"]:
        if it.get("error"):
            continue
        vals = [s["score"] for s in it.get("scores", []) if s.get("score") is not None]
        if not vals:
            continue
        ranked.append((float(np.mean(vals)), it))
    ranked.sort(key=lambda x: -x[0])

    total = sh + mid + lo
    picks = []
    picked = ranked[:3]
    for i, (avg, it) in enumerate(picked):
        plan = it["plan"]
        row = plan["mid"]["rows"][0]
        action = "分批买入" if avg > 0.15 else ("观察" if avg >= -0.15 else "暂不参与")
        weight = round(total / max(1, len(picked)), 1) if avg > -0.15 else 0.0
        picks.append({
            "code": it["symbol"],
            "name": it["name"],
            "action": action,
            "zone": row["zone"],
            "stop": plan["levels"]["s1"] - plan["atr"],
            "target": plan["levels"]["r1"],
            "weight_pct": weight,
            "why": f"综合分 {avg:+.2f}，短线 {it['scores'][0]['direction']}、中线 {it['scores'][1]['direction']}、长线 {it['scores'][2]['direction']}",
        })

    risks = [
        "A股 T+1，当日买入次日才能卖出，短线计划需预留被套一天的风险。",
        "科创50 与半导体板块波动显著高于主板，单日 ±5% 属常态，务必按档位分批。",
        "涨跌停时可能无法按止损价成交，止损价不是保证成交价。",
    ]
    if agg["long"]["score"] is not None and agg["long"]["score"] < -0.15:
        risks.append("长线分数为负，任何加仓都应视为逆势接刀，单笔不超过计划仓位的一档。")

    return {
        "source": "rule",
        "summary": (
            f"组合层面短线 {agg['short']['direction']}（{_fmt(agg['short']['score'])}）、"
            f"中线 {agg['mid']['direction']}（{_fmt(agg['mid']['score'])}）、"
            f"长线 {agg['long']['direction']}（{_fmt(agg['long']['score'])}）。"
            f"建议总仓位约 {total}%，其余 {max(0, 100 - total)}% 保持现金。"
        ),
        "short": stances["short"],
        "mid": stances["mid"],
        "long": stances["long"],
        "picks": picks,
        "risks": risks,
        "aggregate": agg,
    }


def _fmt(v) -> str:
    return "数据不足" if v is None else f"{v:+.2f}"


def _clean_json(text: str):
    t = text.strip()
    t = re.sub(r"^```(?:json)?", "", t).strip()
    t = re.sub(r"```$", "", t).strip()
    start, end = t.find("{"), t.rfind("}")
    if start >= 0 and end > start:
        t = t[start : end + 1]
    return json.loads(t)


def ai_or_rule(snapshot: dict, use_ai: bool = True) -> dict:
    base = rule_decision(snapshot)
    if not use_ai or not ai.enabled():
        return base
    try:
        data = ai.ask(build_prompt(snapshot, base))
        # 校验必需字段，缺失的用规则结果补齐
        for k in ("summary", "short", "mid", "long", "picks", "risks"):
            if k not in data:
                data[k] = base[k]
        data["source"] = "ai:" + str(ai.model())
        return data
    except Exception as e:
        base["risks"] = list(base["risks"]) + [f"AI 调用失败，已回退规则引擎：{e}"]
        base["source"] = "rule(fallback)"
        return base


def build_prompt(snapshot: dict, base: dict) -> str:
    lines = [
        "你是A股科技板块的量化研究助理。请只根据下面给出的、由程序计算好的指标数据做判断，",
        "不要编造任何未提供的数据；输出必须是严格的 JSON，不要 markdown 代码块。",
        "",
        f"时间：{snapshot['generated_at']}（{snapshot['session']}）  本金：{snapshot['capital']} 元",
        "风控上限：短线≤{}%、中线≤{}%、长线≤{}%，现金≥{}%".format(
            snapshot["limits"]["short_max_pct"], snapshot["limits"]["mid_max_pct"],
            snapshot["limits"]["long_max_pct"], snapshot["limits"]["cash_min_pct"],
        ),
        "",
        "## 指数",
    ]
    for k, v in snapshot["index"].items():
        lines.append(f"- {k}: {v.get('price')} ({v.get('pct_chg')}%)")
    if snapshot.get("market", {}).get("breadth", {}).get("available"):
        b = snapshot["market"]["breadth"]
        lines.append(f"- 涨跌家数: 上涨{b['up']} 下跌{b['down']} 涨停{b['limit_up']} 跌停{b['limit_down']}")

    lines += ["", "## 标的（三周期分数 + 关键位）"]
    for it in snapshot["items"]:
        if it.get("error"):
            lines.append(f"- {it['symbol']}: 数据不可用（{it['error']}）")
            continue
        q = it["quote"]
        lv = it["levels"]
        sc = {s["key"]: s for s in it["scores"]}
        lines.append(
            f"- {it['symbol']} {it['name']} 现价{q.get('price')} 涨跌{q.get('pct_chg')}% "
            f"换手{q.get('turnover')}% 量比{q.get('vol_ratio')} "
            f"ATR{lv['atr_pct']}% | 短线{sc['short']['score']} 中线{sc['mid']['score']} 长线{sc['long']['score']} "
            f"| 支撑{lv['supports'][0]['price'] if lv['supports'] else '-'} "
            f"阻力{lv['resistances'][0]['price'] if lv['resistances'] else '-'} "
            f"| 计划仓位 短{it['plan']['short']['amount']} 中{it['plan']['mid']['amount']} 长{it['plan']['long']['amount']}"
        )
    lines += [
        "",
        "## 规则引擎结论（可参考，但不强制）",
        f"- 短线 {base['short']['direction']} {base['short']['score']} -> 建议仓位 {base['short']['position_pct']}%",
        f"- 中线 {base['mid']['direction']} {base['mid']['score']} -> 建议仓位 {base['mid']['position_pct']}%",
        f"- 长线 {base['long']['direction']} {base['long']['score']} -> 建议仓位 {base['long']['position_pct']}%",
        "",
        "## 输出 JSON 结构",
        "{",
        '  "summary": "一段150字以内总述，含总仓位与现金",',
        '  "short": {"stance":"一句话操作口径","score":0.0,"direction":"看多/偏多/中性震荡/偏空/看空","position_pct":0},',
        '  "mid": {...同 short...},',
        '  "long": {...同 short...},',
        '  "picks": [{"code":"588000","name":"科创50ETF","action":"分批买入/观察/暂不参与","zone":[买低,买高],"stop":0.0,"target":0.0,"weight_pct":0.0,"why":"一句话理由"}],',
        '  "risks": ["风险1","风险2","风险3"]',
        "}",
        "要求：position_pct 为整数且不超过风控上限；picks 只从上面标的里选，最多 3 只；全部中文。",
    ]
    return "\n".join(lines)


def run(
    cfg: dict | None = None,
    use_mail: bool = False,
    out: str | None = None,
    use_ai: bool = True,
    symbols: list[str] | None = None,
    breadth: bool = False,
) -> dict:
    cfg = cfg or config.load()
    snap = build_snapshot(cfg, symbols, breadth)
    decision = ai_or_rule(snap, use_ai)
    html = report_html.render(snap, decision)

    OUTBOX.mkdir(parents=True, exist_ok=True)
    stamp = dt.datetime.now().strftime("%Y%m%d_%H%M")
    path = Path(out) if out else OUTBOX / f"report_{stamp}.html"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(html, encoding="utf-8")

    subject = f"{cfg['mail']['subject_prefix']}{dt.datetime.now():%Y-%m-%d} 科创50/科技 三周期观点"
    result = {"html": str(path), "subject": subject, "source": decision.get("source"), "sent": False}
    if use_mail:
        ok, msg = mailer.send_html(subject, html, cfg)
        result["sent"] = ok
        result["mail_message"] = msg
    return result