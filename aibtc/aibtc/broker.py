# -*- coding: utf-8 -*-
"""执行层：对账、开仓、平仓、反手、保护单维护。

安全底线
  - 开仓成功后立刻在交易所挂 STOP_MARKET / TAKE_PROFIT_MARKET（closePosition），
    定时任务挂掉也不会失去止损；
  - 止损挂单失败且配置要求时，立即市价平仓，不带裸仓过夜；
  - 平仓前先撤保护单，平仓后等待持仓归零并落账；
  - 所有下单在本地先落 position.json，再逐步补齐单号，异常可对账恢复。
"""

from __future__ import annotations

import datetime as dt
import math
import random
import time

from . import config, exchange as ex_mod, ledger, risk


def _cid(prefix: str) -> str:
    return f"aib-{prefix}-{int(time.time() * 1000)}-{random.randint(100, 999)}"


class Broker:
    def __init__(self, ex: ex_mod.BinanceFutures, cfg: dict | None = None, symbol: str | None = None):
        self.ex = ex
        self.cfg = cfg or config.load()
        self.symbol = (symbol or config.symbol() or self.cfg.get("symbol") or "BTCUSDT").upper()
        self.cfg["symbol"] = self.symbol
        self.dual = False
        self._symbol_history: list[str] = []

    # ------------------------------------------------------------ 公共

    def _position_side(self, side: str) -> str | None:
        return side if self.dual else None

    def _open_side_enum(self, side: str) -> str:
        return "BUY" if side == "LONG" else "SELL"

    def _close_side_enum(self, side: str) -> str:
        return "SELL" if side == "LONG" else "BUY"

    def _wait_flat(self, tries: int = 6, delay: float = 0.8) -> dict:
        pos = {"side": "FLAT", "qty": 0.0}
        for _ in range(tries):
            pos = self.ex.position(self.symbol)
            if float(pos.get("qty") or 0) == 0:
                return pos
            time.sleep(delay)
        return pos

    def _filters(self) -> dict:
        return self.ex.filters(self.symbol)

    def _mark(self) -> float:
        return self.ex.mark_price(self.symbol)["mark"]

    # ------------------------------------------------------------ 对账

    def sync(self, read_only: bool = False) -> dict:
        """把交易所真实持仓与本地镜像对齐，补挂丢失的保护单，落账已平仓交易。

        read_only=True 时只读：不补挂、不撤单（用于 DRY_RUN）。
        """
        events: list[dict] = []
        pos = self.ex.position(self.symbol)
        local = ledger.load_position()
        pending = ledger.load_pending()
        if pending and str(pending.get("symbol") or "").upper() != self.symbol:
            pending = None

        # 处理未成交的 Maker 开仓挂单：成交后转为本地持仓，失效则清除。
        if pending:
            status, filled = self._pending_status(pending)
            if pos["qty"] > 0:
                if status in ("NEW", "PARTIALLY_FILLED") and not read_only:
                    try:
                        self.ex.cancel_order(self.symbol, int(pending["order_id"]))
                    except Exception:
                        pass
                local = self._pending_to_local(pending, pos)
                ledger.clear_pending()
                pending = None
                fixed = "" if read_only else self._ensure_protection(local, pos)
                events.append({"type": "pending_filled",
                               "detail": f"Maker 挂单已成交 {pos['side']} {pos['qty']}" +
                                         (f"；{fixed}" if fixed else "；止盈止损已确认")})
            elif status in ("CANCELED", "REJECTED", "EXPIRED"):
                ledger.clear_pending()
                pending = None
                events.append({"type": "pending_canceled",
                               "detail": f"Maker 挂单已失效（{status}）"})
            elif status == "FILLED" and filled > 0:
                # 挂单已成交但交易所已无持仓（成交后又被止盈/止损/手动平掉）：
                # 补记交易并清掉本地挂单，否则记录会永远卡住。
                rec = reconcile_pending(self.ex, self.cfg, read_only=read_only)
                if rec and rec.get("type") == "pending_filled_closed":
                    events.append({"type": "closed", "reason": "挂单成交后仓位已平",
                                   "trade": rec.get("trade")})
                    pending = None
                else:
                    events.append({"type": "pending_filled_wait",
                                   "detail": "挂单已成交，等待交易所持仓同步"})
            else:
                events.append({"type": "pending_open",
                               "detail": f"Maker 挂单等待成交 @{pending.get('limit_px')}"})

        if local and pos["qty"] == 0:
            close_reason = self._detect_close_reason(local)
            trade = self._record_close(local, close_reason, pos.get("mark") or self._mark())
            events.append({"type": "closed", "reason": close_reason, "trade": trade})
            local = None
        elif local and pos["qty"] > 0:
            if local.get("side") == pos["side"]:
                self._adopt_drift(local, pos)
                fixed = "" if read_only else self._ensure_protection(local, pos)
                if fixed:
                    events.append({"type": "protection_restored", "detail": fixed})
            else:
                trade = self._record_close(local, "交易所侧反手（本地未记录）",
                                           pos.get("mark") or self._mark())
                events.append({"type": "closed", "reason": "外部反手", "trade": trade})
                local = self._adopt_unknown(pos)
                events.append({"type": "adopted", "detail": "交易所出现反向持仓，已接管，下一轮决策前无保护单"})
        elif not local and pos["qty"] > 0:
            local = self._adopt_unknown(pos)
            events.append({"type": "adopted", "detail": "发现未记录持仓，已接管"})
        elif not local and pos["qty"] == 0:
            if not read_only:
                pass  # _cancel_stale_orders removed

        return {"position": pos, "local": local, "events": events, "pending": pending}

    def _pending_status(self, pending: dict) -> tuple[str, float]:
        try:
            oid = int(pending.get("order_id") or 0)
            if not oid:
                return "EXPIRED", 0.0
            st = self.ex.order_fill(self.symbol, oid)
            return str(st.get("status") or "UNKNOWN").upper(), float(st.get("filled") or 0)
        except Exception:
            try:
                ids = {str(o.get("orderId")) for o in self.ex.open_orders(self.symbol)}
                if str(pending.get("order_id")) not in ids:
                    return "EXPIRED", 0.0
            except Exception:
                pass
            return "UNKNOWN", 0.0

    def _pending_to_local(self, pending: dict, pos: dict) -> dict:
        now_ms = int(time.time() * 1000)
        opened_ms = int(pending.get("opened_ms") or now_ms)
        side = pos.get("side") or pending.get("side")
        entry = pos.get("entry") or pending.get("limit_px") or self._mark()
        qty = float(pos.get("qty") or pending.get("qty") or 0)
        stop = pending.get("stop")
        risk = pending.get("risk_usdt")
        if stop is not None and qty:
            try:
                risk = round(qty * abs(float(stop) - float(entry)), 2)
            except Exception:
                pass
        local = {
            "trade_id": pending.get("trade_id") or _cid("trd"),
            "side": side, "qty": qty,
            "entry": entry,
            "opened_ms": opened_ms,
            "opened_at": pending.get("opened_at") or
                         dt.datetime.fromtimestamp(opened_ms / 1000).isoformat(timespec="seconds"),
            "stop": stop, "tp": pending.get("tp"),
            "leverage": int(pos.get("leverage") or pending.get("leverage") or 1),
            "risk_usdt": risk,
            "trade_risk_pct": pending.get("trade_risk_pct"),
            "sl_order_id": pending.get("sl_order_id"),
            "tp_order_id": pending.get("tp_order_id"),
            "source": pending.get("source") or "ai",
            "entry_mode": "maker",
            "limit_px": pending.get("limit_px"),
            "attached_tp_sl": True,
            "open_reason": str(pending.get("open_reason") or ""),
            "plan": pending.get("plan") or {},
            "synced_at": dt.datetime.now().isoformat(timespec="seconds"),
        }
        ledger.save_position(local)
        return local

    def cancel_pending(self, reason: str = "") -> dict:
        """撤销未成交的 Maker 开仓挂单（附带止盈止损会随主单一起撤销）。"""
        pending = ledger.load_pending()
        if not pending or str(pending.get("symbol") or "").upper() != self.symbol:
            return {"executed": False, "kind": "NOOP", "note": "当前无挂单"}
        note = ""
        canceled_ok = True
        try:
            self.ex.cancel_order(self.symbol, int(pending.get("order_id") or 0))
        except Exception as e:
            canceled_ok = False
            note = f"撤单返回异常（可能已成交/已撤）: {e}"
        pos = self.ex.position(self.symbol)
        if pos["qty"] <= 0 and not canceled_ok:
            time.sleep(0.8)
            pos = self.ex.position(self.symbol)
        if pos["qty"] > 0:
            ledger.clear_pending()
            local = self._pending_to_local(pending, pos)
            fixed = self._ensure_protection(local, pos)
            return {"executed": True, "kind": "HOLD", "position": local,
                    "note": "挂单已部分/全部成交，转为持仓" + (f"；{fixed}" if fixed else "")}
        if not canceled_ok:
            status, _ = self._pending_status(pending)
            if status in ("NEW", "PARTIALLY_FILLED", "UNKNOWN"):
                return {"executed": False, "kind": "NOOP",
                        "note": f"撤单失败，挂单仍保留等待成交：{note}"}
        ledger.clear_pending()
        msg = "已撤销 Maker 开仓挂单" + (f"（{reason}）" if reason else "")
        if note:
            msg += f"；{note}"
        return {"executed": True, "kind": "CANCEL", "note": msg}

    def _adopt_drift(self, local: dict, pos: dict) -> None:
        changed = False
        if abs(float(local.get("qty") or 0) - pos["qty"]) > 1e-9:
            local["qty"] = pos["qty"]
            changed = True
        if pos.get("entry"):
            local["entry"] = pos["entry"]
            changed = True
        if pos.get("leverage") and int(local.get("leverage") or 0) != pos["leverage"]:
            local["leverage"] = pos["leverage"]
            changed = True
        if changed:
            local["synced_at"] = dt.datetime.now().isoformat(timespec="seconds")
            ledger.save_position(local)

    def _adopt_unknown(self, pos: dict) -> dict:
        now_ms = int(time.time() * 1000)
        local = {
            "trade_id": _cid("trd"),
            "side": pos["side"], "qty": pos["qty"],
            "entry": pos.get("entry") or self._mark(),
            "opened_ms": now_ms,
            "opened_at": dt.datetime.fromtimestamp(now_ms / 1000).isoformat(timespec="seconds"),
            "stop": None, "tp": None,
            "leverage": int(pos.get("leverage") or 1),
            "risk_usdt": 0.0,
            "trade_risk_pct": None,
            "sl_order_id": None, "tp_order_id": None,
            "source": "exchange",
            "entry_mode": "market", "limit_px": None,
            "open_reason": "",
            "plan": {},
            "synced_at": dt.datetime.now().isoformat(timespec="seconds"),
        }
        ledger.save_position(local)
        return local

    def _detect_close_reason(self, local: dict) -> str:
        """Best-effort detection of why the exchange position is gone."""
        try:
            orders = self.ex.open_orders(self.symbol)
            types = {str(o.get("type") or "").upper() for o in orders}
            if local.get("stop") and not ({"STOP_MARKET", "OCO"} & types):
                return "止损/止盈触发"
        except Exception:
            pass
        try:
            rows = self.ex.user_trades(self.symbol, int(local.get("opened_ms") or 0)) or []
            for r in reversed(rows):
                cid = str(r.get("clOrdId") or r.get("clientOrderId") or "").lower()
                if "sl" in cid:
                    return "止损触发"
                if "tp" in cid:
                    return "止盈触发"
        except Exception:
            pass
        return "交易所已平仓（外部/触发）"

    def _record_close(self, local: dict, reason: str, exit_px: float,
                      clear_pos: bool = True) -> dict:
        side = local.get("side")
        qty = float(local.get("qty") or 0)
        entry = float(local.get("entry") or 0)
        exit_px = float(exit_px or entry or 0)
        lev = int(local.get("leverage") or 1) or 1
        sign = 1 if side == "LONG" else -1
        pnl = (exit_px - entry) * qty * sign
        fees = 0.0
        try:
            rows = self.ex.user_trades(self.symbol, int(local.get("opened_ms") or 0)) or []
            if rows:
                pnl_fill = sum(float(r.get("realizedPnl") or 0) for r in rows)
                fee_fill = sum(float(r.get("commission") or 0) for r in rows)
                if abs(pnl_fill) > 0 or abs(fee_fill) > 0:
                    pnl, fees = pnl_fill, fee_fill
                last_px = float(max(rows, key=lambda r: int(r.get("ts") or 0)).get("price") or 0)
                if last_px > 0:
                    exit_px = last_px
        except Exception:
            pass

        now_ms = int(time.time() * 1000)
        opened_ms = int(local.get("opened_ms") or 0)
        closed_at = dt.datetime.now().isoformat(timespec="seconds")
        opened_at = local.get("opened_at") or (
            dt.datetime.fromtimestamp(opened_ms / 1000).isoformat(timespec="seconds")
            if opened_ms else closed_at
        )
        hold_hours = round(max(0.0, (now_ms - (opened_ms or now_ms)) / 3600000.0), 2)

        equity_before = None
        try:
            acct = self.ex.account()
            equity_before = round(float(acct.get("equity") or 0) - pnl, 4)
        except Exception:
            pass

        margin = entry * qty / lev if entry and qty else 0
        pnl_pct_margin = round(pnl / margin * 100, 2) if margin else None
        rec = {
            "id": local.get("trade_id") or _cid("trd"),
            "side": side, "qty": qty, "entry": entry, "exit": exit_px,
            "opened_at": opened_at, "closed_at": closed_at, "hold_hours": hold_hours,
            "pnl_usdt": round(pnl, 4), "fees": round(fees, 4),
            "pnl_pct_margin": pnl_pct_margin, "leverage": lev,
            "risk_usdt": local.get("risk_usdt"),
            "stop": local.get("stop"), "tp": local.get("tp"),
            "open_reason": str(local.get("open_reason") or "")[:300],
            "close_reason": str(reason or "")[:300],
            "close_source": "exchange",
            "equity_before": equity_before,
            "symbol": self.symbol,
        }
        ledger.record_trade(rec)
        if clear_pos:
            ledger.clear_position()
        try:
            day = ledger.load_day()
            day["realized_pnl"] = round(float(day.get("realized_pnl") or 0) + pnl, 4)
            ledger.save_day(day)
        except Exception:
            pass
        return rec

    def _place_sl(self, local: dict, stop: float) -> int:
        f = self._filters()
        stop = self.ex.round_price(stop, f["tick"])
        o = self.ex.stop_market(
            self.symbol, self._close_side_enum(local["side"]), stop,
            position_side=self._position_side(local["side"]),
            working_type=self.cfg["execution"].get("working_type", "MARK_PRICE"),
            cid=_cid("sl"),
        )
        local["sl_order_id"] = int(o["orderId"])
        local["stop"] = stop
        ledger.save_position(local)
        return int(o["orderId"])

    def _place_tp(self, local: dict, tp: float) -> int:
        f = self._filters()
        tp = self.ex.round_price(tp, f["tick"])
        o = self.ex.take_profit_market(
            self.symbol, self._close_side_enum(local["side"]), tp,
            position_side=self._position_side(local["side"]),
            working_type=self.cfg["execution"].get("working_type", "MARK_PRICE"),
            cid=_cid("tp"),
        )
        local["tp_order_id"] = int(o["orderId"])
        local["tp"] = tp
        ledger.save_position(local)
        return int(o["orderId"])

    def _ensure_protection(self, local: dict, pos: dict) -> str:
        """Re-place missing protective orders after sync."""
        if not local.get("stop") and not local.get("tp"):
            return ""
        orders = None
        for attempt in range(2):
            try:
                orders = self.ex.open_orders(self.symbol)
            except Exception as e:
                return f"查询挂单失败: {e}"
            types = {
                str(o.get("type") or "").upper()
                for o in orders
                if str(o.get("closePosition")).lower() == "true"
            }
            if "OCO" in types or ({"STOP_MARKET", "TAKE_PROFIT_MARKET"} <= types):
                break
            if attempt == 0:
                time.sleep(1.0)
        types = {
            str(o.get("type") or "").upper()
            for o in (orders or [])
            if str(o.get("closePosition")).lower() == "true"
        }
        has_sl = bool({"STOP_MARKET", "OCO"} & types)
        has_tp = bool({"TAKE_PROFIT_MARKET", "OCO"} & types)
        fixed = []
        if local.get("stop") and not has_sl:
            self._place_sl(local, float(local["stop"]))
            fixed.append("止损")
        if local.get("tp") and not has_tp:
            self._place_tp(local, float(local["tp"]))
            fixed.append("止盈")
        return "补挂 " + "、".join(fixed) if fixed else ""

    def _safe_equity(self) -> float:
        try:
            return float((self.ex.account() or {}).get("equity") or 0)
        except Exception:
            return 0.0

    def open_position(self, plan: dict, equity: float, price: float) -> dict:
        side = plan["action"]
        if ledger.load_pending():
            return {"executed": False, "kind": "NOOP", "note": "已有 Maker 开仓挂单等待成交，不重复下单"}
        if not plan.get("tp") or not plan.get("stop"):
            return {"executed": False, "kind": "OPEN", "note": "计划缺少止损/止盈，已拒绝开仓"}

        f = self._filters()
        e = self.cfg["execution"]
        mode_cfg = str(e.get("entry_mode") or "maker").lower()
        confidence = float(plan.get("confidence") or 0)
        taker_min = float(e.get("taker_min_confidence") or 0.8)
        entry_tol = float(e.get("entry_zone_tolerance_pct") or 1.5) / 100
        low, high = plan.get("entry_low"), plan.get("entry_high")
        zone_mid = ((float(low) + float(high)) / 2
                    if low is not None and high is not None else price)
        zone_near = abs(zone_mid / price - 1) <= entry_tol + 1e-12
        if mode_cfg == "market":
            mode = "market"
        elif mode_cfg == "maker_only":
            mode = "maker"
        else:
            # 默认 Maker 等更优价格；只有信号非常明确且入场区贴近现价才市价 Taker。
            mode = "market" if (confidence >= taker_min and zone_near) else "maker"

        stop = float(plan["stop"])
        tp = float(plan["tp"])
        limit_px = self._maker_price(side, plan, price) if mode == "maker" else None
        if mode == "maker":
            if side == "LONG" and not (stop < limit_px < tp and limit_px < price):
                return {"executed": False, "kind": "OPEN",
                        "note": f"Maker 挂单价 {limit_px} 与止损/止盈或现价位置不合法，已放弃"}
            if side == "SHORT" and not (tp < limit_px < stop and limit_px > price):
                return {"executed": False, "kind": "OPEN",
                        "note": f"Maker 挂单价 {limit_px} 与止损/止盈或现价位置不合法，已放弃"}

        entry_px = limit_px if mode == "maker" else price
        size = risk.position_size(equity, entry_px, stop,
                                  float(plan["risk_pct"]), int(plan["leverage"]),
                                  f, float(self.cfg["risk"]["max_notional_pct"]))
        if not size:
            return {"executed": False, "kind": "OPEN",
                    "note": "仓位计算无效（止损/最小下单量/风险预算不足）"}

        self.ex.set_margin_type(self.symbol, e.get("margin_type", "CROSSED"))
        self.ex.set_leverage(self.symbol, int(plan["leverage"]))

        opened_ms = int(time.time() * 1000)
        entry_note = ""
        fill_px = limit_px
        pos = None
        if mode == "maker":
            resp, entry_note, limit_px, filled_qty, status = self._maker_open(
                side, size["qty"], plan, price, limit_px=limit_px)
            fill_px = limit_px
            if resp is None:
                return {"executed": False, "kind": "OPEN", "note": entry_note}
            if filled_qty > 0 and status != "FILLED":
                # 部分成交：撤销剩余挂单，保护已成交部分。
                try:
                    self.ex.cancel_order(self.symbol, int(resp["orderId"]))
                except Exception:
                    pass
            if status == "FILLED" or filled_qty > 0:
                pos = self._wait_position_open(tries=4, delay=0.5)
            if not pos or pos["side"] != side or pos["qty"] <= 0:
                pending = {
                    "trade_id": _cid("trd"),
                    "symbol": self.symbol,
                    "side": side, "qty": size["qty"],
                    "entry": limit_px, "limit_px": limit_px,
                    "stop": stop, "tp": tp,
                    "opened_ms": opened_ms,
                    "opened_at": dt.datetime.fromtimestamp(opened_ms / 1000).isoformat(timespec="seconds"),
                    "leverage": int(plan["leverage"]),
                    "risk_usdt": round(size["qty"] * abs(float(plan["stop"]) - limit_px), 2),
                    "trade_risk_pct": plan.get("risk_pct"),
                    "order_id": int(resp["orderId"]),
                    "client_order_id": resp.get("clientOrderId"),
                    "sl_order_id": None, "tp_order_id": None,
                    "attached_tp_sl": True,
                    "source": "ai",
                    "entry_mode": "maker",
                    "open_reason": str(plan.get("reason") or ""),
                    "plan": {k: plan.get(k) for k in ("entry_low", "entry_high", "stop", "tp",
                                                      "leverage", "risk_pct", "rr", "confidence",
                                                      "hold_hours")},
                    "created_at": dt.datetime.now().isoformat(timespec="seconds"),
                }
                ledger.save_pending(pending)
                return {"executed": True, "kind": "OPEN", "pending": True,
                        "note": entry_note, "order": resp, "position": pending}
            fill_px = limit_px
        else:
            resp = self._market_open(side, size["qty"])
            pos = self._wait_position_open()
            if not pos or pos["side"] != side or pos["qty"] <= 0:
                return {"executed": False, "kind": "OPEN",
                        "note": "开仓未确认成交（未发现持仓）", "order": resp}

        local = {
            "trade_id": _cid("trd"),
            "side": side, "qty": pos["qty"], "entry": pos.get("entry") or price,
            "opened_ms": opened_ms,
            "opened_at": dt.datetime.fromtimestamp(opened_ms / 1000).isoformat(timespec="seconds"),
            "stop": float(plan["stop"]) if mode == "maker" else None,
            "tp": float(plan["tp"]) if mode == "maker" else None,
            "leverage": int(plan["leverage"]),
            "risk_usdt": round(pos["qty"] * abs(float(plan["stop"]) - (pos.get("entry") or price)), 2),
            "trade_risk_pct": plan.get("risk_pct"),
            "sl_order_id": None, "tp_order_id": None,
            "source": "ai",
            "entry_mode": mode, "limit_px": fill_px,
            "attached_tp_sl": mode == "maker",
            "open_reason": str(plan.get("reason") or ""),
            "plan": {k: plan.get(k) for k in ("entry_low", "entry_high", "stop", "tp",
                                              "leverage", "risk_pct", "rr", "confidence",
                                              "hold_hours")},
        }
        ledger.save_position(local)

        if mode == "maker":
            # Maker 限价单成交时已附带止盈止损（OKX 自动激活为 OCO），这里确认并补挂缺失项。
            try:
                fixed = self._ensure_protection(local, pos)
            except Exception as e:
                note = f"Maker 成交后保护单补挂失败：{e}，"
                flat = self._panic_close(local, note)
                return {"executed": False, "kind": "OPEN",
                        "note": note + ("已立即市价平仓" if flat else "且平仓失败，需人工处理")}
            note = entry_note + (f"；{fixed}" if fixed else "；止盈止损已确认")
            return {"executed": True, "kind": "OPEN", "note": note,
                    "position": local, "size": size, "order": resp,
                    "fill_price": pos.get("entry")}

        # 市价开仓：必须同时挂好 TP 和 SL，否则立即平仓避免裸仓。
        tp_note = ""
        try:
            self._place_tp(local, float(plan["tp"]))
        except Exception as e:
            note = f"止盈挂单失败：{e}；为避免裸仓风险已市价平仓"
            flat = self._panic_close(local, note)
            return {"executed": False, "kind": "OPEN",
                    "note": note + ("" if flat else "（平仓失败，需人工处理）")}

        try:
            self._place_sl(local, float(plan["stop"]))
        except Exception as e:
            if self.cfg["execution"].get("protect_fail_close", True):
                note = f"止损挂单失败：{e}，"
                flat = self._panic_close(local, note)
                return {"executed": False, "kind": "OPEN",
                        "note": note + ("已立即市价平仓" if flat else "且平仓失败，需人工处理")}
            return {"executed": True, "kind": "OPEN", "note": f"止损挂单失败: {e}", "position": local}

        parts = [x for x in (entry_note, tp_note) if x]
        if not parts:
            parts = ["市价开仓（信号非常明确）"]
        return {"executed": True, "kind": "OPEN",
                "note": "，".join(parts + ["止损止盈已挂好"]),
                "position": local, "size": size, "order": resp,
                "fill_price": pos.get("entry")}

    # ------------------------------------------------------------ Maker 开仓

    def _market_open(self, side: str, qty: float) -> dict:
        try:
            return self.ex.market_order(
                self.symbol, self._open_side_enum(side), qty,
                position_side=self._position_side(side), cid=_cid("open"),
            )
        except Exception as e:
            # 超时/网络错误时订单可能已成交：先查真实持仓再决定是否报错
            pos = self._wait_position_open(tries=3)
            if not pos or pos["side"] != side or pos["qty"] <= 0:
                raise
            return {"recovered_from": str(e)}

    def _maker_price(self, side: str, plan: dict, price: float) -> float:
        """更优的 Maker 挂单价：LONG 挂 entry_low、SHORT 挂 entry_high，等价格回来成交。"""
        tick = self._filters()["tick"]
        raw = risk.maker_entry_price(side, plan, price, self.cfg)
        if tick > 0:
            # LONG 向下取整更便宜，SHORT 向上取整更优；同时保持被动一侧。
            steps = math.floor(raw / tick + 1e-9) if side == "LONG" else math.ceil(raw / tick - 1e-9)
            px = self.ex.round_price(steps * tick, tick)
            if side == "LONG" and px >= price:
                px = self.ex.round_price(px - tick, tick)
            if side == "SHORT" and px <= price:
                px = self.ex.round_price(px + tick, tick)
            return px
        return self.ex.round_price(raw, tick)

    def _maker_open(self, side: str, qty: float, plan: dict, price: float,
                    limit_px: float | None = None):
        """只做 Maker 的开仓：挂 post_only 限价单并附带止盈止损，不追 taker。

        不等待成交、不自动撤单/改市价；未成交则挂单留在交易所等待成交。
        返回 (订单或 None, 说明, 挂单价, 已成交量, 状态)。
        """
        e = self.cfg["execution"]
        px = limit_px if limit_px is not None else self._maker_price(side, plan, price)
        tick = self._filters()["tick"]
        working_type = str(e.get("working_type") or "MARK_PRICE")
        stop = float(plan["stop"])
        tp = float(plan["tp"])
        resp = None
        last_err = None
        for attempt in range(2):
            cid = _cid("openm")
            try:
                resp = self.ex.limit_order(
                    self.symbol, self._open_side_enum(side), qty, px, post_only=True,
                    position_side=self._position_side(side), cid=cid,
                    stop_price=stop, tp_price=tp, working_type=working_type,
                )
                break
            except Exception as err:
                last_err = err
                code = str(getattr(err, "code", "") or "")
                if code == "NET" or "请求失败" in str(err):
                    # 网络异常结果不确定：先查是否其实已挂出，绝不盲目重下重复单。
                    try:
                        for o in self.ex.open_orders(self.symbol):
                            if str(o.get("clientOrderId") or o.get("clOrdId") or "") == cid:
                                resp = {"orderId": o.get("orderId"), "clientOrderId": cid}
                                break
                    except Exception:
                        pass
                    if resp is None:
                        return None, f"Maker 挂单网络异常，未确认是否挂出，请先核对：{err}", px, 0.0, "UNKNOWN"
                    break
                if attempt == 0:
                    # post_only 可能因价格穿越被拒：把价格再挂被动一点重试一次，不转市价。
                    nudge = 0.001
                    px = self.ex.round_price(
                        px * (1 - nudge) if side == "LONG" else px * (1 + nudge), tick)
                    time.sleep(0.4)
        if resp is None:
            return None, f"Maker 限价挂单失败（只做Maker，不追taker）：{last_err}", px, 0.0, "REJECTED"

        if resp.get("orderId") is None:
            return None, "交易所未返回挂单号，本轮不再重复下单，请先核对持仓", px, 0.0, "UNKNOWN"
        oid = int(resp["orderId"])
        # 不要求立即成交：只短暂确认是否已成交，其余时间挂单留在交易所。
        time.sleep(0.6)
        try:
            st = self.ex.order_fill(self.symbol, oid)
            status = str(st.get("status") or "NEW").upper()
            filled = float(st.get("filled") or 0)
        except Exception:
            status, filled = "NEW", 0.0
        if status == "FILLED":
            return resp, f"Maker 限价 {px} 已成交 {filled} {config.unit()}，止盈止损已附带", px, filled, status
        if status in ("CANCELED", "REJECTED", "EXPIRED"):
            return None, f"Maker 限价 {px} 下单后立即失效（{status}）", px, filled, status
        note = f"Maker 限价挂单 @{px} 已挂出（未成交，等待成交；止盈止损已附带）"
        return resp, note, px, filled, status

    def _market_fallback(self, side: str, qty: float, why: str):
        try:
            return self._market_open(side, qty), why + "，已改为市价成交"
        except Exception as err:
            return None, why + f"，且市价兜底失败：{err}"

    def _wait_position_open(self, tries: int = 8, delay: float = 0.7) -> dict | None:
        pos = None
        for _ in range(tries):
            pos = self.ex.position(self.symbol)
            if pos["qty"] > 0:
                return pos
            time.sleep(delay)
        return pos

    def _panic_close(self, local: dict, note: str) -> bool:
        """紧急市价平仓。返回是否确认已平仓并落账。"""
        try:
            self.ex.cancel_all(self.symbol)
        except Exception:
            pass
        try:
            pos = self.ex.position(self.symbol)
            if pos["qty"] > 0:
                self.ex.market_order(
                    self.symbol, self._close_side_enum(local["side"]), pos["qty"],
                    reduce_only=not self.dual,
                    position_side=self._position_side(local["side"]),
                    cid=_cid("panic"),
                )
                after = self._wait_flat()
                if after["qty"] > 0:
                    if local.get("stop"):
                        try:
                            self._place_sl(local, float(local["stop"]))
                        except Exception:
                            pass
                    return False
            self._record_close(local, f"安全平仓: {note}", self._mark())
            return True
        except Exception:
            # 平仓过程本身失败：保留 position.json 供下一轮对账
            return False

    # ------------------------------------------------------------ 平仓

    def close_position(self, reason: str) -> dict:
        local = ledger.load_position()
        pos = self.ex.position(self.symbol)
        if pos["qty"] <= 0:
            if local:
                trade = self._record_close(local, "开仓未成交/已被平仓", self._mark())
                return {"executed": True, "kind": "CLOSE", "note": "当前无持仓，已按交易所结果落账",
                        "trade": trade}
            return {"executed": False, "kind": "CLOSE", "note": "当前无持仓"}
        if not local:
            local = self._adopt_unknown(pos)
        if local.get("side") != pos["side"] or abs(float(local.get("qty") or 0) - pos["qty"]) > 1e-9:
            # 以交易所为准修正本地镜像，避免按错误方向/数量平仓
            local["side"] = pos["side"]
            local["qty"] = pos["qty"]
            if pos.get("entry"):
                local["entry"] = pos["entry"]
            ledger.save_position(local)

        try:
            self.ex.cancel_all(self.symbol)
        except Exception as e:
            return {"executed": False, "kind": "CLOSE", "note": f"撤保护单失败，放弃平仓: {e}"}

        try:
            order = self.ex.market_order(
                self.symbol, self._close_side_enum(local["side"]), pos["qty"],
                reduce_only=not self.dual,
                position_side=self._position_side(local["side"]),
                cid=_cid("close"),
            )
        except Exception as e:
            # 网络错误时平仓单可能已成交：以真实持仓为准
            after = self.ex.position(self.symbol)
            if after["qty"] <= 0:
                trade = self._record_close(local, reason, self._mark())
                return {"executed": True, "kind": "CLOSE",
                        "note": f"平仓请求报错但交易所已无持仓，已按成交落账: {e}", "trade": trade}
            self._ensure_protection(local, after)
            return {"executed": False, "kind": "CLOSE", "note": f"市价平仓失败，已尝试恢复保护单: {e}"}

        after = self._wait_flat()
        if after["qty"] > 0:
            self._ensure_protection(local, after)
            return {"executed": False, "kind": "CLOSE",
                    "note": f"平仓后仍有持仓 {after['qty']}，请人工检查", "order": order}

        exit_px = self._mark()
        trade = self._record_close(local, reason, exit_px)
        return {"executed": True, "kind": "CLOSE", "note": f"已平仓：{reason}",
                "trade": trade, "order": order}

    # ------------------------------------------------------------ 持有 / 保护单调整

    def hold_position(self, plan: dict, price: float) -> dict:
        local = ledger.load_position()
        if not local:
            return {"executed": False, "kind": "HOLD", "note": "本地无持仓记录"}
        pos = self.ex.position(self.symbol)
        if pos["qty"] <= 0:
            return {"executed": False, "kind": "HOLD", "note": "交易所已无持仓"}

        new_stop = plan.get("stop")
        new_tp = plan.get("tp")
        if new_stop is None and new_tp is None:
            return {"executed": False, "kind": "HOLD", "note": "持有，AI 未给出新保护价"}

        min_move = float(self.cfg["execution"].get("protect_update_min_pct") or 0.3)
        side = local["side"]
        old_stop, old_tp = local.get("stop"), local.get("tp")
        stop_update = bool(new_stop and self._worth_update(old_stop, new_stop, side, min_move, price))
        tp_update = bool(new_tp and self._worth_update(old_tp, new_tp, side, min_move, price, tp=True))
        if not stop_update and not tp_update:
            return {"executed": False, "kind": "HOLD", "note": "持有，保护价无实质变化"}

        if stop_update and not risk.stop_far_enough(float(new_stop), price, side):
            stop_update = False
        if tp_update:
            ok_tp = (float(new_tp) > price * 1.002) if side == "LONG" else (float(new_tp) < price * 0.998)
            tp_update = ok_tp
        if not stop_update and not tp_update:
            return {"executed": False, "kind": "HOLD", "note": "持有，新保护价不符合方向要求，维持原单"}

        sl_price = float(new_stop) if stop_update else (float(old_stop) if old_stop else None)
        tp_price = float(new_tp) if tp_update else (float(old_tp) if old_tp else None)
        if not sl_price or not risk.stop_far_enough(sl_price, price, side):
            return {"executed": False, "kind": "HOLD",
                    "note": "持有；止损价相对现价不合理，取消本次保护单调整"}

        try:
            self.ex.cancel_all(self.symbol)
        except Exception as e:
            return {"executed": False, "kind": "HOLD", "note": f"更新保护单失败（撤单）: {e}"}

        local["sl_order_id"] = None
        local["tp_order_id"] = None
        try:
            self._place_sl(local, sl_price)
        except Exception as e:
            # 旧单已撤、新单失败：立即平仓，避免裸仓
            flat = self._panic_close(local, f"更新止损失败: {e}")
            return {"executed": flat, "kind": "CLOSE",
                    "note": (f"更新止损失败，已安全平仓: {e}" if flat
                             else f"更新止损失败且平仓失败，请立即人工检查: {e}")}

        tp_note = ""
        try:
            if tp_price:
                self._place_tp(local, tp_price)
        except Exception as e:
            tp_note = f"止盈更新失败: {e}"

        ledger.save_position(local)
        parts = [x for x in (
            "止损已更新" if stop_update else "",
            "止盈已更新" if tp_update else "",
            tp_note,
        ) if x]
        return {"executed": True, "kind": "ADJUST",
                "note": "；".join(parts) or "保护单已更新",
                "position": local}

    def _worth_update(self, old, new, side: str, min_move: float, price: float,
                      tp: bool = False) -> bool:
        oldf = float(old) if old else None
        newf = float(new)
        if oldf is None:
            return True
        if abs(newf / price - 1) * 100 < 0.05:
            return False
        if abs(newf - oldf) / price * 100 < min_move:
            return False
        if not tp:
            # 止损只允许朝盈利方向收紧，绝不放宽
            return newf > oldf if side == "LONG" else newf < oldf
        return True

    # ------------------------------------------------------------ 决策分派

    def _reprice_pending(self, plan: dict, equity: float, price: float,
                         pending: dict) -> dict | None:
        """若 AI 给出明显更优的挂单点，撤旧单并按新价重挂；否则返回 None 保持原挂单。"""
        if not plan.get("stop") or not plan.get("tp"):
            return None
        try:
            status, _ = self._pending_status(pending)
        except Exception:
            status = "UNKNOWN"
        if status != "NEW":
            return None
        pos = self.ex.position(self.symbol)
        if pos["qty"] > 0:
            return None
        old_px = float(pending.get("limit_px") or 0)
        if old_px <= 0:
            return None
        new_px = self._maker_price(plan["action"], plan, price)
        min_move = float(self.cfg["execution"].get("maker_reprice_min_pct") or 0.2) / 100
        if plan["action"] == "LONG":
            better = new_px < old_px * (1 - min_move)
        else:
            better = new_px > old_px * (1 + min_move)
        if not better:
            return None
        stop, tp = float(plan["stop"]), float(plan["tp"])
        if plan["action"] == "LONG" and not (stop < new_px < tp and new_px < price):
            return None
        if plan["action"] == "SHORT" and not (tp < new_px < stop and new_px > price):
            return None

        oid = int(pending.get("order_id") or 0)
        try:
            self.ex.cancel_order(self.symbol, oid)
        except Exception as err:
            time.sleep(0.4)
            pos2 = self.ex.position(self.symbol)
            if pos2["qty"] > 0:
                ledger.clear_pending()
                local = self._pending_to_local(pending, pos2)
                fixed = self._ensure_protection(local, pos2)
                return {"executed": False, "kind": "HOLD", "position": local,
                        "note": "旧挂单已成交，转为持仓" + (f"；{fixed}" if fixed else "")}
            try:
                st2, _ = self._pending_status(pending)
            except Exception:
                st2 = "UNKNOWN"
            if st2 == "NEW":
                return {"executed": False, "kind": "NOOP",
                        "note": f"旧挂单撤单失败，保留原挂单 @{old_px}: {err}"}
            if st2 in ("CANCELED", "REJECTED", "EXPIRED"):
                ledger.clear_pending()
            else:
                return {"executed": False, "kind": "NOOP",
                        "note": f"旧挂单撤单结果不确定，保留记录等待同步: {err}"}
        else:
            time.sleep(0.3)
            pos2 = self.ex.position(self.symbol)
            if pos2["qty"] > 0:
                ledger.clear_pending()
                local = self._pending_to_local(pending, pos2)
                fixed = self._ensure_protection(local, pos2)
                return {"executed": False, "kind": "HOLD", "position": local,
                        "note": "旧挂单在改价前已成交，转为持仓" + (f"；{fixed}" if fixed else "")}
            ledger.clear_pending()

        res = self.open_position(plan, equity, price)
        if res.get("executed") and res.get("pending"):
            res["note"] = f"已撤销旧挂单 @{old_px}，改挂更优价 {new_px}；{res.get('note') or ''}"
            res["repriced"] = True
        return res

    def execute(self, plan: dict, equity: float, price: float, current_side: str) -> dict:
        target = plan["action"]
        pending = ledger.load_pending()
        if pending and str(pending.get("symbol") or "").upper() == self.symbol:
            if current_side == "FLAT" and target == pending.get("side"):
                repriced = self._reprice_pending(plan, equity, price, pending)
                if repriced is not None:
                    return repriced
                return {"executed": False, "kind": "NOOP",
                        "note": f"已有 {target} Maker 挂单 @{pending.get('limit_px')} 等待成交，不重复下单"}
            if current_side == "FLAT" and target == "FLAT":
                return self.cancel_pending("AI 决策转为空仓")
            if current_side == "FLAT" and target in ("LONG", "SHORT"):
                canceled = self.cancel_pending(f"AI 决策反手为 {target}，撤销原挂单")
                if canceled.get("position"):
                    # 原挂单已成交，转为持仓处理
                    return {"executed": False, "kind": "HOLD", "note": canceled.get("note"),
                            "position": canceled.get("position")}
        if current_side == "FLAT" and target == "FLAT":
            return {"executed": False, "kind": "NOOP", "note": "空仓观望"}
        if current_side == "FLAT":
            return self.open_position(plan, equity, price)
        if target == "FLAT":
            return self.close_position("AI 决策转为空仓")
        if target == current_side:
            return self.hold_position(plan, price)

        close = self.close_position(f"AI 决策反手 {current_side} → {target}")
        if not close.get("executed"):
            return {"executed": False, "kind": "REVERSE",
                    "note": f"反手失败，原持仓保留: {close.get('note')}", "close": close}
        fresh_equity = self._safe_equity() or equity
        opened = self.open_position(plan, fresh_equity, price)
        return {"executed": opened.get("executed", False), "kind": "REVERSE",
                "note": f"平旧仓成功；{opened.get('note')}", "close": close, "open": opened,
                "position": opened.get("position") or close.get("trade")}


