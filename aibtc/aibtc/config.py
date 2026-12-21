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
    "multi_symbol": {
        "enabled": False,
        "max_positions": 3,
        "min_quote_volume": 5_000_000,
        "min_change_pct": 0.8,
        "candidate_limit": 6,
    },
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
        "taker_min_confidence": 0.8,
        "maker_entry_tolerance_pct": 3.0,
        "maker_offset_pct": 0.05,
        "maker_wait_sec": 40,
        "maker_unfilled": "keep",
        "maker_reject_fallback": False,
        "maker_reprice_min_pct": 0.2,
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
    # 激进高频模式：由 .env 的 TRADING_MODE=aggressive 启用；关闭后完全回退到上面的稳健参数
    "aggressive": {
        "risk": {
            "risk_pct_per_trade": 2.5,
            "max_risk_pct": 5.0,
            "max_leverage": 20,
            "min_stop_pct": 0.2,
            "max_stop_pct": 6.0,
            "min_rr": 1.0,
            "max_notional_pct": 800,
            "daily_loss_limit_pct": 8.0,
            "max_trades_per_day": 96,
            "cooldown_min": 0,
        },
        "execution": {
            "entry_mode": "maker",
            "taker_min_confidence": 0.8,
            "maker_entry_tolerance_pct": 3.0,
            "maker_offset_pct": 0.05,
            "entry_zone_tolerance_pct": 0.8,
            "protect_update_min_pct": 0.1,
            "maker_unfilled": "keep",
            "maker_reject_fallback": False,
            "maker_reprice_min_pct": 0.2,
            "compound": True,
            "compound_factor": 1.0,
            "arbitrage": True,
        },
        "ai": {
            "recent_trades": 3,
            "recent_decisions": 2,
            "principles_chars": 500,
            "patterns_chars": 600,
            "lessons_chars": 400,
            "evolution_chars": 600,
            "max_tokens": 900,
        },
    },
}

