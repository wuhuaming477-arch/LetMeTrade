# -*- coding: utf-8 -*-
"""三周期打分、操作计划与仓位建议（纯规则引擎，无方向偏向）。"""

from __future__ import annotations

import math

import numpy as np

from . import config, datasource, indicators, levels

HORIZON_SPEC = {
    "short": {"label": "短线(1~3日)", "tf": {"30m": 0.35, "60m": 0.35, "daily": 0.30}},
    "mid": {"label": "中线(1~3月)", "tf": {"weekly": 0.60, "daily": 0.40}},
    "long": {"label": "长线(6~12月)", "tf": {"monthly": 0.60, "weekly": 0.40}},
}

TF_ORDER = ("30m", "60m", "daily", "weekly", "monthly")


def direction(score: float | None) -> str:
    if score is None:
        return "数据不足"
    if score > 0.35:
        return "看多"
    if score > 0.15:
        return "偏多"
    if score >= -0.15:
        return "中性震荡"
    if score >= -0.35:
        return "偏空"
    return "看空"


def _tf_df(symbol: str, tf: str):
    if tf in ("30m", "60m"):
        return datasource.minute(symbol, tf[:-1])
    d = datasource.daily(symbol)
    if tf == "daily":
        return d
    if tf == "weekly":
        return datasource.resample(d, "W-FRI")
    if tf == "monthly":
        return datasource.resample(d, "ME")
    raise ValueError(tf)


def collect(symbol: str) -> tuple[dict, list[str]]:
    """采集五个周期的微观指标，返回 ({tf: 指标列表}, 缺口说明)。"""
    out, missing = {}, []
    for tf in TF_ORDER:
        try:
            sigs = indicators.compute(_tf_df(symbol, tf), tf)
            out[tf] = sigs
            lack = [s["name"].split(" @")[0] for s in sigs if s["status"] != "ok"]
            if lack:
                missing.append(f"{tf} 样本不足: {', '.join(lack)}")
        except Exception as e:
            out[tf] = []
            missing.append(f"{tf}: {e}")
    return out, missing


def _clip(x: float) -> float:
    return float(max(-1.0, min(1.0, x)))


def horizon_score(key: str, tf_sigs: dict, lv: dict) -> dict:
    spec = HORIZON_SPEC[key]
    comps, expected, available, used_sigs = [], 0, 0, []
    tf_detail = {}
    for tf, w in spec["tf"].items():
        sigs = tf_sigs.get(tf) or []
        expected += len(indicators.NAMES)
        score, cov, n = indicators.weighted_score(sigs)
        available += n
        tf_detail[tf] = {"score": score, "coverage": cov, "n": n}
        if score is not None:
            comps.append((score, w))
        used_sigs.extend(sigs)

    if not comps:
        return {
            "key": key,
            "label": spec["label"],
            "score": None,
            "direction": "数据不足",
            "coverage": 0.0,
            "consistency": 0.0,
            "confidence": 0.0,
            "n": 0,
            "tfs": tf_detail,
        }

    wsum = sum(w for _, w in comps)
    base = sum(s * w for s, w in comps) / wsum
    coverage = available / expected if expected else 0.0

    # 结构补充项：中线看 30 日区间位置，长线看 52 周区间位置
    extra, extra_src = None, None
    if key == "mid":
        h = next((x for x in lv.get("horizons", []) if x.get("days") == 30), None)
        if h and h.get("range_pos") is not None:
            extra, extra_src = _clip((h["range_pos"] - 0.5) * 2), "30日区间位置"
    elif key == "long":
        h = next((x for x in lv.get("horizons", []) if x.get("days") == 365), None)
        if h and h.get("range_pos") is not None:
            extra, extra_src = _clip((h["range_pos"] - 0.5) * 2), "52周区间位置"

    score = round(base, 4)
    if extra is not None:
        score = round(base * 0.75 + extra * 0.25, 4)

    d = int(np.sign(score)) if abs(score) > 0.05 else 0
    cons = indicators.consistency(used_sigs, d) if d != 0 else 0.5
    conf = coverage * cons
    if coverage < 0.6:
        conf *= 0.5

    return {
        "key": key,
        "label": spec["label"],
        "score": score,
        "direction": direction(score),
        "coverage": round(coverage, 4),
        "consistency": round(cons, 4),
        "confidence": round(conf, 4),
        "n": available,
        "extra": None if extra is None else {"name": extra_src, "score": round(extra, 4)},
        "tfs": tf_detail,
    }


