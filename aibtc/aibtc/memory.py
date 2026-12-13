# -*- coding: utf-8 -*-
"""分层交易记忆。

L0 原始：state/decisions.jsonl、state/trades.jsonl（只读，不在这里写）
L1 教训：memory/lessons/YYYY-Www.md —— 每周逐笔复盘的具体教训
L2 模式：memory/patterns.md —— 可复用的形态/条件与历史胜率
L3 原则：memory/principles.md —— 变化最慢的元规则

每次小时决策按 L3 → L2 → L1 顺序注入提示词；周报时由 AI 归并上一层。
"""

from __future__ import annotations

import datetime as dt
import json
import re

from . import ai, config

MEM = config.ROOT / "memory"
LESSONS = MEM / "lessons"
HISTORY = MEM / "history"
PRINCIPLES = MEM / "principles.md"
PATTERNS = MEM / "patterns.md"

SEED_PRINCIPLES = [
    "单笔风险不超过权益的 1%，止损必须挂在交易所侧。",
    "没有明确优势时空仓；空仓也是仓位。",
    "重要数据公布前后 30 分钟不开新仓。",
    "连续两笔止损后降低频率，只做 A 级信号。",
    "不追已经远离入场区的行情，不因为怕错过而开仓。",
    "保护本金优先于抓机会；当日亏损达到上限立即停止开仓。",
]


def week_id(d: dt.date | None = None) -> str:
    d = d or dt.date.today()
    y, w, _ = d.isocalendar()
    return f"{y}-W{w:02d}"


def _ensure() -> None:
    for p in (MEM, LESSONS, HISTORY):
        p.mkdir(parents=True, exist_ok=True)


def _seed() -> None:
    if not PRINCIPLES.exists():
        write_principles(SEED_PRINCIPLES, source="seed")
    if not PATTERNS.exists():
        PATTERNS.write_text("# L2 交易模式（自动维护）\n\n"
                            "尚无统计样本，等待周报归并。\n", encoding="utf-8")


def _clip(text: str, limit: int) -> str:
    text = (text or "").strip()
    return text if len(text) <= limit else text[:limit].rstrip() + "\n…"


def read_principles(limit: int = 1600) -> str:
    _ensure()
    _seed()
    return _clip(PRINCIPLES.read_text(encoding="utf-8"), limit)


def read_patterns(limit: int = 2600) -> str:
    _ensure()
    _seed()
    return _clip(PATTERNS.read_text(encoding="utf-8"), limit)


def latest_lesson(limit: int = 1800) -> tuple[str, str]:
    _ensure()
    _seed()
    files = sorted(LESSONS.glob("*.md"))
    if not files:
        return "", ""
    p = files[-1]
    return _clip(p.read_text(encoding="utf-8"), limit), p.stem


def load_context(cfg: dict | None = None) -> dict:
    cfg = cfg or config.load()
    ac = cfg.get("ai") or {}
    lessons, lesson_week = latest_lesson(int(ac.get("lessons_chars") or 1800))
    return {
        "principles": read_principles(int(ac.get("principles_chars") or 1600)),
        "patterns": read_patterns(int(ac.get("patterns_chars") or 2600)),
        "lessons": lessons,
        "lesson_week": lesson_week,
    }


def write_principles(items: list[str], source: str = "ai") -> None:
    _ensure()
    clean = [_one_line(x, 120) for x in items if _one_line(x, 120)]
    body = "\n".join(f"{i}. {x}" for i, x in enumerate(clean[:12], 1))
    text = (f"# L3 交易原则（{source} 维护）\n\n"
            f"> 由每周复盘自动归并，人工可编辑；越靠前优先级越高。\n\n{body}\n")
    PRINCIPLES.write_text(text, encoding="utf-8")


def write_patterns(items: list[dict], source: str = "ai") -> None:
    _ensure()
    lines = [f"# L2 交易模式（{source} 维护）", "",
             "> 每条包含触发条件、历史样本与规则；周报按证据增删。", ""]
    n = 0
    for it in items:
        if not isinstance(it, dict):
            continue
        name = _one_line(it.get("name"), 40)
        setup = _one_line(it.get("setup"), 140)
        rule = _one_line(it.get("rule"), 140)
        ev = _one_line(it.get("evidence"), 40)
        if not name or not rule:
            continue
        n += 1
        lines.append(f"## {name}")
        if setup:
            lines.append(f"- 条件：{setup}")
        if ev:
            lines.append(f"- 样本：{ev}")
        lines.append(f"- 规则：{rule}")
        lines.append("")
        if n >= 12:
            break
    if n == 0:
        lines.append("尚无统计样本，等待周报归并。\n")
    PATTERNS.write_text("\n".join(lines), encoding="utf-8")


def write_lesson(week: str, summary: str, lessons: list[str]) -> str:
    _ensure()
    p = LESSONS / f"{week}.md"
    body = "\n".join(f"{i}. {_one_line(x, 200)}" for i, x in enumerate(lessons[:8], 1))
    text = (f"# {week} 交易教训\n\n{_one_line(summary, 400)}\n\n"
            f"## 本周具体教训\n\n{body or '（无）'}\n")
    p.write_text(text, encoding="utf-8")
    return p.name


