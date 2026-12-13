# -*- coding: utf-8 -*-
"""每日唯一交易指令：结算昨日 → 采集 → AI 决策 → 固定模板 HTML → 邮件。

纪律约定
  1. 每天只输出一个动作：HOLD（持仓不动）/ BUY / SELL / SWITCH（转仓：卖 A 买 B）
  2. 指令带明确价格区间与股数，A股按 100 股整数倍、T+1 约束
  3. 次日开盘先核对昨日指令是否触价：未触及即视为未交易，持仓不变
  4. 所有价格、股数在服务端二次校验，模型输出不合规即降级为 HOLD
"""

from __future__ import annotations

import datetime as dt

import numpy as np

from . import ai, config, daily_html, datasource, macro, mailer, news, portfolio, score

ROOT = config.ROOT

# 东方财富平台可交易的保守型资产池（货币/国债/黄金/红利/宽基）
SAFE_POOL = [
    ("518880", "黄金ETF"),
    ("511010", "国债ETF"),
    ("511880", "银华日利ETF"),
    ("512890", "红利低波ETF"),
    ("510300", "沪深300ETF"),
]

ACTION_CN = {"HOLD": "持仓不动", "BUY": "买入", "SELL": "卖出", "SWITCH": "转仓"}


def today_str() -> str:
    return dt.date.today().isoformat()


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


# ---------------------------------------------------------------- 结算

def _leg_touch(low: float, high: float, lo: float, hi: float,
               open_px: float | None, side: str) -> tuple[bool, float]:
    """单腿触价判断：指令区间与当日[low, high]有交集即视为可成交。

    成交价取当日开盘价，并夹在指令区间内（限价单不会比区间更差）。
    """
    if not (low <= hi and high >= lo):
        return False, 0.0
    ref = open_px if open_px else (lo + hi) / 2
    if side == "BUY":
        return True, min(max(ref, lo), hi)
    return True, max(min(ref, hi), lo)


def _touch(ins: dict, high: float, low: float, open_px: float | None) -> tuple[bool, float]:
    lo, hi = float(ins["price_low"]), float(ins["price_high"])
    return _leg_touch(low, high, lo, hi, open_px, "BUY" if ins["action"] == "BUY" else "SELL")


def _settle_one(ins: dict, high: float, low: float, open_px: float | None, check_date: str) -> dict:
    touched, fill = _touch(ins, high, low, open_px)
    rec = {"instruction": ins, "touched": touched, "fill": fill, "date": ins["date"],
           "check_high": high, "check_low": low}
    if not touched:
        portfolio.mark(ins["id"], "missed", check_date, high, low, note="未触及指令区间，视为当日未交易")
        rec["status"] = "missed"
        return rec
    if ins["action"] == "BUY":
        shares = float(ins["shares"] or 0)
        portfolio.apply_buy(ins["symbol"], ins["name"], shares, fill, check_date)
        portfolio.add_trade(check_date, ins["symbol"], ins["name"], "BUY", fill, shares, ins["id"])
        portfolio.mark(ins["id"], "filled", check_date, high, low, fill, note="已触价，按限价成交")
        rec["status"] = "filled"
        rec["shares"] = shares
    else:
        want = float(ins["shares"] or 0)
        sold = portfolio.apply_sell(ins["symbol"], want, fill, check_date)
        if sold <= 0:
            portfolio.mark(ins["id"], "blocked_t1", check_date, high, low, fill, note="触价但无可卖数量（T+1 锁定）")
            rec["status"] = "blocked_t1"
            rec["shares"] = 0
        else:
            portfolio.add_trade(check_date, ins["symbol"], ins["name"], "SELL", fill, sold, ins["id"])
            portfolio.mark(ins["id"], "filled", check_date, high, low, fill, note="已触价，按限价成交")
            rec["status"] = "filled"
            rec["shares"] = sold
    return rec


