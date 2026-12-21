# -*- coding: utf-8 -*-
"""Binance USDT-M 合约 REST 客户端：签名、下单、持仓、成交、交易规则。

只依赖 requests。所有价格/数量按交易对过滤器（tickSize / stepSize）量化，
避免因精度问题被交易所拒单。
"""

from __future__ import annotations

import hashlib
import hmac
import json
import time
from decimal import ROUND_DOWN, ROUND_HALF_UP, Decimal
from urllib.parse import urlencode

import requests

from . import apilog, config

LIVE_BASE = "https://fapi.binance.com"
TESTNET_BASE = "https://testnet.binancefuture.com"
_UA = {"User-Agent": "aibtc/1.0"}


class ExchangeError(RuntimeError):
    def __init__(self, code, msg, path=""):
        self.code = code
        self.msg = msg
        super().__init__(f"{path} [{code}] {msg}")


BinanceError = ExchangeError


class BinanceFutures:
    name = "binance"

    def __init__(self) -> None:
        key, secret = config.binance_creds()
        base = config.env("BINANCE_FUTURES_BASE")
        if not base:
            base = TESTNET_BASE if config.env_bool("BINANCE_TESTNET") else LIVE_BASE
        self.base = base.rstrip("/")
        self.key = key
        self.secret = secret
        self._offset_ms = 0
        self._synced = False
        self._filters: dict[str, dict] = {}
        self._filters_at: dict[str, float] = {}

    # ------------------------------------------------------------ 基础

    @property
    def configured(self) -> bool:
        return bool(self.key and self.secret)

    @property
    def is_testnet(self) -> bool:
        return "testnet" in self.base

    def _now_ms(self) -> int:
        return int(time.time() * 1000) + self._offset_ms

    def _sync_time(self) -> None:
        try:
            t0 = time.time()
            j = self._request("GET", "/fapi/v1/time", timeout=8, signed=False)
            local = int(t0 * 1000 + (time.time() - t0) * 500)
            self._offset_ms = int(j["serverTime"]) - local
            self._synced = True
        except Exception:
            self._offset_ms = 0

    def _sign(self, params: dict) -> str:
        q = urlencode(params, doseq=True)
        sig = hmac.new(self.secret.encode(), q.encode(), hashlib.sha256).hexdigest()
        return f"{q}&signature={sig}"

    def _request(self, method: str, path: str, params: dict | None = None,
                 signed: bool = True, timeout: float = 15, retries: int = 2) -> dict:
        params = dict(params or {})
        if signed and not self.configured:
            raise BinanceError("NO_KEY", "未配置 BINANCE_API_KEY / BINANCE_API_SECRET", path)
        headers = dict(_UA)
        if self.configured:
            headers["X-MBX-APIKEY"] = self.key

        last = None
        for attempt in range(retries + 1):
            try:
                if signed:
                    if not self._synced:
                        self._sync_time()
                    p = dict(params)
                    p["timestamp"] = self._now_ms()
                    p.setdefault("recvWindow", 5000)
                    url = f"{self.base}{path}?{self._sign(p)}"
                    resp = requests.request(method, url, headers=headers, timeout=timeout)
                else:
                    resp = requests.request(method, f"{self.base}{path}", params=params,
                                            headers=headers, timeout=timeout)
                if resp.status_code < 400:
                    if method == "POST":
                        apilog.record("binance", method, path, params, True, 0, "ok")
                    return resp.json()
                try:
                    j = resp.json()
                except Exception:
                    j = {}
                code, msg = j.get("code"), j.get("msg") or resp.text[:200]
                apilog.record("binance", method, path, params, False, code, msg)
                if code == -1021 and attempt < retries and signed:  # 时间戳偏差，重新对时
                    self._synced = False
                    last = BinanceError(code, msg, path)
                    continue
                if signed and method == "POST":  # 下单不做盲目重试，避免重复成交
                    raise BinanceError(code, msg, path)
                if 500 <= resp.status_code < 600 and attempt < retries:
                    last = BinanceError(code, msg, path)
                    time.sleep(1.5 * (attempt + 1))
                    continue
                raise BinanceError(code, msg, path)
            except (requests.RequestException, ValueError) as e:
                last = e
                if method == "POST" or attempt >= retries:
                    break
                time.sleep(1.5 * (attempt + 1))
        raise BinanceError("NET", f"请求失败: {last}", path)

    # ------------------------------------------------------------ 行情 / 规则

    def mark_price(self, symbol: str) -> dict:
        j = self._request("GET", "/fapi/v1/premiumIndex", {"symbol": symbol}, signed=False)
        return {"mark": float(j["markPrice"]), "index": float(j.get("indexPrice") or 0),
                "funding": float(j.get("lastFundingRate") or 0),
                "time": int(j.get("time") or 0)}

    def filters(self, symbol: str) -> dict:
        hit = self._filters.get(symbol)
        if hit and time.time() - float(self._filters_at.get(symbol) or 0) < 600:
            return hit
        j = self._request("GET", "/fapi/v1/exchangeInfo", {"symbol": symbol}, signed=False, timeout=20)
        rows = j.get("symbols") or []
        for row in rows:
            if row.get("symbol") != symbol:
                continue
            out = {"tick": 0.01, "step": 0.001, "min_qty": 0.001, "min_notional": 5.0}
            for f in row.get("filters") or []:
                ft = f.get("filterType")
                if ft == "PRICE_FILTER":
                    out["tick"] = float(f["tickSize"])
                elif ft == "LOT_SIZE":
                    out["step"] = float(f["stepSize"])
                    out["min_qty"] = float(f["minQty"])
                elif ft in ("MIN_NOTIONAL", "NOTIONAL"):
                    out["min_notional"] = float(f.get("notional") or f.get("minNotional") or 5.0)
            self._filters[symbol] = out
            self._filters_at[symbol] = time.time()
            return out
        raise BinanceError("SYMBOL", f"symbol not found: {symbol}")

    def top_movers(self, limit: int = 20, quote: str = "USDT") -> list[dict]:
        rows = self._request("GET", "/fapi/v1/ticker/24hr", signed=False, timeout=20) or []
        out = []
        for r in rows:
            sym = str(r.get("symbol") or "")
            if not sym.endswith(quote) or "_" in sym:
                continue
            try:
                out.append({
                    "symbol": sym,
                    "price": float(r.get("lastPrice") or 0),
                    "quote_volume": float(r.get("quoteVolume") or 0),
                    "chg_pct": float(r.get("priceChangePercent") or 0),
                    "high": float(r.get("highPrice") or 0),
                    "low": float(r.get("lowPrice") or 0),
                    "count": int(float(r.get("count") or 0)),
                })
            except Exception:
                continue
        out.sort(key=lambda x: (x["quote_volume"], abs(x["chg_pct"])), reverse=True)
        return out[:max(1, int(limit))]

    @staticmethod
    def round_qty(qty: float, step: float) -> float:
        d = Decimal(str(qty)).quantize(Decimal(str(step)), rounding=ROUND_DOWN)
        return float(d)

    @staticmethod
    def round_price(price: float, tick: float) -> float:
        d = Decimal(str(price)).quantize(Decimal(str(tick)), rounding=ROUND_HALF_UP)
        return float(d)

    # ------------------------------------------------------------ 账户

    def account(self) -> dict:
        j = self._request("GET", "/fapi/v2/account", timeout=15)
        assets = {a.get("asset"): a for a in (j.get("assets") or [])}
        usdt = assets.get("USDT") or {}
        return {
            "wallet": float(j.get("totalWalletBalance") or 0),
            "equity": float(j.get("totalMarginBalance") or 0),
            "available": float(j.get("availableBalance") or 0),
            "unrealized": float(j.get("totalUnrealizedProfit") or 0),
            "usdt_wallet": float(usdt.get("walletBalance") or 0),
            "usdt_available": float(usdt.get("availableBalance") or 0),
        }

    def dual_side(self) -> bool:
        try:
            j = self._request("GET", "/fapi/v1/positionSide/dual", timeout=10)
            return bool(j.get("dualSidePosition"))
        except BinanceError:
            return False

    def position(self, symbol: str) -> dict:
        rows = self._request("GET", "/fapi/v2/positionRisk", {"symbol": symbol}, timeout=15)
        if isinstance(rows, dict):
            rows = [rows]
        row = next((r for r in rows or [] if r.get("symbol") == symbol), None)
        if not row:
            return {"side": "FLAT", "qty": 0.0, "entry": 0.0, "mark": 0.0,
                    "unrealized": 0.0, "leverage": 0, "liq": 0.0, "raw": {}}
        amt = float(row.get("positionAmt") or 0)
        side = "LONG" if amt > 0 else ("SHORT" if amt < 0 else "FLAT")
        return {
            "side": side, "qty": abs(amt), "entry": float(row.get("entryPrice") or 0),
            "mark": float(row.get("markPrice") or 0),
            "unrealized": float(row.get("unRealizedProfit") or 0),
            "leverage": int(float(row.get("leverage") or 0)),
            "liq": float(row.get("liquidationPrice") or 0),
            "raw": row,
        }

    def open_orders(self, symbol: str) -> list[dict]:
        rows = self._request("GET", "/fapi/v1/openOrders", {"symbol": symbol}, timeout=15)
        return rows or []

    # ------------------------------------------------------------ 设置

    def set_leverage(self, symbol: str, leverage: int) -> None:
        self._request("POST", "/fapi/v1/leverage", {"symbol": symbol, "leverage": int(leverage)})

    def set_margin_type(self, symbol: str, margin_type: str = "CROSSED") -> None:
        try:
            self._request("POST", "/fapi/v1/marginType",
                          {"symbol": symbol, "marginType": margin_type.upper()})
        except BinanceError as e:
            if e.code not in (-4046, "NO_KEY"):
                raise

    # ------------------------------------------------------------ 下单

    def market_order(self, symbol: str, side: str, qty: float,
                     reduce_only: bool = False, position_side: str | None = None,
                     cid: str | None = None) -> dict:
        p = {"symbol": symbol, "side": side.upper(), "type": "MARKET",
             "quantity": f"{qty:.8f}".rstrip("0").rstrip(".")}
        if position_side:
            p["positionSide"] = position_side
        elif reduce_only:
            p["reduceOnly"] = "true"
        if cid:
            p["newClientOrderId"] = cid[:36]
        return self._request("POST", "/fapi/v1/order", p, timeout=20, retries=0)

    def limit_order(self, symbol: str, side: str, qty: float, price: float,
                    post_only: bool = True, position_side: str | None = None,
                    cid: str | None = None, stop_price: float | None = None,
                    tp_price: float | None = None,
                    working_type: str = "MARK_PRICE") -> dict:
        """限价单。post_only=True 用 GTX（只做 Maker，会立刻吃单则被交易所拒绝）。"""
        tif = "GTX" if post_only else "GTC"
        p = {"symbol": symbol, "side": side.upper(), "type": "LIMIT", "timeInForce": tif,
             "quantity": f"{qty:.8f}".rstrip("0").rstrip("."),
             "price": f"{price:.8f}".rstrip("0").rstrip(".")}
        if position_side:
            p["positionSide"] = position_side
        if cid:
            p["newClientOrderId"] = cid[:36]
        return self._request("POST", "/fapi/v1/order", p, timeout=20, retries=0)

    def order_fill(self, symbol: str, order_id: int) -> dict:
        """归一化成交状态：status / filled（基础币数量）/ avg_price。"""
        j = self.query_order(symbol, order_id)
        return {"status": str(j.get("status") or "").upper(),
                "filled": float(j.get("executedQty") or 0),
                "avg_price": float(j.get("avgPrice") or 0), "raw": j}

    def _close_position_order(self, kind: str, symbol: str, side: str, stop_price: float,
                              position_side: str | None, working_type: str,
                              cid: str | None) -> dict:
        p = {"symbol": symbol, "side": side.upper(), "type": kind,
             "stopPrice": f"{stop_price:.8f}".rstrip("0").rstrip("."),
             "closePosition": "true", "workingType": working_type.upper()}
        if position_side:
            p["positionSide"] = position_side
        if cid:
            p["newClientOrderId"] = cid[:36]
        return self._request("POST", "/fapi/v1/order", p, timeout=20, retries=0)

    def stop_market(self, symbol: str, side: str, stop_price: float,
                    position_side: str | None = None, working_type: str = "MARK_PRICE",
                    cid: str | None = None) -> dict:
        return self._close_position_order("STOP_MARKET", symbol, side, stop_price,
                                          position_side, working_type, cid)

    def take_profit_market(self, symbol: str, side: str, stop_price: float,
                           position_side: str | None = None, working_type: str = "MARK_PRICE",
                           cid: str | None = None) -> dict:
        return self._close_position_order("TAKE_PROFIT_MARKET", symbol, side, stop_price,
                                          position_side, working_type, cid)

    def cancel_order(self, symbol: str, order_id: int) -> None:
        self._request("DELETE", "/fapi/v1/order", {"symbol": symbol, "orderId": int(order_id)},
                      timeout=15)

    def cancel_all(self, symbol: str) -> None:
        try:
            self._request("DELETE", "/fapi/v1/allOpenOrders", {"symbol": symbol}, timeout=15)
        except BinanceError as e:
            if e.code != -2011:  # 无挂单
                raise

    def query_order(self, symbol: str, order_id: int) -> dict:
        return self._request("GET", "/fapi/v1/order",
                             {"symbol": symbol, "orderId": int(order_id)}, timeout=15)

    # ------------------------------------------------------------ 成交

    def user_trades(self, symbol: str, start_ms: int, limit: int = 200) -> list[dict]:
        rows = self._request("GET", "/fapi/v1/userTrades",
                             {"symbol": symbol, "startTime": int(start_ms), "limit": int(limit)},
                             timeout=20)
        return rows or []

    def fills_summary(self, symbol: str, start_ms: int) -> dict:
        """区间成交汇总：已实现盈亏、手续费、加权成交价。"""
        rows = self.user_trades(symbol, start_ms)
        pnl = sum(float(r.get("realizedPnl") or 0) for r in rows)
        fee = sum(float(r.get("commission") or 0) for r in rows)
        qty = sum(abs(float(r.get("qty") or 0)) for r in rows)
        notional = sum(abs(float(r.get("qty") or 0)) * float(r.get("price") or 0) for r in rows)
        return {"trades": len(rows), "realized_pnl": round(pnl, 6), "commission": round(fee, 6),
                "qty": round(qty, 8), "avg_price": round(notional / qty, 2) if qty else None}


def create():
    """按 config.exchange 创建交易所客户端（binance / okx）。"""
    cfg = config.load()
    name = str(cfg.get("exchange") or "binance").lower()
    if name == "okx":
        from .okx import OkxFutures
        return OkxFutures(cfg)
    if name == "binance":
        return BinanceFutures()
    raise ExchangeError("EXCHANGE", f"不支持的交易所: {name}（可选 binance / okx）")