def connect() -> tuple[object, Broker]:
    cfg = config.load()
    ex = ex_mod.create()
    if not ex.configured:
        raise ex_mod.ExchangeError(
            "NO_KEY", "未配置交易所 API 密钥（.env：OKX_API_KEY / OKX_API_SECRET / OKX_PASSPHRASE 或 BINANCE_*）")
    broker = Broker(ex, cfg)
    broker.dual = ex.dual_side()
    return ex, broker


def reconcile_pending(ex, cfg: dict | None = None, read_only: bool = False) -> dict | None:
    """核对本地 Maker 挂单记录与交易所真实状态（与当前运行品种无关）。

    - 挂单已撤/被拒/过期：清除本地记录
    - 挂单已成交且仓位已平：按交易所成交记录补记盈亏，并清除本地记录
    - 挂单已成交但仍有持仓：保留，交由该币种的 sync 接管
    - 挂单仍在等待成交：保留
    """
    pending = ledger.load_pending()
    if not pending:
        return None
    sym = config._norm_symbol(pending.get("symbol"))
    oid = int(pending.get("order_id") or 0)
    if not sym or not oid:
        ledger.clear_pending()
        return {"type": "pending_cleared", "detail": "挂单记录缺少币种/单号，已清除"}
    cfg = cfg or config.load()
    try:
        st = ex.order_fill(sym, oid)
    except Exception as e:
        return {"type": "pending_unknown", "detail": f"{sym} 挂单状态查询失败，保留记录: {e}"}
    status = str(st.get("status") or "UNKNOWN").upper()
    filled = float(st.get("filled") or 0)

    if status in ("CANCELED", "REJECTED", "EXPIRED"):
        ledger.clear_pending()
        return {"type": "pending_canceled", "detail": f"{sym} Maker 挂单已失效（{status}），本地记录已清除"}

    if status == "FILLED" or filled > 0:
        try:
            pos = ex.position(sym)
        except Exception:
            pos = {"qty": 0}
        if float(pos.get("qty") or 0) > 0:
            return {"type": "pending_filled_position_open", "symbol": sym,
                    "detail": f"{sym} 挂单已成交且当前有持仓，等待同步接管"}
        if read_only:
            return {"type": "pending_filled_wait", "detail": f"{sym} 挂单已成交，仓位已平（只读模式不补记）"}
        prev = config.symbol()
        trade = None
        try:
            config.set_runtime_symbol(sym)
            broker = Broker(ex, cfg, symbol=sym)
            try:
                broker.dual = ex.dual_side()
            except Exception:
                pass
            local = {
                "trade_id": pending.get("trade_id"),
                "symbol": sym,
                "side": pending.get("side"),
                "qty": float(pending.get("qty") or filled or 0),
                "entry": float(pending.get("limit_px") or pending.get("entry") or 0),
                "opened_ms": int(pending.get("opened_ms") or 0),
                "opened_at": pending.get("opened_at"),
                "stop": pending.get("stop"), "tp": pending.get("tp"),
                "leverage": int(pending.get("leverage") or 1),
                "risk_usdt": pending.get("risk_usdt"),
                "open_reason": pending.get("open_reason") or "maker entry",
            }
            exit_px = float(st.get("avg_price") or pending.get("limit_px") or 0)
            trade = broker._record_close(local, "开仓挂单成交后已在交易所平仓（止盈/止损/手动）",
                                         exit_px, clear_pos=False)
            detail = f"{sym} 挂单已成交且仓位已平，已补记交易盈亏 {trade.get('pnl_usdt')} USDT"
        except Exception as e:
            detail = f"{sym} 挂单已成交且仓位已平，补记交易失败: {e}"
        finally:
            config.set_runtime_symbol(prev)
        ledger.clear_pending()
        return {"type": "pending_filled_closed", "detail": detail, "trade": trade}

    return {"type": "pending_open", "detail": f"{sym} Maker 挂单仍在等待成交 @{pending.get('limit_px')}"}