def _settle_switch(ins: dict, sell_ohlc: tuple, buy_ohlc: tuple, check_date: str) -> dict:
    """转仓结算：卖腿与买腿分别按当日最高/最低判断是否落入各自价格区间。

    两腿都成交 → executed；只有卖腿成交 → sold_only；卖腿未成交 → missed。
    """
    s_high, s_low, s_open = sell_ohlc
    b_high, b_low, b_open = buy_ohlc
    s_touched, s_fill = _leg_touch(s_low, s_high, float(ins["sell_price_low"]),
                                   float(ins["sell_price_high"]), s_open, "SELL")
    b_touched, b_fill = _leg_touch(b_low, b_high, float(ins["buy_price_low"]),
                                   float(ins["buy_price_high"]), b_open, "BUY")
    rec = {"instruction": ins, "date": ins["date"], "status": "",
           "sell_touched": s_touched, "buy_touched": b_touched,
           "sell_fill": s_fill, "buy_fill": b_fill,
           "check_high": s_high, "check_low": s_low, "touched": s_touched and b_touched,
           "fill": s_fill}

    if not s_touched:
        portfolio.mark(ins["id"], "missed", check_date, s_high, s_low, note="卖腿未触及区间，买腿不执行，当日未交易")
        rec["status"] = "missed"
        return rec

    want_sell = float(ins["sell_shares"] or 0)
    sold = portfolio.apply_sell(ins["sell_symbol"], want_sell, s_fill, check_date)
    if sold <= 0:
        portfolio.mark(ins["id"], "blocked_t1", check_date, s_high, s_low, s_fill,
                       note="卖腿触价但无可卖数量（T+1 锁定），转仓未执行")
        rec["status"] = "blocked_t1"
        rec["sell_shares"] = 0.0
        return rec
    portfolio.add_trade(check_date, ins["sell_symbol"], ins["sell_name"], "SELL", s_fill, sold, ins["id"])
    rec["sell_shares"] = sold

    if sold < want_sell - 1e-9:
        portfolio.mark(ins["id"], "sold_only", check_date, s_high, s_low, s_fill,
                       note=f"卖腿仅成交 {sold:.0f}/{want_sell:.0f} 股（T+1 可卖不足），买腿取消，现金回笼")
        rec["status"] = "sold_only"
        return rec
    if not b_touched:
        portfolio.mark(ins["id"], "sold_only", check_date, s_high, s_low, s_fill,
                       note="买腿未触及区间，只卖出未买入，现金已回笼，次日需重新安排")
        rec["status"] = "sold_only"
        return rec

    want_buy = float(ins["buy_shares"] or 0)
    need_cash = want_buy * b_fill
    available_cash = portfolio.cash()
    if available_cash + 1e-6 < need_cash:
        portfolio.mark(ins["id"], "sold_only", check_date, s_high, s_low, s_fill,
                       note=f"买腿触价但现金不足（可用 {available_cash:.2f} < 需要 {need_cash:.2f}），只卖出未买入")
        rec["status"] = "sold_only"
        return rec

    portfolio.apply_buy(ins["buy_symbol"], ins["buy_name"], want_buy, b_fill, check_date)
    portfolio.add_trade(check_date, ins["buy_symbol"], ins["buy_name"], "BUY", b_fill, want_buy, ins["id"])
    portfolio.mark(ins["id"], "executed", check_date, s_high, s_low, s_fill,
                   note=f"两腿成交：卖 {sold:.0f} 股 @{s_fill:.3f}，买 {want_buy:.0f} 股 @{b_fill:.3f}")
    rec["status"] = "executed"
    rec["buy_shares"] = want_buy
    return rec


def _ohlc(symbol: str, date: str) -> tuple[float, float, float] | None:
    d = datasource.daily(symbol, years=2)
    row = d[d["date"] == date]
    if row.empty:
        return None
    r = row.iloc[0]
    return float(r["high"]), float(r["low"]), float(r["open"])


def _live_ohlc(symbol: str) -> tuple[float, float, float] | None:
    q = datasource.quote(symbol)
    if q.get("high") is None or q.get("low") is None:
        return None
    return float(q["high"]), float(q["low"]), float(q.get("open") or 0)


