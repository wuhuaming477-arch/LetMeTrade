# -*- coding: utf-8 -*-
"""真实持仓账本（SQLite）：分批持仓、T+1 可卖数量、指令与成交记录。

表结构
  lots         每笔买入的批次（shares/cost/buy_date），T+1 按批次判断可卖
  account      现金余额（单行）
  instructions 每日唯一指令，次日按当日最高/最低价核对是否触发
  trades       实际成交流水
"""

from __future__ import annotations

import datetime as dt
import sqlite3
from pathlib import Path

from . import config

DB_PATH = config.ROOT / "data" / "portfolio.db"

_SCHEMA = """
CREATE TABLE IF NOT EXISTS lots(
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    symbol TEXT NOT NULL,
    name TEXT NOT NULL,
    shares REAL NOT NULL,
    cost REAL NOT NULL,
    buy_date TEXT NOT NULL,
    created_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS account(
    id INTEGER PRIMARY KEY CHECK(id = 1),
    cash REAL NOT NULL
);
CREATE TABLE IF NOT EXISTS instructions(
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    date TEXT NOT NULL,
    session TEXT,
    action TEXT NOT NULL,
    symbol TEXT,
    name TEXT,
    price_low REAL,
    price_high REAL,
    shares REAL,
    amount REAL,
    stop_loss REAL,
    take_profit REAL,
    status TEXT NOT NULL DEFAULT 'pending',
    check_date TEXT,
    check_high REAL,
    check_low REAL,
    fill_price REAL,
    note TEXT,
    created_at TEXT NOT NULL,
    sell_symbol TEXT,
    sell_name TEXT,
    sell_shares REAL,
    sell_price_low REAL,
    sell_price_high REAL,
    buy_symbol TEXT,
    buy_name TEXT,
    buy_shares REAL,
    buy_price_low REAL,
    buy_price_high REAL,
    invalidate TEXT
);
CREATE TABLE IF NOT EXISTS trades(
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    date TEXT NOT NULL,
    symbol TEXT NOT NULL,
    name TEXT,
    action TEXT NOT NULL,
    price REAL NOT NULL,
    shares REAL NOT NULL,
    amount REAL NOT NULL,
    instruction_id INTEGER,
    created_at TEXT NOT NULL
);
"""


def _conn() -> sqlite3.Connection:
    DB_PATH.parent.mkdir(parents=True, exist_ok=True)
    c = sqlite3.connect(DB_PATH)
    c.row_factory = sqlite3.Row
    c.executescript(_SCHEMA)
    _migrate(c)
    return c


# SWITCH（转仓）新增列；老库用 ALTER TABLE 补齐，不丢数据
_EXTRA_COLUMNS = {
    "sell_symbol": "TEXT", "sell_name": "TEXT", "sell_shares": "REAL",
    "sell_price_low": "REAL", "sell_price_high": "REAL",
    "buy_symbol": "TEXT", "buy_name": "TEXT", "buy_shares": "REAL",
    "buy_price_low": "REAL", "buy_price_high": "REAL",
    "invalidate": "TEXT",
}


def _migrate(c: sqlite3.Connection) -> None:
    cols = {r["name"] for r in c.execute("PRAGMA table_info(instructions)")}
    for name, typ in _EXTRA_COLUMNS.items():
        if name not in cols:
            c.execute(f"ALTER TABLE instructions ADD COLUMN {name} {typ}")
    c.commit()


def _now() -> str:
    return dt.datetime.now().strftime("%Y-%m-%d %H:%M:%S")


def init(cash: float | None = None) -> None:
    with _conn() as c:
        if cash is not None:
            c.execute("INSERT OR REPLACE INTO account(id, cash) VALUES(1, ?)", (float(cash),))
        elif c.execute("SELECT 1 FROM account WHERE id=1").fetchone() is None:
            c.execute("INSERT INTO account(id, cash) VALUES(1, 0)")


def cash() -> float:
    with _conn() as c:
        row = c.execute("SELECT cash FROM account WHERE id=1").fetchone()
        return float(row["cash"]) if row else 0.0


def set_cash(amount: float) -> None:
    with _conn() as c:
        c.execute("INSERT OR REPLACE INTO account(id, cash) VALUES(1, ?)", (float(amount),))


def positions() -> list[dict]:
    """聚合批次为持仓，同时给出 T+1 可卖数量。"""
    today = dt.date.today().isoformat()
    with _conn() as c:
        rows = c.execute(
            "SELECT symbol, name, SUM(shares) AS shares, SUM(shares*cost)/SUM(shares) AS cost,"
            " MIN(buy_date) AS buy_date,"
            " SUM(CASE WHEN buy_date < ? THEN shares ELSE 0 END) AS sellable"
            " FROM lots WHERE shares > 0 GROUP BY symbol, name ORDER BY symbol",
            (today,),
        ).fetchall()
    return [dict(r) for r in rows]


def set_position(symbol: str, name: str, shares: float, cost: float, buy_date: str | None = None) -> None:
    """覆盖式设置某标的持仓（把旧批次清零后写入一个批次）。"""
    buy_date = buy_date or (dt.date.today() - dt.timedelta(days=1)).isoformat()
    with _conn() as c:
        c.execute("DELETE FROM lots WHERE symbol=?", (symbol,))
        if shares > 0:
            c.execute(
                "INSERT INTO lots(symbol, name, shares, cost, buy_date, created_at) VALUES(?,?,?,?,?,?)",
                (symbol, name, float(shares), float(cost), buy_date, _now()),
            )


