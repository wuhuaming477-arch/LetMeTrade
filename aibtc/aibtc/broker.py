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

        return {"position": pos, "local": local, "events": events}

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
            if local.get("stop") and "STOP_MARKET" not in types and "TAKE_PROFIT_MARKET" not in types:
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

    def _record_close(self, local: dict, reason: str, exit_px: float) -> dict:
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
        try:
            orders = self.ex.open_orders(self.symbol)
        except Exception as e:
            return f"查询挂单失败: {e}"
        types = {
            str(o.get("type") or "").upper()
            for o in orders
            if str(o.get("closePosition")).lower() == "true"
        }
        fixed = []
        if local.get("stop") and "STOP_MARKET" not in types:
            self._place_sl(local, float(local["stop"]))
            fixed.append("止损")
        if local.get("tp") and "TAKE_PROFIT_MARKET" not in types:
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
        f = self._filters()
        size = risk.position_size(equity, price, float(plan["stop"]),
                                  float(plan["risk_pct"]), int(plan["leverage"]),
                                  f, float(self.cfg["risk"]["max_notional_pct"]))
        if not size:
            return {"executed": False, "kind": "OPEN",
                    "note": "仓位计算无效（止损/最小下单量/风险预算不足）"}

        if not plan.get("tp") or not plan.get("stop"):
            return {"executed": False, "kind": "OPEN", "note": "计划缺少止损/止盈，已拒绝开仓"}

        self.ex.set_margin_type(self.symbol, self.cfg["execution"].get("margin_type", "CROSSED"))
        self.ex.set_leverage(self.symbol, int(plan["leverage"]))

        opened_ms = int(time.time() * 1000)
        mode = str(self.cfg["execution"].get("entry_mode") or "market").lower()
        entry_note = ""
        if mode == "maker":
            resp, entry_note, fill_px = self._maker_open(side, size["qty"], plan, price)
            if resp is None:
                return {"executed": False, "kind": "OPEN", "note": entry_note}
        else:
            resp = self._market_open(side, size["qty"])
            fill_px = None

        pos = self._wait_position_open()
        if not pos or pos["side"] != side or pos["qty"] <= 0:
            return {"executed": False, "kind": "OPEN",
                    "note": "开仓未确认成交（未发现持仓）", "order": resp}

        local = {
            "trade_id": _cid("trd"),
            "side": side, "qty": pos["qty"], "entry": pos.get("entry") or price,
            "opened_ms": opened_ms,
            "opened_at": dt.datetime.fromtimestamp(opened_ms / 1000).isoformat(timespec="seconds"),
            "stop": None, "tp": None,
            "leverage": int(plan["leverage"]),
            "risk_usdt": round(pos["qty"] * abs(float(plan["stop"]) - (pos.get("entry") or price)), 2),
            "trade_risk_pct": plan.get("risk_pct"),
            "sl_order_id": None, "tp_order_id": None,
            "source": "ai",
            "entry_mode": mode, "limit_px": fill_px,
            "open_reason": str(plan.get("reason") or ""),
            "plan": {k: plan.get(k) for k in ("entry_low", "entry_high", "stop", "tp",
                                              "leverage", "risk_pct", "rr", "confidence",
                                              "hold_hours")},
        }
        ledger.save_position(local)

        # Both TP and SL must be placed; otherwise flatten to avoid a naked position.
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
            parts = ["Maker 限价开仓" if mode == "maker" else "市价开仓"]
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
        """把现价推到入场区内、且不会立刻吃单的位置；越界则退回入场区边界。"""
        e = self.cfg["execution"]
        off = max(0.005, float(e.get("maker_offset_pct") or 0.05)) / 100
        tol = float(e.get("entry_zone_tolerance_pct") or 1.5) / 100
        low = plan.get("entry_low")
        high = plan.get("entry_high")
        if side == "LONG":
            px = price * (1 - off)
            if high is not None:
                px = min(px, float(high))
            if low is not None:
                px = max(px, float(low))
            px = max(px, price * (1 - tol))
        else:
            px = price * (1 + off)
            if low is not None:
                px = max(px, float(low))
            if high is not None:
                px = min(px, float(high))
            px = min(px, price * (1 + tol))
        return self.ex.round_price(px, self._filters()["tick"])

    def _maker_open(self, side: str, qty: float, plan: dict, price: float):
        """只做 Maker 的开仓：挂限价等待成交，未成交按配置撤单或退市价。

        返回 (订单或 None, 说明, 挂单价)。None 表示本轮不开仓。
        """
        e = self.cfg["execution"]
        px = self._maker_price(side, plan, price)
        wait = max(1.0, float(e.get("maker_wait_sec") or 40))
        try:
            resp = self.ex.limit_order(
                self.symbol, self._open_side_enum(side), qty, px, post_only=True,
                position_side=self._position_side(side), cid=_cid("openm"),
            )
        except Exception as err:
            if not e.get("maker_reject_fallback", True):
                return None, f"Maker 挂单被交易所拒绝（{err}），本轮放弃开仓", px
            resp, note = self._market_fallback(side, qty, f"Maker 挂单被拒（{err}）")
            return resp, note, px

        if resp.get("orderId") is None:
            return None, "交易所未返回挂单号，本轮不再重复下单，请先核对持仓", px
        oid = int(resp["orderId"])
        filled = 0.0
        deadline = time.time() + wait
        while time.time() < deadline:
            try:
                st = self.ex.order_fill(self.symbol, oid)
            except Exception:
                time.sleep(1.0)
                continue
            filled = float(st.get("filled") or 0)
            if st.get("status") == "FILLED":
                return resp, f"Maker 限价 {px} 已成交 {filled} {config.unit()}", px
            if st.get("status") in ("CANCELED", "REJECTED", "EXPIRED"):
                break
            time.sleep(1.0)

        try:
            self.ex.cancel_order(self.symbol, oid)
        except Exception:
            pass
        if filled > 0:
            return resp, f"Maker 限价 {px} 部分成交 {filled} {config.unit()}，剩余已撤", px
        if str(e.get("maker_unfilled") or "cancel").lower() == "market":
            resp, note = self._market_fallback(side, qty, f"Maker 限价 {px} {int(wait)}s 未成交")
            return resp, note, px
        return None, f"Maker 限价 {px} 在 {int(wait)}s 内未成交，已撤单，本轮不开仓", px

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

    def execute(self, plan: dict, equity: float, price: float, current_side: str) -> dict:
        target = plan["action"]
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
