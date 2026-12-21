# -*- coding: utf-8 -*-
"""OKX（欧易）V5 合约客户端，接口形状与 exchange.BinanceFutures 一致。

- 永续合约使用 instId（BTCUSDT → BTC-USDT-SWAP），内部数量单位是“张”，
  对外统一按 BTC 数量交互，由本模块按 ctVal 换算；
- 止损/止盈使用交易所侧 conditional 条件单（mark 触发、reduceOnly/posSide），
  与 Binance 的 closePosition 条件单等价；
- 支持实盘与模拟盘（OKX_DEMO=1，使用 x-simulated-trading 头）。
"""

from __future__ import annotations

import base64
import datetime as dt
import hashlib
import hmac
import json
import re
import time
from decimal import ROUND_DOWN, ROUND_HALF_UP, Decimal
from urllib.parse import urlencode

import requests

from . import apilog, config
from .exchange import ExchangeError

LIVE_BASE = "https://www.okx.com"
_UA = {"User-Agent": "aibtc/1.0", "Content-Type": "application/json"}


def _dec(x) -> Decimal:
    return Decimal(str(x))


def _dec_str(d: Decimal) -> str:
    s = format(d, "f")
    return s.rstrip("0").rstrip(".") if "." in s else s


def _clid(raw: str, limit: int = 32) -> str:
    return re.sub(r"[^A-Za-z0-9]", "", raw)[:limit]


