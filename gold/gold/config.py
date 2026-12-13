# -*- coding: utf-8 -*-
"""配置与 .env 加载（与 ashare 项目相同的键名，便于直接拷贝 .env）。"""

from __future__ import annotations

import json
import os
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
CONFIG_PATH = ROOT / "config.json"
_ENV_LOADED = False

DEFAULTS = {
    "risk_budget_pct": 0.5,
    "max_leverage": 20,
    "min_rr": 1.2,
    "max_stop_pct": 3.0,
    "mail": {"subject_prefix": "【黄金日内指令】"},
    "schedule": {"time": "09:00", "weekdays": [1, 2, 3, 4, 5]},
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