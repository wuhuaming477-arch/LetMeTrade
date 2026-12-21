# -*- coding: utf-8 -*-
"""模型调用：OpenAI 兼容协议 + 主/备自动降级（沿用 ashare 的 .env 配置）。"""

from __future__ import annotations

import json
import os
import re
import sys
import time

import requests

from . import config

LAST_USED = ""

# 可重试的 HTTP 状态：限流、网关抖动、服务端繁忙
_RETRY_STATUS = {408, 409, 425, 429, 500, 502, 503, 504}
_RETRY_HINTS = ("busy", "overload", "rate limit", "too many requests",
                "temporarily", "timeout", "unavailable")


def _providers() -> list[dict]:
    out = []
    if os.getenv("AI_API_KEY"):
        out.append({
            "name": "primary",
            "base": (os.getenv("AI_BASE_URL") or "https://api.openai.com/v1").rstrip("/"),
            "key": os.getenv("AI_API_KEY"),
            "model": os.getenv("AI_MODEL") or "gpt-4o-mini",
        })
    if os.getenv("AI_FALLBACK_KEY"):
        out.append({
            "name": "fallback",
            "base": (os.getenv("AI_FALLBACK_BASE_URL") or "https://dashscope.aliyuncs.com/compatible-mode/v1").rstrip("/"),
            "key": os.getenv("AI_FALLBACK_KEY"),
            "model": os.getenv("AI_FALLBACK_MODEL") or "qwen-plus",
        })
    return out


def enabled() -> bool:
    return bool(_providers())


def model() -> str:
    return LAST_USED or (_providers()[0]["model"] if _providers() else "")


def _extract_json(text: str) -> dict:
    t = (text or "").strip()
    t = re.sub(r"^```(?:json)?", "", t).strip()
    t = re.sub(r"```$", "", t).strip()
    start, end = t.find("{"), t.rfind("}")
    if start >= 0 and end > start:
        t = t[start : end + 1]
    return json.loads(t)


def _retry_delay(resp, attempt: int) -> float:
    """优先用响应头 Retry-After；否则指数退避，单次上限 20 秒。"""
    delay = min(float(os.getenv("AI_RETRY_BASE_SEC") or 6) * (2 ** attempt), 20.0)
    headers = getattr(resp, "headers", None) or {}
    try:
        delay = min(max(float(headers.get("Retry-After")), 0.0), 30.0)
    except (TypeError, ValueError):
        pass
    return delay


DEFAULT_SYSTEM = ("你是严格执行风控纪律的加密货币合约交易系统，只依据给定数据分析，"
                  "输出纯 JSON。禁止编造数据，禁止输出 JSON 以外的内容。")


def _ask_one(p: dict, prompt: str, system: str = DEFAULT_SYSTEM,
             max_tokens: int = 2400) -> dict:
    tries = max(1, int(os.getenv("AI_RETRY_TIMES") or 3))
    last = ""
    for attempt in range(tries):
        resp = None
        try:
            resp = requests.post(
                f"{p['base']}/chat/completions",
                headers={"Authorization": f"Bearer {p['key']}", "Content-Type": "application/json"},
                json={
                    "model": p["model"],
                    "temperature": 0.0,
                    "max_tokens": int(max_tokens),
                    "messages": [
                        {"role": "system", "content": system or DEFAULT_SYSTEM},
                        {"role": "user", "content": prompt},
                    ],
                },
                timeout=60,
            )
            if resp.status_code < 400:
                return _extract_json(resp.json()["choices"][0]["message"]["content"])
            msg = resp.text[:200]
            if resp.status_code not in _RETRY_STATUS and not any(h in msg.lower() for h in _RETRY_HINTS):
                raise RuntimeError(f"HTTP {resp.status_code}: {msg}")
            last = f"HTTP {resp.status_code}: {msg}"
        except requests.RequestException as e:
            last = f"网络错误: {e}"
        except (KeyError, IndexError, ValueError) as e:
            last = f"返回解析失败: {e}"

        if attempt + 1 < tries:
            delay = _retry_delay(resp, attempt)
            print(f"[AI] {p['name']}({p['model']}) {last} → {delay:.0f}s 后重试 "
                  f"({attempt + 1}/{tries - 1})", file=sys.stderr)
            time.sleep(delay)
    raise RuntimeError(last or "调用失败")


def ask(prompt: str, system: str = DEFAULT_SYSTEM, max_tokens: int = 2400) -> dict:
    """按主→备顺序调用；全部失败后等 15 秒再整体重来一轮（总时长受预算约束）。"""
    global LAST_USED
    errors = []
    budget = float(os.getenv("AI_TOTAL_BUDGET_SEC") or 420)
    deadline = time.time() + budget
    for rnd in range(2):
        for p in _providers():
            if time.time() >= deadline:
                break
            try:
                data = _ask_one(p, prompt, system=system, max_tokens=max_tokens)
                LAST_USED = p["model"]
                return data
            except Exception as e:
                errors.append(f"{p['name']}({p['model']}): {e}")
        if rnd == 0 and time.time() < deadline:
            wait = max(5.0, min(15.0, deadline - time.time()))
            print(f"[AI] 全部通道均失败，{wait:.0f}s 后开始第二轮", file=sys.stderr)
            time.sleep(wait)
    raise RuntimeError("; ".join(errors) or "未配置 AI_API_KEY / AI_FALLBACK_KEY")