def _one_line(v, limit: int) -> str:
    s = re.sub(r"\s+", " ", str(v or "")).strip()
    return s[:limit]


def consolidate(week: str, trades: list[dict], stats: dict,
                use_ai: bool = True) -> dict:
    """周报时归并记忆：AI 可重写 L2/L3，并生成本周 L1。"""
    _ensure()
    ctx = load_context()
    result = {"week": week, "source": "rule"}

    if use_ai and ai.enabled():
        try:
            data = ai.ask(_consolidate_prompt(week, trades, stats, ctx),
                          system=("你是交易系统的复盘与知识库维护者。只依据给定交易记录总结，"
                                  "不得编造样本。输出纯 JSON。"),
                          max_tokens=2200)
            lessons = [str(x) for x in (data.get("lessons") or []) if str(x).strip()][:8]
            patterns = [x for x in (data.get("patterns") or []) if isinstance(x, dict)][:12]
            principles = [str(x) for x in (data.get("principles") or []) if str(x).strip()][:12]
            summary = str(data.get("week_summary") or "")

            if principles:
                write_principles(principles, source="ai")
            if patterns:
                write_patterns(patterns, source="ai")
            write_lesson(week, summary, lessons)
            result = {"week": week, "source": "ai", "summary": summary,
                      "lessons": lessons, "patterns": patterns, "principles": principles}
        except Exception as e:
            result = {"week": week, "source": "rule", "error": str(e)}

    if result["source"] == "rule":
        summary, lessons = _rule_lesson(trades, stats)
        write_lesson(week, summary, lessons)
        result.update({"summary": summary, "lessons": lessons})

    snap = HISTORY / f"{week}.json"
    snap.write_text(json.dumps(result, ensure_ascii=False, indent=2), encoding="utf-8")
    return result


def _rule_lesson(trades: list[dict], stats: dict) -> tuple[str, list[str]]:
    summary = (f"本周 {stats.get('trades', 0)} 笔，胜率 {stats.get('win_rate')}%，"
               f"净盈亏 {stats.get('pnl_usdt')} USDT，最大回撤 {stats.get('max_drawdown_pct')}%。")
    lessons = []
    if trades:
        worst = min(trades, key=lambda r: float(r.get("pnl_usdt") or 0))
        best = max(trades, key=lambda r: float(r.get("pnl_usdt") or 0))
        lessons.append(
            f"最差一笔 {worst.get('side')} 亏损 {worst.get('pnl_usdt')} USDT，"
            f"平仓原因：{worst.get('close_reason')}，需复核当时入场依据。")
        lessons.append(
            f"最好一笔 {best.get('side')} 盈利 {best.get('pnl_usdt')} USDT，"
            f"平仓原因：{best.get('close_reason')}，检查是否可复制。")
        if (stats.get("win_rate") or 0) < 40:
            lessons.append("胜率低于 40%，下周减少低置信度交易，只做与日线趋势一致的信号。")
        if (stats.get("shorts") or 0) > (stats.get("longs") or 0) * 2:
            lessons.append("空单占比显著偏高，检查是否在上涨环境中逆势做空。")
    else:
        lessons.append("本周没有完成交易，保持空仓纪律，等待优势信号。")
    return summary, lessons


def _consolidate_prompt(week: str, trades: list[dict], stats: dict, ctx: dict) -> str:
    rows = []
    for r in trades[-40:]:
        rows.append(
            f"- {r.get('closed_at', '')[:16]} {r.get('side')} "
            f"{r.get('entry')}→{r.get('exit')} 数量 {r.get('qty')} "
            f"盈亏 {r.get('pnl_usdt')} USDT（保证金 {r.get('pnl_pct_margin')}%）"
            f" 持有 {r.get('hold_hours')}h 杠杆 {r.get('leverage')}x "
            f"平仓原因 {r.get('close_reason')}｜开仓理由 {(r.get('open_reason') or '')[:100]}"
        )
    L = [
        f"周次 {week}",
        f"统计：{json.dumps(stats, ensure_ascii=False)}",
        "",
        "## 本周已平仓交易",
        "\n".join(rows) if rows else "- 无",
        "",
        "## 现有 L3 原则",
        ctx["principles"] or "- 无",
        "",
        "## 现有 L2 模式",
        ctx["patterns"] or "- 无",
        "",
        "## 上一周 L1 教训",
        ctx["lessons"] or "- 无",
        "",
        "## 任务",
        "1. 基于本周真实交易与已有记忆，更新 L3 原则（稳定、少而精，最多 12 条）；",
        "2. 更新 L2 模式：保留仍然有效的，删除被证伪的，新增有样本支撑的模式；",
        "3. 生成本周 L1 教训，必须引用具体交易或统计数字，不写空话。",
        "如果样本不足，不要编造模式，宁可减少条目。",
        "",
        "## 输出 JSON",
        "{",
        '  "week_summary": "本周交易总结，150字内",',
        '  "lessons": ["具体教训1（含数字）", "..."],',
        '  "patterns": [{"name": "模式名", "setup": "触发条件", "evidence": "胜/负样本数", "rule": "执行规则"}],',
        '  "principles": ["原则1", "..."]',
        "}",
    ]
    return "\n".join(L)