def settle(cfg: dict | None = None) -> list[dict]:
    """核对所有早于今天的 pending 指令；并按当前快照核对今天的指令。"""
    cfg = cfg or config.load()
    today = today_str()
    out = []

    for ins in portfolio.pending_before(today):
        try:
            if ins["action"] == "SWITCH":
                s = _ohlc(ins["sell_symbol"], ins["date"])
                b = _ohlc(ins["buy_symbol"], ins["date"])
                if not s or not b:
                    portfolio.mark(ins["id"], "no_data", note="当日K线缺失，跳过结算")
                    continue
                out.append(_settle_switch(ins, s, b, ins["date"]))
                continue
            o = _ohlc(ins["symbol"], ins["date"])
            if not o:
                portfolio.mark(ins["id"], "no_data", note="当日无K线，跳过结算")
                continue
            out.append(_settle_one(ins, o[0], o[1], o[2], ins["date"]))
        except Exception as e:
            portfolio.mark(ins["id"], "no_data", note=f"结算失败: {e}")

    # 当天指令用实时最高/最低核对（午间或收盘后）
    now = dt.datetime.now()
    if now.time() >= dt.time(11, 30):
        for ins in portfolio.pending_today(today):
            if ins["action"] == "HOLD":
                continue
            try:
                if ins["action"] == "SWITCH":
                    s = _live_ohlc(ins["sell_symbol"])
                    b = _live_ohlc(ins["buy_symbol"])
                    if not s or not b:
                        continue
                    out.append(_settle_switch(ins, s, b, today))
                    continue
                o = _live_ohlc(ins["symbol"])
                if o:
                    out.append(_settle_one(ins, o[0], o[1], o[2], today))
            except Exception:
                pass
    return out


# ---------------------------------------------------------------- 采集

def _enrich_positions() -> list[dict]:
    pos = portfolio.positions()
    if not pos:
        return []
    qs = datasource.quotes([p["symbol"] for p in pos])
    total_mv = 0.0
    rows = []
    for p in pos:
        q = qs.get(datasource.full_symbol(p["symbol"])) or datasource.quote(p["symbol"])
        price = float(q.get("price") or p["cost"])
        mv = price * float(p["shares"])
        total_mv += mv
        live = datasource.is_live(q)
        stamp = datasource.quote_stamp(q)
        rows.append({
            **p,
            "name": q.get("name") or p["name"],
            "price": price,
            "live": live,
            "as_of": stamp.strftime("%Y-%m-%d %H:%M") if stamp else "",
            "price_label": "现价" if live else "昨收",
            "pct_chg": q.get("pct_chg"),
            "high": q.get("high"),
            "low": q.get("low"),
            "mv": mv,
            "pnl": (price - float(p["cost"])) * float(p["shares"]),
            "pnl_pct": (price / float(p["cost"]) - 1) * 100 if p["cost"] else 0.0,
            "sellable": float(p["sellable"] or 0),
        })
    for r in rows:
        r["weight"] = mv_pct(r["mv"], total_mv)
    return rows


def mv_pct(mv: float, total_mv: float) -> float:
    return round(mv / total_mv * 100, 2) if total_mv else 0.0