def _top_signals(tf_sigs: dict, k: int = 6):
    items = []
    for tf, sigs in tf_sigs.items():
        for s in sigs:
            if s["status"] == "ok" and s["signal"] is not None and s["weight"] > 0.45:
                items.append(
                    {
                        "tf": tf,
                        "name": s["name"],
                        "value": s["value"],
                        "unit": s["unit"],
                        "signal": s["signal"],
                        "contrib": s["signal"] * s["weight"],
                    }
                )
    bull = sorted(items, key=lambda x: -x["contrib"])[:k]
    bear = sorted(items, key=lambda x: x["contrib"])[:k]
    return bull, bear


def _lots(amount: float, price: float) -> int:
    """A 股 1 手 = 100 股。"""
    if price <= 0:
        return 0
    return int(amount / price // 100) * 100


def build_plan(price: float, lv: dict, scores: dict, capital: float, cfg: dict) -> dict:
    atr = lv.get("atr_1d") or price * 0.03
    supports = lv.get("supports") or []
    resistances = lv.get("resistances") or []
    s1 = supports[0]["price"] if supports else lv.get("low_20", price * 0.95)
    s2 = supports[1]["price"] if len(supports) > 1 else s1 - atr
    r1 = resistances[0]["price"] if resistances else lv.get("high_20", price * 1.05)
    r2 = resistances[1]["price"] if len(resistances) > 1 else r1 + atr
    r3 = resistances[2]["price"] if len(resistances) > 2 else r2 + atr
    h20 = lv.get("high_20") or price * 1.03
    h5 = lv.get("high_5") or h20
    low52 = lv.get("low_52w") or (lv.get("horizons") or [{}])[0].get("low") or price * 0.7
    hi52 = lv.get("high_52w") or r3
    hi_all = lv.get("high_all") or hi52
    # 长线目标：最近阻力、52 周高点、历史高点（均来自实际K线）
    long_targets = sorted({round(r3, 2), round(hi52, 2), round(hi_all, 2)})

    risk = cfg["risk"]
    cap_short = capital * risk["short_max_pct"] / 100
    cap_mid = capital * risk["mid_max_pct"] / 100
    cap_long = capital * risk["long_max_pct"] / 100

    def _weights(key, bull, bear, neutral):
        """按该周期方向调整分批权重：看多前置、看空后置。"""
        s = (scores.get(key) or {}).get("score")
        if s is None:
            return neutral
        if s > 0.15:
            return bull
        if s < -0.15:
            return bear
        return neutral

    w_short = _weights("short", [0.6, 0.4], [0.75, 0.25], [0.5, 0.5])
    w_mid = _weights("mid", [0.4, 0.35, 0.25], [0.2, 0.4, 0.4], [0.3, 0.35, 0.35])
    w_long = _weights("long", [0.4, 0.3, 0.2, 0.1], [0.15, 0.35, 0.3, 0.2], [0.3, 0.3, 0.25, 0.15])

    def row(name, lo, hi, amount, stop, targets, note):
        mid = (lo + hi) / 2
        risk_pct = abs(mid - stop) / mid * 100 if stop else None
        return {
            "name": name,
            "zone": [round(lo, 2), round(hi, 2)],
            "amount": round(amount, 0),
            "shares": _lots(amount, mid),
            "lot_cost": round(mid * 100, 0),
            "stop": round(stop, 2) if stop else None,
            "risk_pct": None if risk_pct is None else round(risk_pct, 2),
            "max_loss": round(amount * risk_pct / 100, 0) if risk_pct else None,
            "targets": [round(t, 2) for t in sorted(set(targets))],
            "note": note,
        }

    # 短线突破位：20 日高点太远时改用 5 日高点，避免给出 1~3 天到不了的价位
    brk = h20 if h20 <= price * 1.06 else h5
    if brk <= price:
        brk = price * 1.02
    brk_note = (
        f"突破 20 日高点 {h20:.2f} 且量比 >1.2 才有效"
        if brk == h20
        else f"20 日高点 {h20:.2f} 太远，改用 5 日高点 {brk:.2f}，需放量站稳"
    )

    short_rows = [
        row(
            "回踩支撑",
            s1 - 0.25 * atr,
            s1 + 0.25 * atr,
            cap_short * w_short[0],
            s1 - 1.0 * atr,
            [r1, r1 + 0.5 * atr],
            f"支撑 {s1:.2f}（{supports[0]['touches'] if supports else '?'} 次触碰）附近止跌再买",
        ),
        row(
            "放量突破",
            brk,
            brk * 1.008,
            cap_short * w_short[1],
            brk - 0.6 * atr,
            [r1, r2],
            brk_note,
        ),
    ]

    mid_rows = [
        row("第1档", s1 - 0.3 * atr, s1 + 0.3 * atr, cap_mid * w_mid[0], s1 - 2.4 * atr, [r1, r2, r3], "支撑带上沿，轻仓试探"),
        row("第2档", s1 - 1.15 * atr, s1 - 0.65 * atr, cap_mid * w_mid[1], s1 - 2.4 * atr, [r1, r2, r3], "跌破支撑后 1 倍 ATR 的第二个接货区"),
        row("第3档", s1 - 1.85 * atr, s1 - 1.35 * atr, cap_mid * w_mid[2], s1 - 2.4 * atr, [r1, r2, r3], "深度回撤区，只在放量长下影时执行"),
    ]

    l4 = min(low52, s1 - 2.6 * atr)
    l4_half = max(0.3 * atr, l4 * 0.01)
    s_long = (scores.get("long") or {}).get("score")
    base_note = "当前位置即建底仓" if (s_long or 0) > -0.15 else "仅试探性底仓：长线方向偏空，主力仓位留给下方档位"
    long_rows = [
        row("第1档", s1 - 0.3 * atr, s1 + 0.3 * atr, cap_long * w_long[0], 0, long_targets, base_note),
        row("第2档", s1 - 1.3 * atr, s1 - 0.7 * atr, cap_long * w_long[1], 0, long_targets, "再跌 1 倍 ATR 加一档"),
        row("第3档", s1 - 2.3 * atr, s1 - 1.7 * atr, cap_long * w_long[2], 0, long_targets, "深水区，需情绪极度悲观配合"),
        row("第4档", l4 - l4_half, l4 + l4_half, cap_long * w_long[3], 0, long_targets, f"52 周低点 {low52:.2f} 附近，仅极端行情触发"),
    ]

    alloc = {
        "short": round(cap_short, 0),
        "mid": round(cap_mid, 0),
        "long": round(cap_long, 0),
        "cash": round(capital - cap_short - cap_mid - cap_long, 0),
        "total_pct": round((cap_short + cap_mid + cap_long) / capital * 100, 1),
    }

    short_risk = sum(r["max_loss"] or 0 for r in short_rows)
    mid_risk = sum(r["max_loss"] or 0 for r in mid_rows)

    all_rows = short_rows + mid_rows + long_rows
    zero = [r for r in all_rows if r["shares"] == 0]
    warnings = []
    if zero:
        costs = [r["lot_cost"] for r in zero]
        warnings.append(
            f"{len(zero)}/{len(all_rows)} 档预算不足 1 手（单手约 {min(costs):,.0f}~{max(costs):,.0f} 元），"
            "该标的单手门槛高于单档预算；可改用同标的 ETF 或提高单档金额。"
        )

    return {
        "capital": capital,
        "atr": round(atr, 2),
        "atr_pct": round(atr / price * 100, 2),
        "short": {"rows": short_rows, "amount": alloc["short"], "risk_budget_pct": risk["short_risk_pct"]},
        "mid": {"rows": mid_rows, "amount": alloc["mid"], "risk_budget_pct": risk["mid_risk_pct"]},
        "long": {"rows": long_rows, "amount": alloc["long"]},
        "alloc": alloc,
        "risk_total": round(short_risk + mid_risk, 0),
        "warnings": warnings,
        "levels": {"s1": round(s1, 2), "s2": round(s2, 2), "r1": round(r1, 2), "r2": round(r2, 2), "r3": round(r3, 2)},
    }


def build_advice(symbol: str, capital: float | None = None, include_market_ref: bool = True) -> dict:
    cfg = config.load()
    cap = float(capital or cfg["capital"])

    q = datasource.quote(symbol)
    d = datasource.daily(symbol)
    lv = levels.analyze(d, price=q.get("price"))
    if lv.get("status") != "ok":
        raise datasource.DataUnavailable("日线样本不足，无法计算支撑阻力")

    tf_sigs, missing = collect(symbol)
    scores = [horizon_score(k, tf_sigs, lv) for k in ("short", "mid", "long")]
    score_map = {s["key"]: s for s in scores}

    plan = build_plan(float(q["price"]), lv, score_map, cap, cfg)
    bull, bear = _top_signals(tf_sigs)

    refs = {}
    if include_market_ref:
        try:
            idx_q = datasource.quotes(["sh000001", "sh000300", "sz399006"])
            for code, label in (("sh000001", "上证指数"), ("sh000300", "沪深300"), ("sz399006", "创业板指")):
                if code in idx_q:
                    refs[label] = idx_q[code].get("pct_chg")
        except Exception:
            pass

    return {
        "symbol": datasource.display_code(symbol),
        "full_symbol": datasource.full_symbol(symbol),
        "name": q.get("name"),
        "as_of": q.get("time"),
        "quote": q,
        "levels": lv,
        "scores": scores,
        "plan": plan,
        "bull": bull,
        "bear": bear,
        "market_ref": refs,
        "missing": missing,
        "disclaimer": "本报告由程序化指标自动生成，仅供研究参考，不构成投资建议。A 股 T+1 且无程序化下单能力，请自行决策并控制仓位。",
    }