class OkxFutures:
    name = "okx"

    def __init__(self, cfg: dict | None = None) -> None:
        self.cfg = cfg or config.load()
        self.key, self.secret, self.passphrase = config.okx_creds()
        self.base = (config.env("OKX_BASE") or LIVE_BASE).rstrip("/")
        self.demo = config.env_bool("OKX_DEMO") or config.env_bool("OKX_SIMULATED")
        self._filters: dict[str, dict] = {}
        self._filters_at: dict[str, float] = {}
        self._dual: bool | None = None

    # ------------------------------------------------------------ 基础

    @property
    def configured(self) -> bool:
        return bool(self.key and self.secret and self.passphrase)

    @property
    def is_testnet(self) -> bool:
        return self.demo

    def _inst(self, symbol: str) -> str:
        custom = (self.cfg.get("okx") or {}).get("inst_id")
        if custom:
            return str(custom)
        if "-" in symbol:
            return symbol
        if symbol.upper().endswith("USDT"):
            return f"{symbol[:-4]}-USDT-SWAP"
        return symbol

    def _td_mode(self) -> str:
        mt = str(self.cfg["execution"].get("margin_type") or "CROSSED").upper()
        return "isolated" if mt == "ISOLATED" else "cross"

    def _trigger_type(self, working_type: str) -> str:
        return "last" if str(working_type).upper() == "CONTRACT_PRICE" else "mark"

    @staticmethod
    def _timestamp() -> str:
        now = dt.datetime.now(dt.timezone.utc)
        return now.strftime("%Y-%m-%dT%H:%M:%S.%f")[:-3] + "Z"

    def _sign(self, ts: str, method: str, request_path: str, body: str) -> str:
        msg = f"{ts}{method.upper()}{request_path}{body}"
        digest = hmac.new(self.secret.encode(), msg.encode(), hashlib.sha256).digest()
        return base64.b64encode(digest).decode()

    def _request(self, method: str, path: str, params: dict | None = None,
                 body: dict | list | None = None, signed: bool = True,
                 timeout: float = 15, retries: int = 1) -> list:
        if signed and not self.configured:
            raise ExchangeError("NO_KEY", "未配置 OKX_API_KEY / OKX_API_SECRET / OKX_PASSPHRASE", path)
        qs = urlencode(params) if params else ""
        request_path = path + ("?" + qs if qs else "")
        body_str = json.dumps(body, separators=(",", ":"), ensure_ascii=False) if body is not None else ""
        last = None

        for attempt in range(retries + 1):
            headers = dict(_UA)
            if self.configured:
                ts = self._timestamp()
                headers.update({
                    "OK-ACCESS-KEY": self.key,
                    "OK-ACCESS-SIGN": self._sign(ts, method, request_path, body_str),
                    "OK-ACCESS-TIMESTAMP": ts,
                    "OK-ACCESS-PASSPHRASE": self.passphrase,
                })
            if self.demo:
                headers["x-simulated-trading"] = "1"
            try:
                resp = requests.request(
                    method, f"{self.base}{request_path}",
                    data=body_str or None, headers=headers, timeout=timeout,
                )
            except requests.RequestException as e:
                last = e
                if method == "POST" or attempt >= retries:
                    apilog.record("okx", method, path, body, False, "NET", str(e)[:300])
                    raise ExchangeError("NET", f"请求失败: {e}", path)
                time.sleep(1.5 * (attempt + 1))
                continue

            try:
                j = resp.json()
            except ValueError:
                j = {}
            code = str(j.get("code") or "")
            data = j.get("data") or []
            if resp.status_code < 400 and code == "0":
                if method == "POST":
                    # OKX 把下单结果放在 data[0].sCode，HTTP code 恒为 0；必须按 sCode 判成败
                    row0 = data[0] if data and isinstance(data[0], dict) else {}
                    scode = str(row0.get("sCode") or "0")
                    if scode != "0":
                        apilog.record("okx", method, path, body, False, scode,
                                      row0.get("sMsg") or "下单失败", data)
                    else:
                        apilog.record("okx", method, path, body, True, code, "ok", data)
                return data
            msg = j.get("msg") or resp.text[:200]
            apilog.record("okx", method, path, body, False, code or resp.status_code, msg, data)
            last = ExchangeError(code or resp.status_code, msg, path)
            if method != "POST" and (500 <= resp.status_code < 600) and attempt < retries:
                time.sleep(1.5 * (attempt + 1))
                continue
            raise last
        raise ExchangeError("NET", f"请求失败: {last}", path)

    @staticmethod
    def _row(res: list, path: str) -> dict:
        if not res:
            raise ExchangeError("EMPTY", "交易所返回空数据", path)
        r = res[0]
        code = str(r.get("sCode") or "0")
        if code != "0":
            raise ExchangeError(code, r.get("sMsg") or "下单失败", path)
        return r

    # ------------------------------------------------------------ 行情 / 规则

    def mark_price(self, symbol: str) -> dict:
        j = self._request("GET", "/api/v5/public/mark-price",
                          {"instId": self._inst(symbol)}, signed=False)
        r = (j or [{}])[0]
        return {"mark": float(r.get("markPx") or 0), "index": 0.0,
                "funding": 0.0, "time": int(r.get("ts") or 0)}

    def filters(self, symbol: str) -> dict:
        hit = self._filters.get(symbol)
        if hit and time.time() - float(self._filters_at.get(symbol) or 0) < 600:
            return hit
        inst = self._inst(symbol)
        j = self._request("GET", "/api/v5/public/instruments",
                          {"instType": "SWAP", "instId": inst}, signed=False, timeout=20)
        if not j:
            raise ExchangeError("SYMBOL", f"symbol not found: {inst}")
        r = j[0]
        ct_val = _dec(r.get("ctVal") or "1")
        lot = _dec(r.get("lotSz") or "1")
        min_sz = _dec(r.get("minSz") or lot)
        out = {
            "inst": inst,
            "ct_val": float(ct_val),
            "lot": float(lot),
            "min_sz": float(min_sz),
            "tick": float(r.get("tickSz") or "0.1"),
            "step": float(lot * ct_val),
            "min_qty": float(min_sz * ct_val),
            "min_notional": 5.0,
        }
        self._filters[symbol] = out
        self._filters_at[symbol] = time.time()
        return out

    def top_movers(self, limit: int = 20, quote: str = "USDT") -> list[dict]:
        rows = self._request("GET", "/api/v5/market/tickers", {"instType": "SWAP"}, signed=False, timeout=20) or []
        out = []
        q = quote.upper()
        for r in rows:
            inst = str(r.get("instId") or "")
            if not inst.endswith(f"-{q}-SWAP"):
                continue
            sym = inst.replace("-SWAP", "").replace("-", "")
            try:
                last = float(r.get("last") or 0)
                open24 = float(r.get("open24h") or 0)
                chg = (last / open24 - 1) * 100 if open24 else 0.0
                vol_ccy = float(r.get("volCcy24h") or 0)  # base volume; quote ~ volCcy24h*last
                out.append({
                    "symbol": sym,
                    "price": last,
                    "quote_volume": float(r.get("volCcy24hQuote") or (vol_ccy * last) or 0),
                    "chg_pct": chg,
                    "high": float(r.get("high24h") or 0),
                    "low": float(r.get("low24h") or 0),
                    "count": 0,
                })
            except Exception:
                continue
        out.sort(key=lambda x: (x["quote_volume"], abs(x["chg_pct"])), reverse=True)
        return out[:max(1, int(limit))]

    @staticmethod
    def round_qty(qty: float, step: float) -> float:
        return float(_dec(qty).quantize(_dec(step), rounding=ROUND_DOWN))

    @staticmethod
    def round_price(price: float, tick: float) -> float:
        return float(_dec(price).quantize(_dec(tick), rounding=ROUND_HALF_UP))

    # ------------------------------------------------------------ 账户

    def account(self) -> dict:
        j = self._request("GET", "/api/v5/account/balance", {"ccy": "USDT"})
        row = (j or [{}])[0]
        det = next((d for d in (row.get("details") or []) if d.get("ccy") == "USDT"), {})

        def f(*keys) -> float:
            for k in keys:
                v = det.get(k)
                if v not in (None, ""):
                    return float(v)
            return 0.0

        return {
            "wallet": f("cashBal"),
            "equity": f("eq") or float(row.get("totalEq") or 0),
            "available": f("availEq", "availBal"),
            "unrealized": f("upl"),
            "usdt_wallet": f("cashBal"),
            "usdt_available": f("availEq", "availBal"),
        }

    def dual_side(self) -> bool:
        if self._dual is not None:
            return self._dual
        try:
            j = self._request("GET", "/api/v5/account/config", timeout=10)
            self._dual = (j[0].get("posMode") if j else "") == "long_short_mode"
        except ExchangeError:
            self._dual = False
        return self._dual

    def position(self, symbol: str) -> dict:
        inst = self._inst(symbol)
        rows = self._request("GET", "/api/v5/account/positions", {"instId": inst}) or []
        flat = {"side": "FLAT", "qty": 0.0, "entry": 0.0, "mark": 0.0,
                "unrealized": 0.0, "leverage": 0, "liq": 0.0, "raw": []}
        if not rows:
            return flat
        signed = 0.0
        entry_notional = 0.0
        upl = 0.0
        lev = 0
        mark = 0.0
        liq = 0.0
        for r in rows:
            pos = float(r.get("pos") or 0)
            pos_side = str(r.get("posSide") or "net").lower()
            piece = pos if pos_side == "long" else (-abs(pos) if pos_side == "short" else pos)
            signed += piece
            entry_notional += piece * float(r.get("avgPx") or 0)
            upl += float(r.get("upl") or 0)
            lev = max(lev, int(float(r.get("lever") or 0)))
            mark = float(r.get("markPx") or 0) or mark
            liq = float(r.get("liqPx") or 0) or liq
        if abs(signed) < 1e-12:
            return dict(flat, mark=mark, raw=rows)
        ct_val = self.filters(symbol)["ct_val"]
        entry = entry_notional / signed
        return {
            "side": "LONG" if signed > 0 else "SHORT",
            "qty": round(abs(signed) * ct_val, 8),
            "entry": round(entry, 10),
            "mark": mark,
            "unrealized": round(upl, 4),
            "leverage": lev,
            "liq": liq,
            "raw": rows,
        }

    def open_orders(self, symbol: str) -> list[dict]:
        inst = self._inst(symbol)
        reg = self._request("GET", "/api/v5/trade/orders-pending",
                            {"instId": inst, "limit": "100"}) or []
        alg: list[dict] = []
        for kind in ("conditional", "oco"):
            try:
                alg.extend(self._request("GET", "/api/v5/trade/orders-algo-pending",
                                         {"instId": inst, "ordType": kind, "limit": "100"}) or [])
            except ExchangeError:
                pass
        out: list[dict] = []
        for o in reg:
            out.append({
                "orderId": o.get("ordId"), "clientOrderId": o.get("clOrdId"),
                "type": str(o.get("ordType") or "").upper(),
                "side": str(o.get("side") or "").upper(),
                "stopPrice": o.get("px"), "closePosition": "false",
                "px": o.get("px"),
            })
        for a in alg:
            sl_px = a.get("slTriggerPx")
            tp_px = a.get("tpTriggerPx")
            if sl_px and tp_px:
                typ = "OCO"
            elif sl_px:
                typ = "STOP_MARKET"
            elif tp_px:
                typ = "TAKE_PROFIT_MARKET"
            else:
                typ = str(a.get("ordType") or "CONDITIONAL").upper()
            out.append({
                "orderId": int(a["algoId"]), "clientOrderId": a.get("algoClOrdId"),
                "type": typ,
                "side": str(a.get("side") or "").upper(),
                "stopPrice": sl_px or tp_px,
                "slPrice": sl_px, "tpPrice": tp_px,
                "closePosition": "true",
            })
        return out

    # ------------------------------------------------------------ 设置

    def set_leverage(self, symbol: str, leverage: int) -> None:
        # 双向持仓模式下两个方向分别设置杠杆
        sides = ("long", "short") if self.dual_side() else (None,)
        for ps in sides:
            body = {
                "instId": self._inst(symbol), "lever": str(int(leverage)),
                "mgnMode": self._td_mode(),
            }
            if ps:
                body["posSide"] = ps
            self._row(self._request("POST", "/api/v5/account/set-leverage", body=body),
                      "/api/v5/account/set-leverage")

    def set_margin_type(self, symbol: str, margin_type: str = "CROSSED") -> None:
        # OKX 在每笔订单上用 tdMode 指定保证金模式，无需单独切换
        return None

    # ------------------------------------------------------------ 下单

    def _contracts(self, symbol: str, qty_btc: float) -> str:
        f = self.filters(symbol)
        contracts = _dec(qty_btc) / _dec(f["ct_val"])
        contracts = contracts.quantize(_dec(f["lot"]), rounding=ROUND_DOWN)
        if contracts < _dec(f["min_sz"]):
            raise ExchangeError("MIN_SIZE", f"数量低于最小合约张数 {f['min_sz']}")
        return _dec_str(contracts)

    def _px(self, symbol: str, price: float) -> str:
        return _dec_str(_dec(self.round_price(price, self.filters(symbol)["tick"])))

    def market_order(self, symbol: str, side: str, qty: float,
                     reduce_only: bool = False, position_side: str | None = None,
                     cid: str | None = None) -> dict:
        body = {
            "instId": self._inst(symbol), "tdMode": self._td_mode(),
            "side": side.lower(), "ordType": "market",
            "sz": self._contracts(symbol, qty),
        }
        if position_side:
            body["posSide"] = position_side.lower()
        elif reduce_only:
            body["reduceOnly"] = "true"
        if cid:
            body["clOrdId"] = _clid(cid)
        path = "/api/v5/trade/order"
        r = self._row(self._request("POST", path, body=body, retries=0), path)
        return {"orderId": r.get("ordId"), "clientOrderId": r.get("clOrdId"), "raw": r}

    def limit_order(self, symbol: str, side: str, qty: float, price: float,
                    post_only: bool = True, position_side: str | None = None,
                    cid: str | None = None, stop_price: float | None = None,
                    tp_price: float | None = None,
                    working_type: str = "MARK_PRICE") -> dict:
        """限价单。post_only=True 使用 OKX 的 post_only 订单类型，只会以 Maker 成交。
        可通过 attachAlgoOrds 附带止盈/止损，成交后自动激活为 OCO 条件单。"""
        body = {
            "instId": self._inst(symbol), "tdMode": self._td_mode(),
            "side": side.lower(), "ordType": "post_only" if post_only else "limit",
            "px": self._px(symbol, price),
            "sz": self._contracts(symbol, qty),
        }
        if position_side:
            body["posSide"] = position_side.lower()
        if cid:
            body["clOrdId"] = _clid(cid)
        if stop_price or tp_price:
            attach: dict = {}
            t = self._trigger_type(working_type)
            if tp_price:
                attach.update({"tpTriggerPx": self._px(symbol, tp_price),
                               "tpOrdPx": "-1", "tpTriggerPxType": t})
            if stop_price:
                attach.update({"slTriggerPx": self._px(symbol, stop_price),
                               "slOrdPx": "-1", "slTriggerPxType": t})
            body["attachAlgoOrds"] = [attach]
        path = "/api/v5/trade/order"
        r = self._row(self._request("POST", path, body=body, retries=0), path)
        return {"orderId": r.get("ordId"), "clientOrderId": r.get("clOrdId"), "raw": r}

    _FILL_STATE = {
        "live": "NEW", "queueing": "NEW", "partially_filled": "PARTIALLY_FILLED",
        "filled": "FILLED", "canceled": "CANCELED", "mmp_canceled": "CANCELED",
    }

    def order_fill(self, symbol: str, order_id: int) -> dict:
        j = self._request("GET", "/api/v5/trade/order",
                          {"instId": self._inst(symbol), "ordId": str(order_id)})
        r = (j or [{}])[0]
        state = str(r.get("state") or "").lower()
        ct_val = self.filters(symbol)["ct_val"]
        return {"status": self._FILL_STATE.get(state, state.upper() or "UNKNOWN"),
                "filled": round(float(r.get("accFillSz") or 0) * ct_val, 8),
                "avg_price": float(r.get("avgPx") or 0), "raw": r}

    def _algo_close(self, kind: str, symbol: str, side: str, trigger: float,
                    position_side: str | None, working_type: str,
                    cid: str | None) -> dict:
        pos = self.position(symbol)
        if pos["qty"] <= 0:
            raise ExchangeError("NO_POS", "当前无持仓，无法挂保护单")
        body = {
            "instId": self._inst(symbol), "tdMode": self._td_mode(),
            "side": side.lower(), "ordType": "conditional",
            "sz": self._contracts(symbol, pos["qty"]),
        }
        if position_side:
            body["posSide"] = position_side.lower()
        else:
            body["reduceOnly"] = "true"
        px = self._px(symbol, trigger)
        t = self._trigger_type(working_type)
        if kind == "STOP_MARKET":
            body.update({"slTriggerPx": px, "slOrdPx": "-1", "slTriggerPxType": t})
        else:
            body.update({"tpTriggerPx": px, "tpOrdPx": "-1", "tpTriggerPxType": t})
        if cid:
            body["algoClOrdId"] = _clid(cid)
        path = "/api/v5/trade/order-algo"
        r = self._row(self._request("POST", path, body=body, retries=0), path)
        return {"orderId": r.get("algoId"), "clientOrderId": r.get("algoClOrdId"), "raw": r}

    def stop_market(self, symbol: str, side: str, stop_price: float,
                    position_side: str | None = None, working_type: str = "MARK_PRICE",
                    cid: str | None = None) -> dict:
        return self._algo_close("STOP_MARKET", symbol, side, stop_price,
                                position_side, working_type, cid)

    def take_profit_market(self, symbol: str, side: str, stop_price: float,
                           position_side: str | None = None, working_type: str = "MARK_PRICE",
                           cid: str | None = None) -> dict:
        return self._algo_close("TAKE_PROFIT_MARKET", symbol, side, stop_price,
                                position_side, working_type, cid)

    @staticmethod
    def _chunks(rows: list, n: int):
        for i in range(0, len(rows), n):
            yield rows[i:i + n]

    def cancel_order(self, symbol: str, order_id: int) -> None:
        inst = self._inst(symbol)
        try:
            path = "/api/v5/trade/cancel-algos"
            self._row(self._request("POST", path, body=[{
                "instId": inst, "algoId": str(order_id),
            }], retries=0), path)
            return
        except ExchangeError:
            pass
        path = "/api/v5/trade/cancel-batch-orders"
        self._row(self._request("POST", path, body=[{
            "instId": inst, "ordId": str(order_id),
        }], retries=0), path)

    def cancel_all(self, symbol: str) -> None:
        inst = self._inst(symbol)
        reg = self._request("GET", "/api/v5/trade/orders-pending",
                            {"instId": inst, "limit": "100"}) or []
        for chunk in self._chunks([{"instId": inst, "ordId": o["ordId"]} for o in reg], 20):
            self._request("POST", "/api/v5/trade/cancel-batch-orders", body=chunk, retries=0)
        alg: list[dict] = []
        for kind in ("conditional", "oco"):
            try:
                alg.extend(self._request("GET", "/api/v5/trade/orders-algo-pending",
                                         {"instId": inst, "ordType": kind, "limit": "100"}) or [])
            except ExchangeError:
                pass
        for chunk in self._chunks([{"instId": inst, "algoId": a["algoId"]} for a in alg], 10):
            self._request("POST", "/api/v5/trade/cancel-algos", body=chunk, retries=0)

    def query_order(self, symbol: str, order_id: int) -> dict:
        inst = self._inst(symbol)
        try:
            j = self._request("GET", "/api/v5/trade/order-algo",
                              {"instId": inst, "algoId": str(order_id)})
            state = str((j[0] if j else {}).get("state") or "").lower()
            status = ("FILLED" if state in ("effective", "filled", "partially_filled")
                      else "CANCELED" if state in ("canceled", "order_failed") else "NEW")
            return {"status": status, "state": state, "raw": j}
        except ExchangeError:
            j = self._request("GET", "/api/v5/trade/order",
                              {"instId": inst, "ordId": str(order_id)})
            state = str((j[0] if j else {}).get("state") or "").lower()
            status = ("FILLED" if state in ("filled", "partially_filled")
                      else "CANCELED" if state in ("canceled", "mmp_canceled") else "NEW")
            return {"status": status, "state": state, "raw": j}

    # ------------------------------------------------------------ 成交

    def user_trades(self, symbol: str, start_ms: int, limit: int = 200) -> list[dict]:
        now_ms = int(time.time() * 1000)
        # OKX 查询区间有上限，超长持仓只统计最近 7 天成交（平仓 fillPnl 仍是全量已实现盈亏）
        begin = max(int(start_ms), now_ms - 7 * 86400 * 1000 + 60000)
        rows = self._request("GET", "/api/v5/trade/fills", {
            "instId": self._inst(symbol), "begin": str(begin), "end": str(now_ms),
            "limit": str(min(int(limit), 100)),
        }, timeout=20)
        out = []
        for r in rows or []:
            ts = int(r.get("ts") or 0)
            if ts and not (begin <= ts <= now_ms):
                continue
            out.append({
                "ts": ts,
                "ordId": str(r.get("ordId") or ""),
                "clOrdId": str(r.get("clOrdId") or ""),
                "side": str(r.get("side") or "").upper(),
                "qty": float(r.get("fillSz") or 0),
                "price": float(r.get("fillPx") or 0),
                "realizedPnl": float(r.get("fillPnl") or 0),
                "commission": float(r.get("fee") or 0),
            })
        return out
