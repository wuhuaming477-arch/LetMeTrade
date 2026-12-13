# -*- coding: utf-8 -*-
"""配置与 .env 加载。

密钥类（交易所 API、AI、SMTP）只放 .env；config.json 只放策略与执行参数。
"""

from __future__ import annotations

import json
import os
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
CONFIG_PATH = ROOT / "config.json"
_ENV_LOADED = False

DEFAULTS = {
    "exchange": "binance",
    "symbol": "BTCUSDT",
    "risk": {
        "risk_pct_per_trade": 1.0,
        "max_leverage": 10,
        "min_stop_pct": 0.3,
        "max_stop_pct": 4.0,
        "min_rr": 1.3,
        "max_notional_pct": 300,
        "daily_loss_limit_pct": 3.0,
        "max_trades_per_day": 8,
        "cooldown_min": 10,
    },
    "execution": {
        "live": True,
        "margin_type": "CROSSED",
        "working_type": "MARK_PRICE",
        "protect_fail_close": True,
        "entry_zone_tolerance_pct": 1.5,
        "protect_update_min_pct": 0.3,
        "entry_mode": "maker",
        "maker_offset_pct": 0.05,
        "maker_wait_sec": 40,
        "maker_unfilled": "cancel",
        "maker_reject_fallback": True,
    },
    "ai": {
        "recent_trades": 10,
        "recent_decisions": 6,
        "principles_chars": 1600,
        "patterns_chars": 2600,
        "lessons_chars": 1800,
        "max_tokens": 2400,
    },
    "mail": {
        "subject_prefix": "【AI自动交易】",
        "display_name": "AI自动交易",
    },
    "schedule": {
        "hourly_minute": 1,
        "weekly_weekday": "SUN",
        "weekly_time": "10:00",
    },
}


def _load_env() -> None:
    global _ENV_LOADED
    if _ENV_LOADED:
        return
    _ENV_LOADED = True
    p = ROOT / ".env"
    if not p.exists():
        return
    for raw in p.read_text(encoding="utf-8").splitlines():
        line = raw.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        k, v = line.split("=", 1)
        os.environ.setdefault(k.strip(), v.strip())


def load() -> dict:
    _load_env()
    cfg = json.loads(json.dumps(DEFAULTS))
    if CONFIG_PATH.exists():
        try:
            user = json.loads(CONFIG_PATH.read_text(encoding="utf-8"))
            for k, v in user.items():
                if isinstance(v, dict) and isinstance(cfg.get(k), dict):
                    cfg[k].update(v)
                else:
                    cfg[k] = v
        except Exception:
            pass
    return cfg


def env(name: str, default: str = "") -> str:
    _load_env()
    return (os.getenv(name) or default).strip()


def env_bool(name: str, default: bool = False) -> bool:
    v = env(name).lower()
    if not v:
        return default
    return v in ("1", "true", "yes", "on")


def binance_creds() -> tuple[str, str]:
    return env("BINANCE_API_KEY"), env("BINANCE_API_SECRET")


def okx_creds() -> tuple[str, str, str]:
    return env("OKX_API_KEY"), env("OKX_API_SECRET"), env("OKX_PASSPHRASE")


# ---------------------------------------------------------------- 交易品种

SYMBOLS = {
    "BTCUSDT": {"unit": "BTC", "yahoo": "BTC-USD", "coinbase": "BTC-USD",
                "htx": "btcusdt", "okx": "BTC-USDT"},
    "ETHUSDT": {"unit": "ETH", "yahoo": "ETH-USD", "coinbase": "ETH-USD",
                "htx": "ethusdt", "okx": "ETH-USDT"},
}


def symbol() -> str:
    s = str(load().get("symbol") or "BTCUSDT").upper()
    return s if s in SYMBOLS else "BTCUSDT"


def meta(sym: str | None = None) -> dict:
    return SYMBOLS.get((sym or symbol()).upper()) or SYMBOLS["BTCUSDT"]


def unit(sym: str | None = None) -> str:
    return meta(sym)["unit"]


def set_symbol(sym: str) -> str:
    """切换交易品种，写回 config.json。只接受白名单内的币种。"""
    s = str(sym or "").upper().replace("-", "").replace("/", "")
    if s and not s.endswith("USDT"):
        s += "USDT"
    if s not in SYMBOLS:
        raise ValueError(f"不支持的品种 {sym}（可选：{' / '.join(SYMBOLS)}）")
    data = {}
    if CONFIG_PATH.exists():
        try:
            data = json.loads(CONFIG_PATH.read_text(encoding="utf-8"))
        except Exception:
            data = {}
    data["symbol"] = s
    CONFIG_PATH.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")
    return s
