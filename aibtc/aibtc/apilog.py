# -*- coding: utf-8 -*-
"""交易所 API 调用结果日志（logs/api.jsonl）。

只记录写操作（POST 下单/撤单/设置）与非零错误码，避免行情轮询刷屏。
绝不记录密钥、签名、passphrase 等 headers；body 仅保留下单业务参数。
每行一条 JSON，便于按时间追溯「为什么这单没成」。
"""

from __future__ import annotations

import datetime as dt
import json

from . import config

_MAX = 5000  # 最多保留 5000 行，防止无限增长


def record(exchange: str, method: str, path: str, body: dict | list | None,
           ok: bool, code: str | int | None, msg: str = "",
           data: list | dict | None = None) -> None:
    """把一次 API 调用结果追加到日志。失败不影响主流程。"""
    try:
        rec = {
            "ts": dt.datetime.now().isoformat(timespec="seconds"),
            "ex": exchange,
            "method": str(method),
            "path": str(path),
            "ok": bool(ok),
            "code": str(code) if code is not None else None,
            "msg": str(msg)[:300],
            "body": _slim(body),
            "result": _slim(data),
        }
        p = config.ROOT / "logs" / "api.jsonl"
        p.parent.mkdir(parents=True, exist_ok=True)
        with open(p, "a", encoding="utf-8") as f:
            f.write(json.dumps(rec, ensure_ascii=False) + "\n")
        _trim(p)
    except Exception:
        pass


def _slim(v) -> object:
    """只保留可序列化的浅层业务字段，截断长文本。"""
    if isinstance(v, dict):
        return {str(k): (str(x)[:120] if isinstance(x, (str, int, float)) and len(str(x)) > 120 else x)
                for k, x in v.items() if not str(k).lower().startswith(("key", "secret", "sign", "pass", "token"))}
    if isinstance(v, list):
        return [_slim(x) for x in v[:5]]
    if isinstance(v, (str, int, float, bool)) or v is None:
        s = str(v)
        return s[:300] if len(s) > 300 else v
    return str(v)[:300]


def _trim(p) -> None:
    try:
        lines = p.read_text(encoding="utf-8").splitlines()
        if len(lines) > _MAX:
            p.write_text("\n".join(lines[-_MAX:]) + "\n", encoding="utf-8")
    except Exception:
        pass
