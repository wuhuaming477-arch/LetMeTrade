# -*- coding: utf-8 -*-
"""本地缓存：pandas pickle，按 TTL 判断新鲜度。

缓存目录在项目根目录 cache/，可随时删除。
"""

from __future__ import annotations

import time
from pathlib import Path

import pandas as pd

from . import config

CACHE_DIR = config.CACHE_DIR


def _path(name: str) -> Path:
    CACHE_DIR.mkdir(parents=True, exist_ok=True)
    return CACHE_DIR / f"{name}.pkl"


def load(name: str, ttl: int):
    p = _path(name)
    if not p.exists():
        return None
    if ttl > 0 and time.time() - p.stat().st_mtime > ttl:
        return None
    try:
        return pd.read_pickle(p)
    except Exception:
        return None


def save(name: str, df: pd.DataFrame) -> None:
    try:
        df.to_pickle(_path(name))
    except Exception:
        pass


def info() -> list[dict]:
    CACHE_DIR.mkdir(parents=True, exist_ok=True)
    rows = []
    for p in sorted(CACHE_DIR.glob("*.pkl")):
        rows.append(
            {
                "name": p.stem,
                "size_kb": round(p.stat().st_size / 1024, 1),
                "age_sec": int(time.time() - p.stat().st_mtime),
            }
        )
    return rows


def clear() -> int:
    n = 0
    for p in CACHE_DIR.glob("*.pkl"):
        try:
            p.unlink()
            n += 1
        except Exception:
            pass
    return n