def remove_position(symbol: str) -> None:
    with _conn() as c:
        c.execute("DELETE FROM lots WHERE symbol=?", (symbol,))


def available(symbol: str) -> float:
    for p in positions():
        if p["symbol"] == symbol:
            return float(p["sellable"] or 0)
    return 0.0


def add_trade(date: str, symbol: str, name: str, action: str, price: float, shares: float, instruction_id: int | None = None) -> None:
    with _conn() as c:
        c.execute(
            "INSERT INTO trades(date, symbol, name, action, price, shares, amount, instruction_id, created_at)"
            " VALUES(?,?,?,?,?,?,?,?,?)",
            (date, symbol, name, action, float(price), float(shares), float(price) * float(shares), instruction_id, _now()),
        )


def apply_buy(symbol: str, name: str, shares: float, price: float, date: str) -> None:
    with _conn() as c:
        c.execute(
            "INSERT INTO lots(symbol, name, shares, cost, buy_date, created_at) VALUES(?,?,?,?,?,?)",
            (symbol, name, float(shares), float(price), date, _now()),
        )
        c.execute("UPDATE account SET cash = cash - ? WHERE id=1", (float(shares) * float(price),))


def apply_sell(symbol: str, shares: float, price: float, date: str) -> float:
    """FIFO + T+1：只消耗 buy_date < date 的批次，返回实际卖出股数。"""
    left = float(shares)
    sold = 0.0
    with _conn() as c:
        rows = c.execute(
            "SELECT id, shares FROM lots WHERE symbol=? AND buy_date < ? AND shares > 0 ORDER BY buy_date, id",
            (symbol, date),
        ).fetchall()
        for r in rows:
            if left <= 1e-9:
                break
            take = min(float(r["shares"]), left)
            c.execute("UPDATE lots SET shares = shares - ? WHERE id=?", (take, r["id"]))
            left -= take
            sold += take
        c.execute("DELETE FROM lots WHERE shares <= 1e-9")
        c.execute("UPDATE account SET cash = cash + ? WHERE id=1", (sold * float(price),))
    return sold


# ---------------------------------------------------------------- 指令

def save_instruction(d: dict) -> int:
    with _conn() as c:
        cur = c.execute(
            "INSERT INTO instructions(date, session, action, symbol, name, price_low, price_high,"
            " shares, amount, stop_loss, take_profit, status, note, created_at,"
            " sell_symbol, sell_name, sell_shares, sell_price_low, sell_price_high,"
            " buy_symbol, buy_name, buy_shares, buy_price_low, buy_price_high, invalidate)"
            " VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
            (
                d["date"], d.get("session"), d["action"], d.get("symbol"), d.get("name"),
                d.get("price_low"), d.get("price_high"), d.get("shares"), d.get("amount"),
                d.get("stop_loss"), d.get("take_profit"), "pending", d.get("note"), _now(),
                d.get("sell_symbol"), d.get("sell_name"), d.get("sell_shares"),
                d.get("sell_price_low"), d.get("sell_price_high"),
                d.get("buy_symbol"), d.get("buy_name"), d.get("buy_shares"),
                d.get("buy_price_low"), d.get("buy_price_high"), d.get("invalidate"),
            ),
        )
        return int(cur.lastrowid)


def supersede_pending(today: str) -> int:
    """同一天的新指令覆盖旧指令（旧指令作废，不再参与结算）。"""
    with _conn() as c:
        cur = c.execute(
            "UPDATE instructions SET status='superseded' WHERE status='pending' AND date=?",
            (today,),
        )
        return cur.rowcount


def pending_before(today: str) -> list[dict]:
    with _conn() as c:
        rows = c.execute(
            "SELECT * FROM instructions WHERE status='pending' AND date < ? ORDER BY date, id",
            (today,),
        ).fetchall()
    return [dict(r) for r in rows]


def pending_today(today: str) -> list[dict]:
    with _conn() as c:
        rows = c.execute(
            "SELECT * FROM instructions WHERE status='pending' AND date = ? ORDER BY id",
            (today,),
        ).fetchall()
    return [dict(r) for r in rows]


def mark(instruction_id: int, status: str, check_date: str | None = None,
         high: float | None = None, low: float | None = None,
         fill_price: float | None = None, note: str | None = None) -> None:
    with _conn() as c:
        c.execute(
            "UPDATE instructions SET status=?, check_date=?, check_high=?, check_low=?, fill_price=?,"
            " note=COALESCE(?, note) WHERE id=?",
            (status, check_date, high, low, fill_price, note, instruction_id),
        )


def recent_instructions(limit: int = 6) -> list[dict]:
    with _conn() as c:
        rows = c.execute(
            "SELECT * FROM instructions ORDER BY date DESC, id DESC LIMIT ?", (limit,)
        ).fetchall()
    return [dict(r) for r in rows]


def stats() -> dict:
    """指令统计口径：executed（转仓两腿成交）与 filled（单腿成交）计入胜率分母；
    missed（未触价）、sold_only（只卖出未买入）、blocked_t1（T+1 锁定）不计入，
    因为这几类没有真正按计划建仓/离场。"""
    with _conn() as c:
        rows = c.execute("SELECT status, COUNT(*) AS n FROM instructions GROUP BY status").fetchall()
    counts = {r["status"]: int(r["n"]) for r in rows}
    counted = counts.get("executed", 0) + counts.get("filled", 0)
    return {"counts": counts, "win_rate_denominator": counted,
            "executed": counts.get("executed", 0), "filled": counts.get("filled", 0),
            "missed": counts.get("missed", 0), "sold_only": counts.get("sold_only", 0)}