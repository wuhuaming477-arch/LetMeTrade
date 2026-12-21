# -*- coding: utf-8 -*-
"""风控：校验 AI 指令、计算仓位、生成交易所价格。

原则：AI 只能收窄风险，不能放大。所有数值最终由这里的规则裁剪后才允许下单。
"""

from __future__ import annotations

import math


def _f(v, default=None):
    try:
        return float(v)
    except (TypeError, ValueError):
        return default


def _price_decimals(price: float) -> int:
    # enough decimals for low-price coins (e.g. 0.00001234)
    if price <= 0:
        return 2
    s = f"{price:.12f}".rstrip("0").rstrip(".")
    if "." in s:
        return min(10, max(2, len(s.split(".")[1]) + 2))
    return 2


def _rpx(v: float, price: float) -> float:
    d = _price_decimals(price)
    return round(float(v), d)


def validate_plan(plan: dict, price: float, cfg: dict) -> tuple[dict | None, str]:
    """校验并规范化 AI 计划，返回 (规范化计划, 拒绝原因)。"""
    r = cfg["risk"]
    action = str(plan.get("action") or "").upper()
    if action not in ("LONG", "SHORT", "FLAT"):
        return None, "action 必须是 LONG / SHORT / FLAT"

    out = dict(plan)
    out["action"] = action
    if action == "FLAT":
        return out, ""

    elo = _f(plan.get("entry_low"))
    ehi = _f(plan.get("entry_high"))
    stop = _f(plan.get("stop"))
    tp = _f(plan.get("tp"))
    if None in (elo, ehi, stop, tp):
        return None, "入场区/止损/止盈缺失或非数字"
    if not (0 < elo <= ehi):
        return None, "entry_low 必须 > 0 且 <= entry_high"

    tol = float(cfg["execution"].get("entry_zone_tolerance_pct") or 1.5) / 100
    if abs(elo / price - 1) > tol or abs(ehi / price - 1) > tol:
        return None, f"入场区偏离现价超过 {tol * 100:.1f}%"

    mid = (elo + ehi) / 2
    dist_pct = abs(mid - stop) / mid * 100
    if dist_pct < float(r["min_stop_pct"]):
        return None, f"止损距离 {dist_pct:.2f}% 小于 {r['min_stop_pct']}%"
    if dist_pct > float(r["max_stop_pct"]):
        return None, f"止损距离 {dist_pct:.2f}% 大于 {r['max_stop_pct']}%"

    # reject suspicious rounded-to-same-price values for low-priced coins
    if price < 1:
        tickish = 10 ** (-_price_decimals(price))
        if abs(tp - stop) <= tickish:
            return None, "止损/止盈价格过于接近（疑似小数位被截断）"
        if action == "LONG" and (abs(tp - elo) <= tickish or abs(elo - stop) <= tickish):
            return None, "多头止损/止盈与入场价过近（疑似小数位被截断）"
        if action == "SHORT" and (abs(stop - ehi) <= tickish or abs(ehi - tp) <= tickish):
            return None, "空头止损/止盈与入场价过近（疑似小数位被截断）"

    if action == "LONG":
        if not (stop < price * 0.998 and tp > price * 1.002):
            return None, "多头止损必须低于现价、止盈必须高于现价（含 0.2% 缓冲）"
        if not (stop < elo and tp > ehi):
            return None, "多头止损/止盈与入场区顺序不符"
    else:
        if not (stop > price * 1.002 and tp < price * 0.998):
            return None, "空头止损必须高于现价、止盈必须低于现价（含 0.2% 缓冲）"
        if not (stop > ehi and tp < elo):
            return None, "空头止损/止盈与入场区顺序不符"

    rr = abs(tp - mid) / abs(mid - stop)
    if rr < float(r["min_rr"]):
        return None, f"盈亏比 {rr:.2f} 低于 {r['min_rr']}"

    lev = int(max(1, min(int(r["max_leverage"]), int(_f(plan.get("leverage"), 1) or 1))))
    risk_pct = _f(plan.get("risk_pct"), r["risk_pct_per_trade"])
    risk_pct = max(0.1, min(float(r["risk_pct_per_trade"]), risk_pct))

    hold = _f(plan.get("hold_hours"))
    out.update({
        "entry_low": _rpx(elo, price), "entry_high": _rpx(ehi, price),
        "stop": _rpx(stop, price), "tp": _rpx(tp, price),
        "leverage": lev, "risk_pct": round(risk_pct, 2),
        "rr": round(rr, 2), "stop_dist_pct": round(dist_pct, 2),
        "hold_hours": (round(hold, 1) if hold is not None and 0 < hold <= 72 else None),
        "confidence": round(max(0.0, min(1.0, _f(plan.get("confidence"), 0) or 0)), 2),
    })
    return out, ""


def position_size(equity: float, entry: float, stop: float, risk_pct: float,
                  leverage: int, filters: dict, max_notional_pct: float) -> dict | None:
    """按权益风险反推数量：qty = 权益 × 风险% ÷ 止损距离。"""
    if equity <= 0 or entry <= 0 or abs(entry - stop) <= 0:
        return None
    risk_usdt = equity * risk_pct / 100
    qty = risk_usdt / abs(entry - stop)

    notional_cap = equity * max(float(max_notional_pct), 100.0) / 100
    margin_cap = equity * max(leverage, 1) * 0.98
    qty = min(qty, notional_cap / entry, margin_cap / entry)

    step = float(filters.get("step") or 0.001)
    qty = math.floor(qty / step) * step
    qty = round(qty, 8)
    if qty <= 0:
        return None
    if qty < float(filters.get("min_qty") or 0):
        return None
    notional = qty * entry
    if notional < float(filters.get("min_notional") or 0):
        return None
    return {
        "qty": qty,
        "notional": round(notional, 2),
        "risk_usdt": round(qty * abs(entry - stop), 2),
        "margin_usdt": round(notional / max(leverage, 1), 2),
    }


def compound_risk(base_pct: float, equity: float, baseline: float,
                  factor: float = 1.0, cap: float | None = None) -> float:
    """复利加仓：权益高于基准时按比例放大单笔风险，回撤时自动降回基准。

    baseline 取账户首笔权益快照（或当日起始权益），避免亏损后继续放大下注。
    """
    base = float(base_pct)
    if baseline <= 0 or equity <= 0:
        return base
    growth = max(0.0, float(equity) / float(baseline) - 1.0)
    out = base * (1.0 + max(0.0, float(factor)) * growth)
    if cap is not None:
        out = min(out, float(cap))
    return round(out, 2)


def stop_far_enough(stop: float, mark: float, side: str, min_gap_pct: float = 0.15) -> bool:
    """保护单价格不能贴着现价，否则会立即触发。"""
    if side == "LONG":
        return stop < mark * (1 - min_gap_pct / 100)
    return stop > mark * (1 + min_gap_pct / 100)