# 激进模式下可用 .env 覆盖的数值/开关（键为 config 字段，值为 env 变量名）
_AGG_RISK_ENV = {
    "risk_pct_per_trade": "AGG_RISK_PCT",
    "max_risk_pct": "AGG_MAX_RISK_PCT",
    "max_leverage": "AGG_MAX_LEVERAGE",
    "min_stop_pct": "AGG_MIN_STOP_PCT",
    "max_stop_pct": "AGG_MAX_STOP_PCT",
    "min_rr": "AGG_MIN_RR",
    "max_notional_pct": "AGG_MAX_NOTIONAL_PCT",
    "daily_loss_limit_pct": "AGG_DAILY_LOSS_LIMIT_PCT",
    "max_trades_per_day": "AGG_MAX_TRADES_PER_DAY",
    "cooldown_min": "AGG_COOLDOWN_MIN",
}
_AGG_EXEC_ENV = {
    "entry_mode": "AGG_ENTRY_MODE",
    "taker_min_confidence": "AGG_TAKER_MIN_CONF",
    "maker_entry_tolerance_pct": "AGG_MAKER_ENTRY_TOL_PCT",
    "entry_zone_tolerance_pct": "AGG_ENTRY_TOL_PCT",
    "protect_update_min_pct": "AGG_PROTECT_MIN_PCT",
    "compound": "AGG_COMPOUND",
    "compound_factor": "AGG_COMPOUND_FACTOR",
    "arbitrage": "AGG_ARBITRAGE",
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
    cfg["_mode"] = trading_mode(cfg)
    if cfg["_mode"] == "aggressive":
        aggressive_overrides(cfg)
    return cfg


def trading_mode(cfg: dict | None = None) -> str:
    """aggressive=激进高频；其余一律按原稳健模式运行。"""
    v = (env("TRADING_MODE") or (cfg or {}).get("trading_mode") or "").strip().lower()
    if env_bool("AGGRESSIVE_MODE") or v in ("aggressive", "激进", "highfreq"):
        return "aggressive"
    return "steady"


def is_aggressive(cfg: dict | None = None) -> bool:
    mode = (cfg or {}).get("_mode")
    return (mode or trading_mode(cfg)) == "aggressive"


def interval_min(cfg: dict | None = None) -> int:
    """交易间隔（分钟）。激进模式用 TRADE_INTERVAL_MIN（默认 15）；
    稳健模式固定回退到原来的 60 分钟，除非显式设置 STEADY_INTERVAL_MIN。"""
    agg = is_aggressive(cfg)
    raw = env("TRADE_INTERVAL_MIN") if agg else env("STEADY_INTERVAL_MIN")
    if raw:
        try:
            return max(1, min(1440, int(float(raw))))
        except ValueError:
            pass
    return 15 if agg else 60


def allow_flat(cfg: dict | None = None) -> bool:
    """Whether FLAT is allowed. Env overrides config; aggressive default is False."""
    cfg = cfg or load()
    agg = is_aggressive(cfg)
    raw = env("ALLOW_FLAT" if agg else "STEADY_ALLOW_FLAT").strip().lower()
    if raw:
        return raw in ("1", "true", "yes", "on")
    # config override
    if agg:
        a = cfg.get("aggressive") or {}
        if "allow_flat" in a:
            return bool(a.get("allow_flat"))
    if "allow_flat" in cfg:
        return bool(cfg.get("allow_flat"))
    return not agg


def _coerce(value, raw: str):
    if isinstance(value, bool):
        return raw.strip().lower() in ("1", "true", "yes", "on")
    if isinstance(value, int) and not isinstance(value, bool):
        return int(float(raw))
    if isinstance(value, float):
        return float(raw)
    return raw


def aggressive_overrides(cfg: dict) -> None:
    """把 aggressive 段与 AGG_* 环境变量覆盖进实际生效配置。"""
    ag = cfg.get("aggressive") or {}
    for section in ("risk", "execution", "ai"):
        patch = ag.get(section)
        if isinstance(patch, dict):
            cfg[section].update(patch)
    for key, var in _AGG_RISK_ENV.items():
        raw = env(var)
        if raw and key in cfg["risk"]:
            try:
                cfg["risk"][key] = _coerce(cfg["risk"][key], raw)
            except (TypeError, ValueError):
                pass
    for key, var in _AGG_EXEC_ENV.items():
        raw = env(var)
        if raw and key in cfg["execution"]:
            try:
                cfg["execution"][key] = _coerce(cfg["execution"][key], raw)
            except (TypeError, ValueError):
                pass
    if env("AGG_EVOLVE"):
        cfg["execution"]["evolve_each_trade"] = env_bool("AGG_EVOLVE")
    else:
        cfg["execution"].setdefault("evolve_each_trade", True)


def env(name: str, default: str = "") -> str:
    _load_env()
    return (os.getenv(name) or default).strip()


def env_bool(name: str, default: bool = False) -> bool:
    v = env(name).lower()
    if not v:
        return default
    return v in ("1", "true", "yes", "on")


def save(cfg: dict) -> None:
    """Save configuration to config.json file."""
    CONFIG_PATH = config.ROOT / "config.json"
    CONFIG_PATH.parent.mkdir(parents=True, exist_ok=True)
    CONFIG_PATH.write_text(json.dumps(cfg, ensure_ascii=False, indent=2), encoding="utf-8")


def binance_creds() -> tuple[str, str]:
    return env("BINANCE_API_KEY"), env("BINANCE_API_SECRET")


def okx_creds() -> tuple[str, str, str]:
    return env("OKX_API_KEY"), env("OKX_API_SECRET"), env("OKX_PASSPHRASE")


# ---------------------------------------------------------------- 交易品种

# 预置常用币种的外部行情映射；未列出的 USDT 永续也可交易（自动推导映射）。
# 系统会自动筛选流动性高、波动大的币种进行交易
SYMBOLS = {
    "BTCUSDT": {"unit": "BTC", "yahoo": "BTC-USD", "coinbase": "BTC-USD",
                "htx": "btcusdt", "okx": "BTC-USDT"},
    "ETHUSDT": {"unit": "ETH", "yahoo": "ETH-USD", "coinbase": "ETH-USD",
                "htx": "ethusdt", "okx": "ETH-USDT"},
    "DOGEUSDT": {"unit": "DOGE", "yahoo": "DOGE-USD", "coinbase": "DOGE-USD",
                 "htx": "dogusdt", "okx": "DOGE-USDT"},
    "SOLUSDT": {"unit": "SOL", "yahoo": "SOL-USD", "coinbase": "SOL-USD",
                "htx": "solusdt", "okx": "SOL-USDT"},
    "ADAUSDT": {"unit": "ADA", "yahoo": "ADA-USD", "coinbase": "ADA-USD",
                "htx": "adausdt", "okx": "ADA-USDT"},
    "DOTUSDT": {"unit": "DOT", "yahoo": "DOT-USD", "coinbase": "DOT-USD",
                "htx": "dotusdt", "okx": "DOT-USDT"},
}

_RUNTIME_SYMBOL: str | None = None


def _norm_symbol(sym: str | None) -> str:
    s = str(sym or "").upper().replace("-", "").replace("/", "").replace("_", "").strip()
    if not s:
        return ""
    # OKX 形式如 ETH-USDT-SWAP / ETH-USDT
    if s.endswith("USDTSWAP"):
        s = s[:-4]
    if s.endswith("SWAP") and "USDT" in s:
        s = s[:-4]
    if not s.endswith("USDT") and s.isalpha():
        s += "USDT"
    return s


def symbol() -> str:
    if _RUNTIME_SYMBOL:
        return _RUNTIME_SYMBOL
    s = _norm_symbol(load().get("symbol") or env("SYMBOL") or "BTCUSDT")
    return s or "BTCUSDT"


def meta(sym: str | None = None) -> dict:
    s = _norm_symbol(sym or symbol())
    if s in SYMBOLS:
        return dict(SYMBOLS[s])
    base = s[:-4] if s.endswith("USDT") else s
    base = base or "BTC"
    # 自动推导：大多数主流币在 Yahoo/Coinbase 为 BASE-USD；无则数据源会自动降级。
    return {
        "unit": base,
        "yahoo": f"{base}-USD",
        "coinbase": f"{base}-USD",
        "htx": s.lower(),
        "okx": f"{base}-USDT",
    }


def unit(sym: str | None = None) -> str:
    return meta(sym)["unit"]


def set_runtime_symbol(sym: str | None) -> str:
    """Set runtime symbol for current process only (no config write)."""
    global _RUNTIME_SYMBOL
    _RUNTIME_SYMBOL = _norm_symbol(sym) or None
    return _RUNTIME_SYMBOL or ""


def set_symbol(sym: str, persist: bool = True) -> str:
    """Switch symbol. persist=True writes config.json; False means runtime only."""
    s = _norm_symbol(sym)
    if not s or not s.endswith("USDT") or len(s) <= 4:
        raise ValueError(f"Unsupported symbol {sym} (need *USDT perpetual, e.g. DOGEUSDT)")
    if not persist:
        return set_runtime_symbol(s)
    data = {}
    if CONFIG_PATH.exists():
        try:
            data = json.loads(CONFIG_PATH.read_text(encoding="utf-8"))
        except Exception:
            data = {}
    data["symbol"] = s
    CONFIG_PATH.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")
    return s