def gather() -> dict:
    cfg = config.load()
    pos = _enrich_positions()
    cash = portfolio.cash()
    mv = sum(p["mv"] for p in pos)
    total = mv + cash

    symbols = [p["symbol"] for p in pos] + [c for c, _ in SAFE_POOL if c not in [p["symbol"] for p in pos]]
    details = {}
    for sym in symbols:
        try:
            details[sym] = score.build_advice(sym, total or cfg["capital"], include_market_ref=False)
        except Exception as e:
            details[sym] = {"symbol": sym, "error": str(e)}

    index = {}
    quote_as_of, quote_live = "", None
    try:
        idx_q = datasource.quotes(["sh000001", "sh000688", "sz399006", "sh000300"])
        for code, label in (("sh000001", "上证指数"), ("sh000688", "科创50"),
                            ("sz399006", "创业板指"), ("sh000300", "沪深300")):
            q = idx_q.get(code, {})
            index[label] = {"price": q.get("price"), "pct_chg": q.get("pct_chg")}
            if quote_live is None:
                st = datasource.quote_stamp(q)
                if st:
                    quote_as_of = st.strftime("%Y-%m-%d %H:%M")
                    quote_live = datasource.is_live(q)
    except Exception as e:
        index["error"] = str(e)

    breadth = {}
    try:
        breadth = datasource.breadth()
    except Exception as e:
        breadth = {"available": False, "error": str(e)}

    try:
        macro_snap = macro.macro_snapshot()
    except Exception as e:
        macro_snap = {"as_of": "", "error": f"宏观快照失败: {e}", "china": {}, "rates": {},
                      "cross_asset": {"available": False, "reason": str(e), "items": []},
                      "liquidity": {"available": False, "reason": str(e)},
                      "fund_flow": {"available": False, "inflow": [], "outflow": []},
                      "valuation": {}}

    return {
        "generated_at": dt.datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
        "today": today_str(),
        "session": session_label(),
        "positions": pos,
        "cash": cash,
        "market_value": mv,
        "total": total,
        "position_pct": round(mv / total * 100, 2) if total else 0.0,
        "details": details,
        "index": index,
        "quote_as_of": quote_as_of,
        "quote_live": quote_live,
        "breadth": breadth,
        "macro": macro_snap,
        "news": news.headlines(),
        "flow": news.sector_flow(),
        "recent": portfolio.recent_instructions(6),
        "stats": portfolio.stats(),
    }


# ---------------------------------------------------------------- 指令

def _round_tick(symbol: str, price: float) -> float:
    _, _, kind = datasource.market_of(symbol)
    return round(price, 2 if kind == "stock" else 3)


def _hold(snap: dict, reason: str) -> dict:
    return {
        "date": snap["today"], "session": snap["session"], "action": "HOLD",
        "symbol": None, "name": None, "price_low": None, "price_high": None,
        "shares": None, "amount": None, "stop_loss": None, "take_profit": None,
        "reason": reason, "invalidate": "",
        "sell_symbol": None, "sell_name": None, "sell_shares": None,
        "sell_price_low": None, "sell_price_high": None,
        "buy_symbol": None, "buy_name": None, "buy_shares": None,
        "buy_price_low": None, "buy_price_high": None,
        "macro_summary": "", "micro_summary": "", "flow_summary": "",
        "value_logic": "", "position_plan": "", "risk": "",
        "cross_asset_summary": "", "liquidity_summary": "", "valuation_summary": "",
        "switch_view": "",
        "confidence": 0.0, "source": "rule",
    }


