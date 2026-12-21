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

from . import ai, config, ledger

MEM = config.ROOT / "memory"
LESSONS = MEM / "lessons"
HISTORY = MEM / "history"
PRINCIPLES = MEM / "principles.md"
PRINCIPLES_AGG = MEM / "principles_aggressive.md"
PATTERNS = MEM / "patterns.md"
EVOLUTION = MEM / "evolution.md"
EVOLUTION_STATE = MEM / "evolution.json"
LATEST_LESSON = LESSONS / "latest.md"

SEED_PRINCIPLES = [
    "单笔风险不超过权益的 1%，止损必须挂在交易所侧。",
    "没有明确优势时空仓；空仓也是仓位。",
    "重要数据公布前后 30 分钟不开新仓。",
    "连续两笔止损后降低频率，只做 A 级信号。",
    "不追已经远离入场区的行情，不因为怕错过而开仓。",
    "保护本金优先于抓机会；当日亏损达到上限立即停止开仓。",
]

SEED_PRINCIPLES_AGG = [
    "每 15 分钟必须持有方向仓位，用反手代替空仓；止损永远挂在交易所侧。",
    "单笔风险按权益复利放大但不得超过上限；回撤时立刻降回基准风险。",
    "每笔平仓后复盘胜率与原因，只保留被样本验证的策略条目。",
    "可用基差、资金费率、跨资产联动做反手套利，但必须给出可核验的数值理由。",
    "连续止损不空仓，先降杠杆/风险并反向验证，再恢复常态。",
    "当日亏损触顶才允许停止交易，其余情况保持仓位连续性。",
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
    if not PRINCIPLES_AGG.exists():
        write_principles(SEED_PRINCIPLES_AGG, source="seed", aggressive=True)
    if not PATTERNS.exists():
        PATTERNS.write_text("# L2 交易模式（自动维护）\n\n"
                            "尚无统计样本，等待周报归并。\n", encoding="utf-8")
    if not EVOLUTION.exists():
        EVOLUTION.write_text("# 当前交易策略（每笔平仓后重写，不堆叠）\n\n"
                             "尚无已平仓样本，等待首笔交易复盘。\n", encoding="utf-8")


def _clip(text: str, limit: int) -> str:
    text = (text or "").strip()
    return text if len(text) <= limit else text[:limit].rstrip() + "\n…"


def read_principles(limit: int = 1600, aggressive: bool = False) -> str:
    _ensure()
    _seed()
    path = PRINCIPLES_AGG if aggressive else PRINCIPLES
    return _clip(path.read_text(encoding="utf-8"), limit)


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
    agg = config.is_aggressive(cfg)
    lessons, lesson_week = latest_lesson(int(ac.get("lessons_chars") or 1800))
    return {
        "principles": read_principles(int(ac.get("principles_chars") or 1600), aggressive=agg),
        "patterns": read_patterns(int(ac.get("patterns_chars") or 2600)),
        "lessons": lessons,
        "lesson_week": lesson_week,
        "evolution": read_evolution(int(ac.get("evolution_chars") or 600)),
    }


def read_evolution(limit: int = 600) -> str:
    _ensure()
    _seed()
    return _clip(EVOLUTION.read_text(encoding="utf-8"), limit)


def write_principles(items: list[str], source: str = "ai", aggressive: bool = False) -> None:
    _ensure()
    cap = 6 if aggressive else 12
    clean = [_one_line(x, 120) for x in items if _one_line(x, 120)]
    body = "\n".join(f"{i}. {x}" for i, x in enumerate(clean[:cap], 1))
    text = (f"# {'激进' if aggressive else '稳健'}交易原则（{source} 维护）\n\n"
            f"> 自动复盘只保留少量有效条目；越靠前优先级越高。\n\n{body}\n")
    (PRINCIPLES_AGG if aggressive else PRINCIPLES).write_text(text, encoding="utf-8")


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
        if n >= 6:
            break
    if n == 0:
        lines.append("尚无统计样本，等待周报归并。\n")
    PATTERNS.write_text("\n".join(lines), encoding="utf-8")


def write_lesson(week: str, summary: str, lessons: list[str]) -> str:
    _ensure()
    p = LESSONS / f"{week}.md"
    body = "\n".join(f"{i}. {_one_line(x, 160)}" for i, x in enumerate(lessons[:5], 1))
    text = (f"# {week} 交易教训\n\n{_one_line(summary, 300)}\n\n"
            f"## 本周具体教训\n\n{body or '（无）'}\n")
    p.write_text(text, encoding="utf-8")
    LATEST_LESSON.write_text(text, encoding="utf-8")
    # 记忆不堆叠：只保留最近 2 份周教训
    for old in sorted(LESSONS.glob("*.md"))[:-2]:
        if old.name != LATEST_LESSON.name:
            old.unlink(missing_ok=True)
    return p.name


def _one_line(v, limit: int) -> str:
    s = re.sub(r"\s+", " ", str(v or "")).strip()
    return s[:limit]


# ---------------------------------------------------------------- 单笔平仓复盘（自动迭代）

def _evolution_state() -> dict:
    _ensure()
    try:
        state = json.loads(EVOLUTION_STATE.read_text(encoding="utf-8"))
        if isinstance(state, dict):
            return state
    except Exception:
        pass
    return {"reviewed_ids": [], "trades": 0, "wins": 0, "pnl_usdt": 0.0,
            "win_rate": None, "streak": 0, "last_review": None}


def review_state() -> dict:
    """当前自动复盘摘要（胜率/样本/净盈亏），供状态命令与报告读取。"""
    return _evolution_state()


def _save_evolution_state(state: dict) -> None:
    _ensure()
    state["reviewed_ids"] = list(state.get("reviewed_ids") or [])[-30:]
    state["trades"] = int(state.get("trades") or 0)
    state["wins"] = int(state.get("wins") or 0)
    state["pnl_usdt"] = round(float(state.get("pnl_usdt") or 0), 4)
    wr = state["wins"] / state["trades"] * 100 if state["trades"] else None
    state["win_rate"] = round(wr, 1) if wr is not None else None
    EVOLUTION_STATE.write_text(json.dumps(state, ensure_ascii=False, indent=2), encoding="utf-8")


def _trade_line(trade: dict) -> str:
    return (f"{str(trade.get('closed_at', ''))[:16]} {trade.get('side')} "
            f"{trade.get('entry')}→{trade.get('exit')} "
            f"{trade.get('pnl_usdt')} USDT / {trade.get('pnl_pct_margin')}% "
            f"持有 {trade.get('hold_hours')}h 平仓 {trade.get('close_reason')} "
            f"理由 {(trade.get('open_reason') or '')[:80]}")


def _rule_review(trade: dict, state: dict, stats: dict) -> dict:
    win = float(trade.get("pnl_usdt") or 0) > 0
    streak = int(state.get("streak") or 0)
    state["streak"] = streak + 1 if (streak > 0) == win and streak else (1 if win else -1)
    reason = str(trade.get("close_reason") or "")
    if win:
        tweak = "复制本次入场条件，维持当前风险；止盈触发则保留同参数。"
    elif "止损" in reason:
        tweak = "止损单被触发：下一笔把入场区收窄 0.2%，并把止损放到结构位之外。"
    else:
        tweak = "主动平仓亏损：下一笔先核对驱动因子是否互相冲突。"
    wr = state.get("win_rate")
    strategy = [
        f"滚动 {state['trades']} 笔｜胜率 {wr if wr is not None else '-'}%｜净盈亏 {state['pnl_usdt']} USDT",
        f"近 7 天 {stats.get('trades', 0)} 笔，胜率 {stats.get('win_rate')}%，盈亏 {stats.get('pnl_usdt')} USDT",
        f"最新：{'盈利' if win else '亏损'} · {reason} · {tweak}",
    ]
    return {"strategy": strategy, "tweak": tweak,
            "pattern": {"name": f"{trade.get('side')}·{reason[:12]}",
                        "setup": (trade.get("open_reason") or "")[:100],
                        "evidence": f"{state['wins']}胜/{state['trades'] - state['wins']}负",
                        "rule": tweak},
            "principle": "", "week_summary": ""}


def review_trade(trade: dict, cfg: dict | None = None, use_ai: bool = True) -> dict:
    """每笔平仓后更新胜率与精简策略；同一笔只复盘一次，不堆叠历史文件。"""
    _ensure()
    cfg = cfg or config.load()
    state = _evolution_state()
    tid = str(trade.get("id") or "")
    key = tid or f"{trade.get('closed_at')}-{trade.get('side')}-{trade.get('entry')}"
    if key in (state.get("reviewed_ids") or []):
        return {"skipped": True, "win_rate": state.get("win_rate")}
    state.setdefault("reviewed_ids", []).append(key)
    pnl = float(trade.get("pnl_usdt") or 0)
    state["trades"] = int(state.get("trades") or 0) + 1
    state["wins"] = int(state.get("wins") or 0) + (1 if pnl > 0 else 0)
    state["pnl_usdt"] = float(state.get("pnl_usdt") or 0) + pnl
    state["last_review"] = dt.datetime.now().isoformat(timespec="seconds")
    stats = ledger.stats(7)
    state["win_rate"] = round(state["wins"] / state["trades"] * 100, 1) if state["trades"] else None
    result = _rule_review(trade, state, stats)
    result["source"] = "rule"

    if use_ai and ai.enabled():
        prompt = "\n".join([
            "你是实盘交易系统的复盘模块。只依据给定数据，不编造样本。输出纯 JSON。",
            f"最新平仓：{_trade_line(trade)}",
            f"滚动统计：{json.dumps({'trades': state['trades'], 'wins': state['wins'], 'win_rate': state.get('win_rate'), 'pnl_usdt': state['pnl_usdt']}, ensure_ascii=False)}",
            f"近 7 天统计：{json.dumps(stats, ensure_ascii=False)}",
            f"当前策略：{read_evolution(400)}",
            f"当前原则：{read_principles(400, aggressive=config.is_aggressive(cfg))}",
            "", "任务：用不超过 3 条、每条 90 字内的中文要点更新当前交易策略；给出 1 条参数/执行调整；",
            "若证据充分，给出 1 条可复用模式（有样本数字）和 1 条新原则；否则留空。"
            "激进高频模式下不得建议空仓，只能建议反手/降风险/收紧止损。",
            "", "输出 JSON：",
            '{"strategy":["要点1","要点2","要点3"],"tweak":"下一笔如何调整，80字内",'
            '"pattern":{"name":"模式名","setup":"触发条件","evidence":"样本数","rule":"执行规则"},'
            '"principle":"新原则或空字符串"}',
        ])
        try:
            data = ai.ask(prompt, system="你是严谨的实盘复盘与策略迭代模块，只输出 JSON，禁止空话。", max_tokens=500)
            lines = [str(x) for x in (data.get("strategy") or []) if str(x).strip()][:3]
            if lines:
                result["strategy"] = [_one_line(x, 90) for x in lines]
            if str(data.get("tweak") or "").strip():
                result["tweak"] = _one_line(data.get("tweak"), 100)
            p = data.get("pattern")
            if isinstance(p, dict) and p.get("name") and p.get("rule"):
                result["pattern"] = p
            if str(data.get("principle") or "").strip():
                result["principle"] = _one_line(data.get("principle"), 100)
            result["source"] = "ai"
        except Exception as e:
            result["source"] = f"rule（AI 复盘失败：{e}）"

    # 策略文件整体重写，历史不堆叠
    lines = ["# 当前交易策略（每笔平仓后重写，不堆叠）", "",
             "> 由真实成交自动复盘生成；只保留最近证据支持的要点。", ""]
    lines += [f"{i}. {x}" for i, x in enumerate(result["strategy"], 1)]
    lines += ["", f"下一步调整：{result['tweak']}", ""]
    EVOLUTION.write_text("\n".join(lines)[:1200], encoding="utf-8")

    # 只更新少量原则/模式，保持精简
    agg = config.is_aggressive(cfg)
    existing = [re.sub(r"^\s*\d+\.\s*", "", x).strip() for x in
                (read_principles(2000, aggressive=agg).splitlines())
                if re.match(r"^\s*\d+\.\s*", x)]
    principle = result.get("principle")
    if principle and principle not in existing:
        existing.insert(0, principle)
    write_principles(existing or (SEED_PRINCIPLES_AGG if agg else SEED_PRINCIPLES),
                     source="复盘", aggressive=agg)
    old_patterns = []
    for line in read_patterns(3000).splitlines():
        if line.startswith("## "):
            old_patterns.append({"name": line[3:].strip()})
        elif line.startswith("- 条件：") and old_patterns:
            old_patterns[-1]["setup"] = line[4:].strip()
        elif line.startswith("- 样本：") and old_patterns:
            old_patterns[-1]["evidence"] = line[4:].strip()
        elif line.startswith("- 规则：") and old_patterns:
            old_patterns[-1]["rule"] = line[4:].strip()
    pat = result.get("pattern") or {}
    if pat.get("name"):
        old_patterns = [x for x in old_patterns if x.get("name") != pat["name"]]
        old_patterns.insert(0, pat)
    write_patterns(old_patterns or [{"name": "待积累样本", "setup": "-", "evidence": "-",
                                     "rule": "按当前策略执行"}], source="复盘")

    _save_evolution_state(state)
    result.update({"win_rate": state.get("win_rate"), "trades": state["trades"],
                   "wins": state["wins"], "pnl_usdt": state["pnl_usdt"], "key": key})
    return result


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
                write_principles(principles, source="周报", aggressive=config.is_aggressive())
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
    # 历史快照只保留最近 8 份，避免无限堆叠
    for old in sorted(HISTORY.glob("*.json"))[:-8]:
        old.unlink(missing_ok=True)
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
        ("激进高频模式：禁止建议空仓/降低频率，只允许反手、收紧止损、调整风险与复利参数。" if config.is_aggressive()
         else ""),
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
