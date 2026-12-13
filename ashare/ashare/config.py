# -*- coding: utf-8 -*-
"""配置读写：项目根目录 config.json + .env（环境变量）。"""

from __future__ import annotations

import json
import os
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
CONFIG_PATH = ROOT / "config.json"
CACHE_DIR = ROOT / "cache"


def _load_env() -> None:
    """极简 .env 解析，不引入额外依赖；已存在的环境变量优先。"""
    p = ROOT / ".env"
    if not p.exists():
        return
    try:
        for line in p.read_text(encoding="utf-8").splitlines():
            line = line.strip()
            if not line or line.startswith("#") or "=" not in line:
                continue
            k, v = line.split("=", 1)
            os.environ.setdefault(k.strip(), v.strip().strip('"').strip("'"))
    except Exception:
        pass


_load_env()

DEFAULT = {
    "capital": 100000,
    "watchlist": ["600519", "300750", "601318", "000858", "002594", "600036", "601899", "688981"],
    # 报告默认观测篮子：科技 / 科创板 / 科创50
    "basket": ["588000", "512480", "688981", "688041", "688256", "002371"],
    "indices": ["sh000001", "sz399001", "sz399006", "sh000300", "sh000905", "sh000688"],
    "cache_ttl": {"quote": 30, "daily": 600, "minute": 300, "breadth": 600},
    "risk": {
        "short_max_pct": 15,
        "mid_max_pct": 25,
        "long_max_pct": 30,
        "cash_min_pct": 30,
        "short_risk_pct": 1.0,
        "mid_risk_pct": 3.0,
    },
    "mail": {"subject_prefix": "【A股三周期】"},
    "schedule": {"times": ["09:00", "12:45"], "weekdays": [1, 2, 3, 4, 5]},
    "ai": {"model": "gpt-4o-mini"},
}


def _merge(base: dict, extra: dict) -> dict:
    out = dict(base)
    for k, v in (extra or {}).items():
        if isinstance(v, dict) and isinstance(out.get(k), dict):
            out[k] = _merge(out[k], v)
        else:
            out[k] = v
    return out


def load() -> dict:
    _load_env()  # 允许运行中新增 .env 配置（已存在的变量不覆盖）
    if not CONFIG_PATH.exists():
        save(DEFAULT)
        return json.loads(json.dumps(DEFAULT))
    with open(CONFIG_PATH, "r", encoding="utf-8") as f:
        return _merge(DEFAULT, json.load(f))


def save(cfg: dict) -> None:
    CONFIG_PATH.parent.mkdir(parents=True, exist_ok=True)
    with open(CONFIG_PATH, "w", encoding="utf-8") as f:
        json.dump(cfg, f, ensure_ascii=False, indent=2)


def update_env(values: dict) -> None:
    """写入/更新 .env，保留注释与其他键。"""
    p = ROOT / ".env"
    lines = p.read_text(encoding="utf-8").splitlines() if p.exists() else []
    remain = dict(values)
    out = []
    for line in lines:
        s = line.strip()
        if s and not s.startswith("#") and "=" in s:
            k = s.split("=", 1)[0].strip()
            if k in remain:
                out.append(f"{k}={remain.pop(k)}")
                continue
        out.append(line)
    for k, v in remain.items():
        out.append(f"{k}={v}")
    p.write_text("\n".join(out) + "\n", encoding="utf-8")
    for k, v in values.items():
        os.environ[k] = str(v)


def add(symbol: str) -> bool:
    cfg = load()
    sym = symbol.strip()
    if sym in cfg["watchlist"]:
        return False
    cfg["watchlist"].append(sym)
    save(cfg)
    return True


def remove(symbol: str) -> bool:
    cfg = load()
    sym = symbol.strip()
    if sym not in cfg["watchlist"]:
        return False
    cfg["watchlist"].remove(sym)
    save(cfg)
    return True