def rule_instruction(snap: dict) -> dict:
    """确定性兜底：满仓且趋势偏弱 → 减仓到保守资产；否则不动。"""
    pos = snap["positions"]
    if not pos:
        return _hold(snap, "空仓状态，规则引擎不主动开仓，等待 AI 给出机会")

    def mid_of(sym: str):
        d = snap["details"].get(sym) or {}
        if d.get("error"):
            return None
        return {s["key"]: s.get("score") for s in d.get("scores", [])}.get("mid")

    weakest = min(pos, key=lambda p: (mid_of(p["symbol"]) if mid_of(p["symbol"]) is not None else 0))
    w_mid = mid_of(weakest["symbol"])
    if snap["position_pct"] >= 80 and w_mid is not None and w_mid < -0.35 and weakest["sellable"] >= 100:
        shares = int(weakest["sellable"] // 2 // 100 * 100)
        if shares >= 100:
            px = float(weakest["price"])
            return {
                **_hold(snap, f"{weakest['name']} 中期分数 {w_mid:+.2f} 偏弱且仓位 {snap['position_pct']}% 过满，减半仓"),
                "action": "SELL", "symbol": weakest["symbol"], "name": weakest["name"],
                "price_low": _round_tick(weakest["symbol"], px * 0.996),
                "price_high": _round_tick(weakest["symbol"], px * 1.004),
                "shares": shares, "amount": round(shares * px, 2),
                "stop_loss": None, "take_profit": None,
                "confidence": 0.55,
            }
    return _hold(snap, "规则引擎未发现需要调整的信号，保持现有结构")


def _narration(data: dict) -> dict:
    """AI 叙述性字段统一取值；老模型不返回新字段时为空串，不报错。"""
    return {
        "macro_summary": str(data.get("macro_summary") or ""),
        "micro_summary": str(data.get("micro_summary") or ""),
        "flow_summary": str(data.get("flow_summary") or ""),
        "value_logic": str(data.get("value_logic") or ""),
        "position_plan": str(data.get("position_plan") or ""),
        "risk": str(data.get("risk") or ""),
        "cross_asset_summary": str(data.get("cross_asset_summary") or ""),
        "liquidity_summary": str(data.get("liquidity_summary") or ""),
        "valuation_summary": str(data.get("valuation_summary") or ""),
        "switch_view": str(data.get("switch_view") or ""),
        "invalidate": str(data.get("invalidate") or ""),
    }


def _validate_switch(data: dict, snap: dict) -> dict:
    """转仓硬约束：任一不满足即降级 HOLD。"""
    holdings = {p["symbol"]: p for p in snap["positions"]}
    sell = str(data.get("sell_symbol") or "").strip()
    buy = str(data.get("buy_symbol") or "").strip()
    if not sell or not buy:
        return _hold(snap, "转仓缺少卖出/买入标的，降级为不动")
    if sell == buy:
        return _hold(snap, "转仓的卖出与买入为同一标的，降级为不动")
    if sell not in holdings:
        return _hold(snap, f"转仓卖出标的 {sell} 不在当前持仓，降级为不动")
    allowed = set(holdings) | {c for c, _ in SAFE_POOL}
    if buy not in allowed:
        return _hold(snap, f"转仓买入标的 {buy} 不在持仓与保守资产池内，降级为不动")

    try:
        px_sell = float(datasource.quote(sell)["price"])
        px_buy = float(datasource.quote(buy)["price"])
    except Exception:
        return _hold(snap, "转仓标的一腿行情不可用，降级为不动")

    s_lo = float(data.get("sell_price_low") or 0)
    s_hi = float(data.get("sell_price_high") or 0)
    b_lo = float(data.get("buy_price_low") or 0)
    b_hi = float(data.get("buy_price_high") or 0)
    if not (0 < s_lo <= s_hi) or not (0 < b_lo <= b_hi):
        return _hold(snap, "转仓价格区间无效，降级为不动")
    if (abs(s_lo / px_sell - 1) > 0.05 or abs(s_hi / px_sell - 1) > 0.05
            or abs(b_lo / px_buy - 1) > 0.05 or abs(b_hi / px_buy - 1) > 0.05):
        return _hold(snap, "转仓某一腿价格区间偏离现价超过 5%，降级为不动")

    raw_s, raw_b = float(data.get("sell_shares") or 0), float(data.get("buy_shares") or 0)
    if raw_s <= 0 or raw_b <= 0 or raw_s % 100 > 1e-6 or raw_b % 100 > 1e-6:
        return _hold(snap, "转仓两腿股数必须都是 100 股的整数倍，降级为不动")
    s_shares, b_shares = int(raw_s), int(raw_b)

    avail = int(float(holdings[sell].get("sellable") or 0) // 100 * 100)
    if avail < s_shares:
        return _hold(snap, f"{sell} 今日可卖 {avail} 股 < 转仓卖出 {s_shares} 股（T+1 限制），降级为不动")

    need = b_shares * b_hi
    got = s_shares * s_lo + float(snap["cash"])
    if got + 1e-6 < need:
        return _hold(snap, f"转仓资金不足：卖出约 {s_shares * s_lo:.2f} + 现金 {snap['cash']:.2f}"
                           f" < 买入需要 {need:.2f}，降级为不动")

    sell_name = holdings[sell].get("name") or sell
    buy_name = (holdings.get(buy) or {}).get("name") or dict(SAFE_POOL).get(buy) or buy
    out = _hold(snap, str(data.get("reason") or ""))
    out.update(_narration(data))
    out.update({
        "action": "SWITCH",
        "symbol": sell, "name": sell_name,
        "price_low": _round_tick(sell, s_lo), "price_high": _round_tick(sell, s_hi),
        "shares": s_shares, "amount": round(s_shares * s_hi, 2),
        "sell_symbol": sell, "sell_name": sell_name, "sell_shares": s_shares,
        "sell_price_low": _round_tick(sell, s_lo), "sell_price_high": _round_tick(sell, s_hi),
        "buy_symbol": buy, "buy_name": buy_name, "buy_shares": b_shares,
        "buy_price_low": _round_tick(buy, b_lo), "buy_price_high": _round_tick(buy, b_hi),
        "confidence": float(data.get("confidence") or 0),
        "source": data.get("source") or "ai",
    })
    return out


def _validate(data: dict, snap: dict) -> dict:
    """硬约束校验：不满足即降级 HOLD。"""
    action = str(data.get("action", "HOLD")).upper()
    if action == "SWITCH":
        return _validate_switch(data, snap)
    if action not in ("BUY", "SELL"):
        return _hold(snap, str(data.get("reason") or "无优势机会，保持不动"))

    symbol = str(data.get("symbol") or "").strip()
    holdings = {p["symbol"]: p for p in snap["positions"]}
    allowed = set(holdings) | {c for c, _ in SAFE_POOL}
    if symbol not in allowed:
        return _hold(snap, f"模型给出不在允许池内的标的 {symbol}，已降级为不动")

    try:
        price = float(datasource.quote(symbol)["price"])
    except Exception:
        return _hold(snap, f"{symbol} 行情不可用，降级为不动")

    lo = float(data.get("price_low") or 0)
    hi = float(data.get("price_high") or 0)
    if not (0 < lo <= hi):
        return _hold(snap, "价格区间无效，降级为不动")
    if abs(lo / price - 1) > 0.05 or abs(hi / price - 1) > 0.05:
        return _hold(snap, "价格区间偏离现价超过 5%，降级为不动")

    shares = int(float(data.get("shares") or 0) // 100 * 100)
    if shares < 100:
        return _hold(snap, "股数不足 1 手，降级为不动")

    if action == "SELL":
        avail = int(holdings.get(symbol, {}).get("sellable", 0) // 100 * 100)
        if avail < 100:
            return _hold(snap, f"{symbol} 无可卖数量（T+1 或未持仓），降级为不动")
        shares = min(shares, avail)
    else:
        max_shares = int(snap["cash"] // (hi * 100) * 100)
        if max_shares < 100:
            return _hold(snap, "现金不足 1 手，降级为不动")
        shares = min(shares, max_shares)

    name = (holdings.get(symbol) or {}).get("name") or dict(SAFE_POOL).get(symbol) or symbol
    out = _hold(snap, str(data.get("reason") or ""))
    out.update(_narration(data))
    out.update({
        "action": action,
        "symbol": symbol, "name": name,
        "price_low": _round_tick(symbol, lo), "price_high": _round_tick(symbol, hi),
        "shares": shares, "amount": round(shares * hi, 2),
        "stop_loss": float(data["stop_loss"]) if data.get("stop_loss") else None,
        "take_profit": float(data["take_profit"]) if data.get("take_profit") else None,
        "confidence": float(data.get("confidence") or 0),
        "source": data.get("source") or "ai",
    })
    return out


def build_prompt(snap: dict) -> str:
    L = []
    L += [
        "你是严格执行纪律的A股交易助理。基于下面由程序固定采集的数据，给出【今天唯一的】交易指令。",
        "只允许一个动作：HOLD（持仓不动）/ BUY（买入）/ SELL（卖出）/ SWITCH（转仓：卖出A、买入B）。",
        "宁可不动，也不给模糊建议。",
        "输出必须是一个 JSON 对象，不要 markdown 代码块，不要多余文字。",
        "",
        f"## 时间\n{snap['generated_at']}  {snap['session']}  交易日 {snap['today']}",
        f"- 行情时间 {snap.get('quote_as_of') or '未知'}"
        + ("（盘中实时）" if snap.get("quote_live")
           else "（未开盘或非交易时段：所给价格为上一交易日收盘，不得当作今日现价，也不得据此推断今日涨跌）"),
        "",
        "## 账户",
        f"- 总资产 {snap['total']:.2f} 元；持仓市值 {snap['market_value']:.2f}；现金 {snap['cash']:.2f}；仓位 {snap['position_pct']}%",
    ]
    if snap["positions"]:
        L.append("- 持仓明细（T+1 可卖数量为今日可卖上限）：")
        for p in snap["positions"]:
            L.append(
                f"  · {p['symbol']} {p['name']} {p['shares']:.0f}股 成本{p['cost']:.3f} {p.get('price_label', '现价')}{p['price']:.3f} "
                f"浮盈{p['pnl_pct']:+.2f}% 占比{p['weight']}% 今日可卖{p['sellable']:.0f}股"
            )
    else:
        L.append("- 当前空仓")

    L += ["", "## 指数"]
    for k, v in snap["index"].items():
        if isinstance(v, dict):
            L.append(f"- {k}: {v.get('price')} ({v.get('pct_chg')}%)")
    b = snap.get("breadth") or {}
    if b.get("available"):
        L.append(f"- 涨跌家数: 上涨{b.get('up')} 下跌{b.get('down')} 涨停{b.get('limit_up')} 跌停{b.get('limit_down')}")

    L += ["", "## 标的指标（持仓 + 保守资产池）"]
    for sym, d in snap["details"].items():
        if d.get("error"):
            L.append(f"- {sym}: 数据不可用（{d['error']}）")
            continue
        q, lv = d["quote"], d["levels"]
        sc = {s["key"]: s for s in d["scores"]}
        L.append(
            f"- {sym} {d['name']} 现价{q.get('price')} 涨跌{q.get('pct_chg')}% 量比{q.get('vol_ratio')} "
            f"ATR{lv['atr_pct']}% | 短{sc['short']['score']:+.2f} 中{sc['mid']['score']:+.2f} 长{sc['long']['score']:+.2f} "
            f"| 支撑{lv['supports'][0]['price'] if lv['supports'] else '-'} 阻力{lv['resistances'][0]['price'] if lv['resistances'] else '-'}"
        )

    # 宏观 / 跨资产 / 资金宽度 / 估值：结构化快照渲染成文本，取不到的明确写「不可用」
    m = snap.get("macro") or {}
    if m:
        L += [""] + macro.to_prompt_lines(m)

    fl = snap["flow"]
    if fl.get("available"):
        L += ["", "## 行业资金流（亿元）"]
        L.append("净流入前列: " + "；".join(f"{r['name']} {r['net']:+.2f}" for r in fl["inflow"][:6]))
        L.append("净流出前列: " + "；".join(f"{r['name']} {r['net']:+.2f}" for r in fl["outflow"][:6]))

    nw = snap["news"]
    if nw.get("available"):
        L += ["", "## 消息面（固定采集，按标签分类）"]
        L += news.macro_lines(nw)

    L += [
        "",
        "## 硬约束（违反即被判为无效，系统会自动改成 HOLD）",
        "1. SELL 只能卖当前持仓，shares ≤ 该标的今日可卖数量，且为 100 的整数倍；A股 T+1，今天买的今天不能卖。",
        "2. BUY 只能买上面列出的标的（持仓 + 保守资产池：518880 黄金ETF / 511010 国债ETF / 511880 银华日利 / 512890 红利低波 / 510300 沪深300）；shares 为 100 的整数倍，金额不得超过现金。",
        "3. price_low ≤ price_high，且两者都必须在现价 ±5% 以内；限价单次日按此区间挂。",
        "4. 若信号不足以支撑明确操作，必须输出 HOLD，不要为了给建议而交易。",
        "5. 若满仓且无更好标的，只能选择 HOLD 或 SELL 部分换入保守资产，不允许加杠杆。",
        "6. SWITCH（转仓）额外规则：sell_symbol 必须是当前持仓且 sell_shares ≤ 今日可卖数量；buy_symbol 必须在上面的允许池内；"
        "两腿股数都是 100 股整数倍；卖出所得 + 可用现金 ≥ 买入所需金额；两腿价格区间都不得偏离各自现价超过 ±5%；"
        "每天仍然只有一个动作，SWITCH 与 BUY/SELL 互斥。",
        "",
        "## 输出 JSON",
        "{",
        '  "action": "HOLD|BUY|SELL|SWITCH",',
        '  "symbol": "BUY/SELL 的代码或null", "name": "名称或null",',
        '  "price_low": 0.000, "price_high": 0.000,',
        '  "shares": 0, "stop_loss": 0.000, "take_profit": 0.000,',
        '  "sell_symbol": "转仓卖出代码或null", "sell_name": "名称", "sell_shares": 0,',
        '  "sell_price_low": 0.000, "sell_price_high": 0.000,',
        '  "buy_symbol": "转仓买入代码或null", "buy_name": "名称", "buy_shares": 0,',
        '  "buy_price_low": 0.000, "buy_price_high": 0.000,',
        '  "macro_summary": "宏观总结，120字内，必须引用上面的具体数值（CPI/PMI/社融/LPR/国债收益率/汇率等）",',
        '  "micro_summary": "微观与资金面总结，120字内，含板块资金流与技术位",',
        '  "flow_summary": "资金与板块异动一句话，引用成交额/涨跌家数/净流入数值",',
        '  "value_logic": "长期价值支撑逻辑，100字内，可引用PE分位、两融",',
        '  "cross_asset_summary": "海外与跨资产一句话，引用标普/纳指/恒指/A50/黄金/原油涨跌",',
        '  "liquidity_summary": "流动性与宽度一句话，引用两市成交额与涨跌停家数",',
        '  "valuation_summary": "估值与杠杆一句话，引用全A PE分位、板块PE与两融余额",',
        '  "switch_view": "一句话回答：今天是否值得转仓（换成另一只标的），不值得就写不值得及原因",',
        '  "position_plan": "仓位安排：保持结构还是切换，给出目标仓位百分比",',
        '  "reason": "为什么今天做这个动作，80字内，必须引用具体数值",',
        '  "invalidate": "失效条件：什么情况下这个指令应当作废",',
        '  "risk": "主要风险，60字内",',
        '  "confidence": 0.0',
        "}",
        "注意：数据中标为「不可用」的维度不得编造数值，理由里只能引用上面真实给出的数字。",
    ]
    return "\n".join(L)


def decide(snap: dict, use_ai: bool = True) -> dict:
    base = rule_instruction(snap)
    if not use_ai or not ai.enabled():
        return base
    try:
        data = ai.ask(build_prompt(snap))
        data["source"] = "ai:" + ai.model()
        out = _validate(data, snap)
        # 叙述性字段即使校验失败也保留，方便阅读
        for k, v in _narration(data).items():
            if not out.get(k) and v:
                out[k] = v
        if not out.get("reason") and data.get("reason"):
            out["reason"] = str(data["reason"])
        out["source"] = data["source"]
        return out
    except Exception as e:
        base["risk"] = f"AI 调用失败，已回退规则引擎：{e}"
        base["source"] = "rule(fallback)"
        return base


def run(use_mail: bool = False, use_ai: bool = True, out: str | None = None) -> dict:
    cfg = config.load()
    portfolio.init()
    settled = settle(cfg)
    snap = gather()
    snap["settled"] = settled
    decision = decide(snap, use_ai)

    html = daily_html.render(snap, decision)
    outbox = ROOT / "outbox"
    outbox.mkdir(parents=True, exist_ok=True)
    path = out or (outbox / f"daily_{dt.datetime.now():%Y%m%d_%H%M}.html")
    from pathlib import Path

    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(html, encoding="utf-8")

    portfolio.supersede_pending(snap["today"])
    if decision["action"] != "HOLD":
        portfolio.save_instruction(decision)

    subject = f"【A股指令】{snap['today']} {ACTION_CN[decision['action']]}"
    if decision["action"] == "SWITCH":
        subject += (f" {decision['sell_name']}({decision['sell_symbol']}) → "
                    f"{decision['buy_name']}({decision['buy_symbol']})")
    elif decision["action"] != "HOLD":
        subject += f" {decision['name']}({decision['symbol']}) {decision['price_low']}~{decision['price_high']}"

    result = {"html": str(path), "subject": subject, "action": decision["action"],
              "source": decision.get("source"), "sent": False, "settled": len(settled)}
    if use_mail:
        ok, msg = mailer.send_html(subject, html, cfg)
        result["sent"] = ok
        result["mail_message"] = msg
    return result