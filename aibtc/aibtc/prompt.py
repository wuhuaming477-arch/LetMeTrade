# -*- coding: utf-8 -*-
"""把市场快照、真实持仓、近期交易与分层记忆拼成决策提示词。"""

from __future__ import annotations

import datetime as dt
import re

from . import ai, config, context, memory, risk


def _log(line: str) -> None:
    """Append a line to logs/trade.log (same as engine._log)."""
    try:
        p = config.ROOT / "logs" / "trade.log"
        p.parent.mkdir(parents=True, exist_ok=True)
        with open(p, "a", encoding="utf-8") as f:
            f.write(f"[{dt.datetime.now():%Y-%m-%d %H:%M:%S}] {line}\n")
    except Exception:
        pass

SYSTEM = (
    "你是一个 {interval} 分钟被唤醒一次的 {sym} 永续合约交易系统。"
    "你不是给出一次性建议，而是管理一个持续存在的真实仓位：每次输出的是目标持仓方向。"
    "你必须优先保护本金，严格遵守给定约束，只依据提供的数据决策，不得编造数据。"
    "你的经验来自系统注入的分层记忆（原则/模式/教训/当前策略），必须显式运用并接受历史证据修正。"
    "输出纯 JSON，不要 markdown，不要解释。"
)

SYSTEM_AGGRESSIVE = (
    "你是 {sym} 高频激进交易机器人，每 {interval} 分钟决策一次，始终持有方向仓位（禁止空仓，用反手代替）。"
    "只允许依据给定数据决策，不得编造数字；止损止盈必须是具体数字且交易所侧生效。"
    "可基于基差、资金费率、跨资产联动做反手与套利类操作，但必须给出可核验的数值理由。"
    "每次输出目标持仓方向：同向则持有并收紧保护，反向则先平后开。"
    "必须简短直接，输出纯 JSON，不要 markdown、不要长篇解释。"
)


def _system(cfg: dict) -> str:
    interval = config.interval_min(cfg)
    if config.is_aggressive(cfg):
        return SYSTEM_AGGRESSIVE.format(sym=config.symbol(), interval=interval)
    return SYSTEM.format(sym=config.symbol(), interval=interval)


def _pos_block(pos: dict, local: dict | None, account: dict) -> list[str]:
    L = ["## 账户与真实持仓（交易所实时数据）",
         f"- 权益 {account.get('equity')} USDT｜可用 {account.get('available')} USDT"
         f"｜钱包余额 {account.get('wallet')} USDT｜未实现盈亏 {account.get('unrealized')} USDT"]
    if not pos or pos.get("side") == "FLAT":
        L.append(f"- 当前持仓：空仓（交易所无 {config.symbol()} 仓位）")
        return L
    mark = float(pos.get("mark") or 0)
    entry = float(pos.get("entry") or 0)
    upnl_pct = (mark / entry - 1) * 100 * (1 if pos["side"] == "LONG" else -1) if entry else 0
    L.append(
        f"- 当前持仓：{pos['side']} {pos['qty']} {config.unit()}｜开仓均价 {entry}｜标记价 {mark}"
        f"｜未实现 {pos.get('unrealized')} USDT（{upnl_pct:+.2f}%）"
        f"｜杠杆 {pos.get('leverage')}x｜强平价 {pos.get('liq')}"
    )
    if local:
        opened = local.get("opened_at") or ""
        hold_h = None
        try:
            hold_h = round((dt.datetime.now() - dt.datetime.fromisoformat(opened)).total_seconds() / 3600, 1)
        except Exception:
            pass
        stop, tp = local.get("stop"), local.get("tp")
        sl_dist = f"{(mark / float(stop) - 1) * 100:+.2f}%" if stop else "-"
        tp_dist = f"{(float(tp) / mark - 1) * 100:+.2f}%" if tp else "-"
        L.append(
            f"- 本地持仓记录：开于 {opened}（已持有 {hold_h if hold_h is not None else '-'} 小时）"
            f"｜止损 {stop if stop else '未设置'}（距现价 {sl_dist}）"
            f"｜止盈 {tp if tp else '未设置'}（距现价 {tp_dist}）"
            f"｜开仓风险 {local.get('risk_usdt') if local.get('risk_usdt') is not None else '-'} USDT"
            f"｜状态 {'有保护单' if stop else '无保护单'}"
        )
        mode = str(local.get("entry_mode") or "")
        if mode:
            L.append(f"- 本次开仓方式：{'Maker 限价' if mode == 'maker' else '市价 Taker'}"
                     f"（挂单价 {local.get('limit_px') or '-'}）")
        if local.get("open_reason"):
            L.append(f"- 开仓理由：{local['open_reason'][:160]}")
    if not local:
        L.append("- 警告：交易所有持仓但本地无记录，属于接管仓位，请优先给出明确止损。")
    return L


def _decisions_block(rows: list[dict]) -> list[str]:
    L = ["", "## 最近几次小时决策（按时间正序，最新在最后）"]
    if not rows:
        L.append("- 暂无历史决策，这是第一次运行。")
        return L
    for r in rows:
        rng = (f"{r.get('entry_low')}~{r.get('entry_high')}"
               if r.get("entry_low") is not None else "-")
        L.append(
            f"- {str(r.get('ts', ''))[5:16]} 目标 {r.get('action')} 区间 {rng} "
            f"止损 {r.get('stop') if r.get('stop') is not None else '-'} "
            f"止盈 {r.get('tp') if r.get('tp') is not None else '-'} "
            f"现价 {r.get('price')}｜执行 {r.get('executed')}"
            f"{'（' + str(r.get('exec_note'))[:60] + '）' if r.get('exec_note') else ''}"
            f"｜理由：{(r.get('reason') or '')[:90]}"
        )
    return L


def _trades_block(rows: list[dict]) -> list[str]:
    L = ["", "## 最近已平仓交易（你的真实战绩）"]
    if not rows:
        L.append("- 暂无已平仓交易。")
        return L
    for r in rows:
        L.append(
            f"- {str(r.get('closed_at', ''))[:16]} {r.get('side')} "
            f"{r.get('entry')}→{r.get('exit')} 盈亏 {r.get('pnl_usdt')} USDT "
            f"（保证金收益率 {r.get('pnl_pct_margin')}%） 持有 {r.get('hold_hours')}h "
            f"｜平仓：{r.get('close_reason')}"
            f"｜开仓理由：{(r.get('open_reason') or '')[:70]}"
        )
    return L


def _memory_block(ctx: dict) -> list[str]:
    L = ["", "## 分层交易记忆（必须运用）",
         "读取顺序：L3 原则 > L2 模式 > L1 教训。若当前情形与某条教训/模式矛盾，必须在 drivers 中说明。",
         "", "### L3 原则（最高抽象，长期有效）", ctx.get("principles") or "- 无",
         "", "### L2 模式（带历史样本的可复用形态）", ctx.get("patterns") or "- 无"]
    if ctx.get("lessons"):
        L += ["", f"### L1 教训（{ctx.get('lesson_week') or '上一周'}）", ctx["lessons"]]
    return L


def _market_block(snap: dict) -> list[str]:
    q, t, nw = snap["quote"], snap["tech"], snap["news"]
    lv, lvd = t["levels"], t["levels_daily"]
    fl = snap.get("flows") or {}
    vol = t.get("volume") or {}
    L = ["", "## 市场快照",
         f"### 报价\n现价 {q['price']}｜24h开盘 {q['prev_close']}｜24h高 {q['high']}｜24h低 {q['low']}"
         f"｜24h振幅 {round((q['high'] - q['low']) / max(1e-9, q['prev_close']) * 100, 2)}%"
         f"｜基差 {q['basis']:+.2f}｜数据时间 {q['time']}｜来源 {q['source']}",
         f"涨跌：1日 {t['chg_1d']}% 7日 {t['chg_7d']}% 30日 {t['chg_30d']}% 90日 {t['chg_90d']}%"
         f"｜波动状态 {t['regime']}｜ATR(日) {t['atr_d']}（{t['atr_pct']}%，分位 {t['atr_percentile']}）",
         "",
         "### 多周期技术面",
         "| 周期 | 趋势 | RSI | MACD柱 | ATR | 距EMA20 | 距EMA200 | 5期动量 | 20期动量 | 布林位置 | 20期区间位置 |",
         "|---|---|---|---|---|---|---|---|---|---|---|"]
    for name in ("15m", "1h", "1d", "1w"):
        f = t["tf"][name]
        L.append(
            f"| {name} | {f['trend']} | {f['rsi']} | {f['macd_hist']} | {f['atr']} | "
            f"{f['dist_ema20_pct']}% | {f['dist_ema200_pct']}% | {f['roc5']}% | {f['roc20']}% | "
            f"{f['boll_pos']} | {f['range_pos_20']} |"
        )
    L += [
        f"\n均线：日线 EMA20 {t['ema20']} / EMA50 {t['ema50']} / EMA200 {t['ema200']}；"
        f"60分钟 EMA20 {t['ema20_h1']} / EMA50 {t['ema50_h1']}",
        f"成交量：1小时 {vol.get('h1_ratio')}x（{vol.get('h1_trend') or '-'}）"
        f"｜日线 {vol.get('d1_ratio')}x（{vol.get('d1_trend') or '-'}）"
        f"｜量价 {vol.get('divergence') or '无明显背离'}",
        f"关键位（60分钟）：支撑 {', '.join(map(str, lv['supports']))}；"
        f"阻力 {', '.join(map(str, lv['resistances']))}",
        f"关键位（日线）：支撑 {', '.join(map(str, lvd['supports']))}；"
        f"阻力 {', '.join(map(str, lvd['resistances']))}",
        f"区间位置：20日 {t['range_pos_20']}，60日 {t['range_pos_60']}",
        "",
    ]
    mb = snap.get("macro") or {}
    if mb.get("summary"):
        L += ["### 今日宏观（每日更新，全天共用）",
              f"- {mb['summary']}（风险偏好 {mb.get('risk_bias') or '-'}）", ""]
    L += ["### 跨资产（风险偏好 / 美元 / 利率）"]
    for name, v in (snap.get("cross") or {}).items():
        L.append(f"- {name} {v['price']} 日涨跌 {v['chg_1d']}% 5日 {v.get('chg_5d')}%")
    if not snap.get("cross"):
        L.append("- 跨资产数据暂不可用")

    L += ["", "### 合约市场与情绪"]
    fr = fl.get("funding") or {}
    if fr:
        L.append(f"- 资金费率 {fr.get('rate_pct')}%（正=多头付费；极端值对应拥挤反转风险），"
                 f"标记价 {fr.get('mark') or '-'}")
    oi = fl.get("oi") or {}
    if oi:
        L.append(f"- 未平仓合约 {oi.get('contracts')} {config.unit()}，24h 变化 {oi.get('chg_1d_pct')}%")
    ls = fl.get("longshort") or {}
    if ls:
        L.append(f"- 多空账户比 {ls.get('ratio')}（多 {ls.get('long_pct')}% / 空 {ls.get('short_pct')}%）")
    tk = fl.get("taker") or {}
    if tk:
        L.append(f"- 主动买卖（1h）：买盘占 {tk.get('buy_pct')}%，买卖比 {tk.get('ratio')}"
                 f"（前值 {tk.get('prev_ratio') if tk.get('prev_ratio') is not None else '-'}）")
    tp = fl.get("top") or {}
    if tp:
        L.append(f"- 大户持仓（1h）：多 {tp.get('long_pct')}% / 空 {tp.get('short_pct')}%"
                 f"，比值 {tp.get('ratio')}")
    fs = fl.get("fundstats") or {}
    if fs:
        L.append(f"- 费率分位 {fs.get('pct_rank')}%（近 {fs.get('samples')} 期｜均值 {fs.get('avg_pct')}%"
                 f"｜极高 {fs.get('max_pct')}%｜极低 {fs.get('min_pct')}%），"
                 f"距下次结算 {fs.get('next_hours')} 小时")
    bs = fl.get("basis") or {}
    if bs:
        L.append(f"- 期现基差：现货 {bs.get('spot')}｜永续标记 {bs.get('mark')}"
                 f"｜基差 {bs.get('basis')}（{bs.get('basis_pct')}%）")
    fng = fl.get("fng") or {}
    if fng:
        L.append(f"- 恐惧贪婪 {fng.get('value')}（{fng.get('label_cn')}，较昨日 {fng.get('chg')}）")
    dm = fl.get("dominance") or {}
    if dm:
        key = "eth_dominance" if config.symbol().startswith("ETH") else "btc_dominance"
        L.append(f"- 市值占比 {dm.get(key)}%（BTC {dm.get('btc_dominance')}% / ETH {dm.get('eth_dominance')}%），"
                 f"全市场 {dm.get('total_mcap_bn')} 十亿美元")

    oc = fl.get("onchain") or {}
    if oc:
        L += ["", "### 链上数据"]
        if oc.get("tx_24h") is not None:
            L.append(f"- 24h 链上交易 {int(oc.get('tx_24h') or 0):,} 笔｜出块 {oc.get('blocks_24h')} 个"
                     f"｜内存池积压 {int(oc.get('mempool') or 0):,} 笔（{oc.get('chain')}）")
        tvl = oc.get("tvl") or {}
        if tvl:
            L.append(f"- 以太坊链上 TVL {tvl.get('tvl_bn')} 十亿美元，24h 变化 {tvl.get('chg_1d_pct')}%")

    evs = fl.get("events") or []
    if evs:
        L += ["", "### 未来事件（美国/欧元区/中国/日本）"]
        for ev in evs[:10]:
            h = ev.get("hours")
            L.append(f"- {ev['date']} {ev['time']} [{ev['region']}] {ev['title']}"
                     f"（前值 {ev.get('former') or '-'}，预期 {ev.get('forecast') or '-'}，"
                     f"{'已过' if h is not None and h < 0 else f'还有 {h} 小时' if h is not None else ''}）")

    L += ["", "### 消息面"]
    items = (nw.get("items") or [])[:12]
    if items:
        for it in items:
            when = (it.get("time") or "")[11:16] or "--:--"
            L.append(f"- {when} [{it.get('src')}] {it['text'][:150]}")
    else:
        L.append("- 暂无可用新闻")
    return L


def _aggressive_context(snap: dict, ctx: dict, cfg: dict) -> list[str]:
    """激进模式：只注入与 15 分钟决策直接相关的信息，压掉宏观/链上/长摘要噪音。"""
    ac = cfg.get("ai") or {}
    b = context.limits(cfg)
    q, t = snap["quote"], snap["tech"]
    pos = snap.get("position") or {"side": "FLAT", "qty": 0}
    lv = t.get("levels") or {}
    lvd = t.get("levels_daily") or {}
    L = [
        f"现价 {q['price']}｜24h涨跌 {t['chg_1d']}%｜振幅 {round((q['high'] - q['low']) / max(1e-9, q['prev_close']) * 100, 2)}%"
        f"｜基差 {q['basis']:+}｜ATR日 {t['atr_d']}（{t['atr_pct']}%）",
        "15m/1h：" + "；".join(
            f"{k} {t['tf'][k]['trend']} RSI {t['tf'][k]['rsi']} MACD柱 {t['tf'][k]['macd_hist']} ATR {t['tf'][k]['atr']}"
            for k in ("15m", "1h")),
        f"日线：{t['trend']} RSI {t['rsi_d']}｜EMA20 {t['ema20']}｜EMA200 {t['ema200']}",
        f"关键位(1h)：支撑 {', '.join(map(str, lv.get('supports') or [])) or '-'}；"
        f"阻力 {', '.join(map(str, lv.get('resistances') or [])) or '-'}",
        f"关键位(日线)：支撑 {', '.join(map(str, lvd.get('supports') or [])) or '-'}；"
        f"阻力 {', '.join(map(str, lvd.get('resistances') or [])) or '-'}",
    ]
    fl = snap.get("flows") or {}
    parts = []
    fr = fl.get("funding") or {}
    if fr:
        parts.append(f"费率 {fr.get('rate_pct')}%")
    tk = fl.get("taker") or {}
    if tk:
        parts.append(f"主动买 {tk.get('buy_pct')}% 买卖比 {tk.get('ratio')}")
    bs = fl.get("basis") or {}
    if bs:
        parts.append(f"期现基差 {bs.get('basis_pct')}%")
    tp = fl.get("top") or {}
    if tp:
        parts.append(f"大户多空 {tp.get('long_pct')}%/{tp.get('short_pct')}%")
    fs = fl.get("fundstats") or {}
    if fs:
        parts.append(f"费率分位 {fs.get('pct_rank')}%")
    if parts:
        L.append("合约：" + "｜".join(parts))
    news = ((snap.get("news") or {}).get("items") or [])[:3]
    if news:
        L.append(context.cap("消息：" + "；".join(f"[{x.get('src')}] {x['text'][:70]}" for x in news),
                             b["news_chars"]))
    if pos.get("side") != "FLAT":
        local = snap.get("local") or {}
        L.append(f"持仓：{pos['side']} {pos['qty']} {config.unit()} 开仓 {pos.get('entry')} "
                 f"标记 {pos.get('mark')} 未实现 {pos.get('unrealized')} "
                 f"止损 {local.get('stop') or '-'} 止盈 {local.get('tp') or '-'}")
    else:
        L.append("持仓：空仓（本轮必须开仓）")

    # 今日宏观背景：每天只抓一次，当天所有 15 分钟决策共用同一份
    mb = snap.get("macro") or {}
    if mb.get("summary"):
        L += ["", "## 今日宏观（每日更新，今日所有决策共用）",
              f"- {context.cap(mb['summary'], b['macro_chars'])}",
              f"- 风险偏好：{mb.get('risk_bias') or '-'}"]
        evs = mb.get("events") or []
        if evs:
            L.append(context.cap("- 事件窗口：" + "；".join(
                f"{e.get('date')} {e.get('time')} {e.get('title')}"
                f"（{('已公布 ' + str(e['hours']) + 'h') if isinstance(e.get('hours'), (int, float)) and e['hours'] < 0 else '还有 ' + str(e.get('hours')) + 'h'}）"
                for e in evs[:4]), b["events_chars"]))

    quarter = max(120, b["memory_chars"] // 4)
    L += ["", "## 精简记忆（必须运用，冲突时以最新证据为准）",
          f"当前策略：{context.cap(ctx.get('evolution') or '暂无', quarter)}",
          f"原则：{context.cap(ctx.get('principles') or '暂无', quarter)}",
          f"模式：{context.cap(ctx.get('patterns') or '暂无', quarter)}"]
    if ctx.get("lessons"):
        L.append(f"最新教训：{_one_line_compact(ctx['lessons'], min(220, quarter))}")

    rows = (snap.get("recent_trades") or [])[-int(ac.get("recent_trades") or 3):]
    L += ["", "## 最近已平仓（战绩）"]
    L += context.clip_lines(
        [f"- {str(r.get('closed_at', ''))[5:16]} {r.get('side')} {r.get('pnl_usdt')} USDT "
         f"{r.get('close_reason')}" for r in rows] or ["- 暂无"], b["trades_chars"])

    rows = (snap.get("recent_decisions") or [])[-int(ac.get("recent_decisions") or 2):]
    L += ["", "## 最近决策"]
    L += context.clip_lines(
        [f"- {str(r.get('ts', ''))[5:16]} {r.get('action')} 现价 {r.get('price')} "
         f"止损 {r.get('stop')} 止盈 {r.get('tp')}｜{(r.get('reason') or '')[:60]}"
         for r in rows] or ["- 暂无"], b["decisions_chars"])
    return L


def _one_line_compact(text: str, limit: int) -> str:
    return re.sub(r"\s+", " ", str(text or "")).strip()[:limit]


def _build_aggressive(snap: dict, ctx: dict, cfg: dict) -> str:
    r = cfg["risk"]
    b = context.limits(cfg)
    interval = config.interval_min(cfg)
    force = not config.allow_flat(cfg)
    arb = bool((cfg["execution"]).get("arbitrage", True))
    e = cfg["execution"]
    maker_tol = float(e.get("maker_entry_tolerance_pct") or max(float(e.get("entry_zone_tolerance_pct") or 1.5), 3.0))
    taker_tol = float(e.get("entry_zone_tolerance_pct") or 0.8)
    taker_min = float(e.get("taker_min_confidence") or 0.8)
    tasks = [
        f"## 每{interval} 分钟一次，高频盯盘",
        "- 目标持仓方向与当前必须同向才持有；相反则先平后开；FLAT 才空仓。",
        (f"- 强制开仓禁止输出 FLAT；必须选 LONG 或 SHORT；没有趋势凭借费用/微观止损博，"
         f"但已持仓也可根据新阻力目标（系统会先平后开）" if force else
         "- 允许 FLAT：超高波动/异常K线/信号冲突/止损止盈不清晰时必须空仓观望；但当波动可控且单边方向明确（多周期同向、关键位清晰、RR足够）时要果断入场，不要犹豫。"),
        "- 以 15m/1h 为主信号，日线给背景和宏观过滤；事件窗口偏紧偏弱时优先反手/减仓/空仓。超高波动币（24h涨跌或振幅异常、价格跳变大、信号互相冲突）优先 FLAT；波动不大且单边确认时果断顺势开仓。reason 至少含 1 个具体数值。",
        "- 默认 Maker 挂单、不急于成交：LONG 的 entry_low 放在更优低吸位（支撑/EMA/回调/前低），SHORT 的 entry_high 放在更优高空位（阻力/EMA/反弹/前高），系统会用该价位挂限价单等待成交，不追价。",
        f"- 入场区可在现价 ±{maker_tol}% 内；只有 confidence ≥ {taker_min} 且入场区贴近现价（±{taker_tol}%）才会市价 Taker。",
        "- 持仓中可以按价格行为微调入场/对冲止损/止盈/加减；系统只会执行符合同向的目标。",
    ]
    if arb:
        tasks.append("- 允许利用基差、资金费率分位、主动买卖比、大户多空做反手套利类操作，但必须写明数值依据。")
    L = [
        f"## 时间\n{snap['generated_at']}（北京时间）｜交易日 {snap['today']}",
        "",
        *tasks,
        "",
        *_aggressive_context(snap, ctx, cfg),
        "",
        "## 硬约束（违反会被系统拒绝）",
        f"1. risk_pct ≤ {r['risk_pct_per_trade']}%；杠杆 1~{r['max_leverage']}x；"
        f"止损距离 {r['min_stop_pct']}%~{r['max_stop_pct']}%；盈亏比 ≥ {r['min_rr']}%。",
        f"2. 默认 Maker 挂单：LONG 用 entry_low、SHORT 用 entry_high 作为更优挂单价，"
        f"入场区必须在现价 ±{maker_tol}% 内；只有 confidence ≥ {taker_min} 且入场区在现价 "
        f"±{taker_tol}% 内才走市价 Taker。LONG 止损低于挂单价、止盈高于挂单价，SHORT 相反。"
        "入场区需满足 entry_low > 0；若 entry_low > entry_high，系统统一取较高值作为参考价。"
        "LONG 止损低于该参考价、止盈高于该参考价；SHORT 相反。",
        "3. 当日亏损触顶才停止交易；否则每轮保持仓位，禁止用 FLAT 逃避决策。",
        "",
        "## 输出 JSON（字段必填，全部中文，尽量短）",
        "{",
        '  "action": "LONG|SHORT|FLAT",',
        '  "entry_low": 0.00, "entry_high": 0.00, "stop": 0.00, "tp": 0.00,',
        '  "leverage": 10, "risk_pct": 2.5, "confidence": 0.78,',
        '  "drivers": ["含数值的驱动1", "含数值的驱动2"],',
        '  "memory_applied": "用了哪条记忆，50字内",',
        '  "reason": "核心理由，60字内且至少含一个具体数值",',
        '  "position_plan": "持仓处理：持有/收紧/反手及价位，50字内"',
        "}",
    ]
    return context.enforce_total("\n".join(L), b["total_chars"])


def build(snap: dict, ctx: dict, cfg: dict) -> str:
    if config.is_aggressive(cfg):
        return _build_aggressive(snap, ctx, cfg)
    q = snap["quote"]
    b = context.limits(cfg)
    price = float(q["price"])
    r = cfg["risk"]
    pos = snap.get("position") or {"side": "FLAT", "qty": 0}
    acct = snap.get("account") or {}
    e = cfg["execution"]
    tol = float(e.get("entry_zone_tolerance_pct", 1.5))
    maker_tol = float(e.get("maker_entry_tolerance_pct") or max(tol, 3.0))
    taker_min = float(e.get("taker_min_confidence") or 0.8)
    if str(e.get("entry_mode") or "maker").lower() in ("maker", "maker_only"):
        entry_desc = (f"开仓默认 Maker 限价挂单（post-only，只吃挂不吃单），不急于成交、不追价："
                      f"LONG 取 entry_low、SHORT 取 entry_high 作为更优挂单价，系统会挂在现价被动一侧并等待成交；"
                      f"入场区可在现价 ±{maker_tol}% 内。只有 confidence ≥ {taker_min} 且入场区贴近现价"
                      f"（±{tol}%）时才市价 Taker。")
    else:
        entry_desc = f"开仓按市价成交（Taker）；入场区仅用于报告与复盘，必须位于现价 ±{tol}% 内。"
    L = [
        f"## 时间\n{snap['generated_at']}（北京时间）｜交易日 {snap['today']}｜本次是小时级定时决策",
        "",
        "## 你的任务",
        "- 输出的是【目标持仓方向】，系统会把当前真实持仓与目标做差：相同则持有并只收紧止损，相反则平仓反手，FLAT 则平仓。",
        "- 每小时调用一次，持仓会跨小时持续。不要为了产生动作而交易；无优势就输出 FLAT（若已有持仓，FLAT 会平仓）。",
        "- 与上一条决策保持连贯：若行情未推翻原逻辑，优先维持方向，避免小时级反复改口。",
        f"- {entry_desc}止损/止盈触发后一律按市价（Taker）成交，会有正常滑点，止损价要给安全边际。",
        "- 已有持仓时，若维持同方向，必须给出当前或更优的止损；系统只会把止损朝盈利方向收紧，绝不会放宽。",
        "",
        *context.clip_lines(_pos_block(pos, snap.get("local"), acct), 900),
        *context.clip_lines(_decisions_block(snap.get("recent_decisions") or []), b["decisions_chars"]),
        *context.clip_lines(_trades_block(snap.get("recent_trades") or []), b["trades_chars"]),
        *context.clip_lines(_memory_block(ctx), b["memory_chars"]),
        *context.clip_lines(_market_block(snap), b.get("market_chars", 5200)),
        "",
        "## 硬约束（违反会被系统降级为不交易）",
        f"1. 单笔风险 risk_pct ≤ {r['risk_pct_per_trade']}%（按权益×风险%÷止损距离计算仓位）。",
        f"2. 杠杆 1~{r['max_leverage']}x；止损距离 {r['min_stop_pct']}%~{r['max_stop_pct']}%；"
        f"盈亏比 ≥ {r['min_rr']}。",
        "3. 默认 Maker 挂单：LONG 用 entry_low、SHORT 用 entry_high 作更优挂单价，"
        f"入场区可在现价 ±{maker_tol}% 内；LONG 止损低于挂单价、止盈高于挂单价，SHORT 相反；止损/止盈必须给具体数字。"
        "入场区需满足 entry_low > 0；若 entry_low > entry_high，系统统一取较高值作为参考价。"
        "LONG 止损低于该参考价、止盈高于该参考价；SHORT 相反。",
        "4. 当日亏损达到上限、连续止损冷却期内，不得开新仓。",
        "5. 新开仓置信度低于 0.4 时不交易。",
        "6. 数据公布前后 30 分钟避免开新仓；已有持仓可用更宽止损规避噪声。",
        "7. 理由必须量化：reason 或 drivers 中至少引用 2 个来自上面快照的具体数值（如费率 0.002%、基差 -0.05%、买卖比 0.81、RSI 42、ATR 1.2%、24h 振幅 3.1%）。",
        "8. 输出 FLAT 时必须点名是哪个因子否定了交易（例如“主动买卖 0.81 偏空叠加日线 EMA20 下方”），"
        "不得只写“信号冲突/缺乏优势/观望”；否则系统判为无效并强制重试一次。",
        "",
        "## 输出 JSON（所有字段必填，中文表述）",
        "{",
        '  "action": "LONG|SHORT|FLAT",',
        '  "entry_low": 0.00, "entry_high": 0.00, "stop": 0.00, "tp": 0.00,',
        '  "leverage": 5, "risk_pct": 2.0, "hold_hours": 6, "confidence": 0.0,',
        '  "regime": "趋势|区间|高波动",',
        '  "bias_h1": "多|空|中性", "bias_daily": "多|空|中性",',
        '  "drivers": ["驱动因子1（含数值）", "驱动因子2", "驱动因子3"],',
        '  "bull_case": "支持做多的最强理由，60字内",',
        '  "bear_case": "支持做空的最强理由，60字内",',
        '  "scenarios": [{"name":"基准","prob":50,"target":0.00}],',
        '  "macro_summary": "美元/利率/风险偏好环境，120字内",',
        '  "cross_asset_summary": "跨资产联动解读，100字内",',
        '  "news_summary": "消息面要点与影响，100字内",',
        '  "technical_summary": "多周期技术结论，100字内",',
        '  "positioning_summary": "资金费率/持仓/多空比/情绪，60字内",',
        '  "memory_applied": "本次具体应用了哪条记忆及为何适用，80字内",',
        '  "reason": "本次目标持仓的核心理由，80字内，必须含至少两个具体数值",',
        '  "risk": "主要风险，60字内",',
        '  "invalidation": "什么价位/事件出现则判断失效，40字内",',
        '  "position_plan": "对已有持仓的处理说明：持有/收紧止损/平仓/反手及价位，60字内"',
        "}",
    ]
    return context.enforce_total("\n".join(L), b["total_chars"])


_CITE_KW = ("费率", "基差", "主动买卖", "买卖比", "大户", "成交量", "量能", "链上", "市值占比",
            "未平仓", "持仓量", "多空", "RSI", "MACD", "均线", "EMA", "ATR", "振幅", "涨跌",
            "布林", "支撑", "阻力", "新闻", "事件", "CPI", "恐惧",
            "美元", "美债", "纳指", "标普", "VIX", "非农", "利率", "降息", "加息",
            "鲍威尔", "风险偏好", "对手币")
_NUM_RE = re.compile(r"-?\d+(?:\.\d+)?")


def _cited(data: dict, aggressive: bool = False) -> bool:
    """是否引用了具体因子数值（排除 15m / 1小时 / 5x / 年份 这类非指标数字）。"""
    text = " ".join(str(data.get(k) or "") for k in
                    ("reason", "positioning_summary", "technical_summary"))
    text += " " + " ".join(str(x) for x in (data.get("drivers") or []))
    nums = []
    for m in _NUM_RE.finditer(text):
        tail = text[m.end():]
        if re.match(r"\s*(m|h|d|x|小时|分钟|天|周|根|个|倍|k)", tail, re.I):
            continue
        tok = m.group().lstrip("-")
        if "." not in tok and len(tok) >= 4:  # 年份/时间戳不算指标
            continue
        nums.append(tok)
    return len(nums) >= (1 if aggressive else 2) and any(k in text for k in _CITE_KW)


def sanitize(plan: dict, snap: dict, cfg: dict | None = None) -> dict:
    # decide() already validates; keep hook for engine compatibility.
    if not isinstance(plan, dict):
        return fallback_plan(snap, cfg or config.load(), "invalid plan type")
    plan.setdefault("price", (snap.get("quote") or {}).get("price"))
    return plan


def decide(snap: dict, cfg: dict | None = None) -> dict:
    cfg = cfg or config.load()
    price = float(snap["quote"]["price"])
    ctx = memory.load_context(cfg)
    snap["memory"] = ctx
    agg = config.is_aggressive(cfg)
    force = agg and not config.allow_flat(cfg)
    system = _system(cfg)
    prompt_text = build(snap, ctx, cfg)
    max_tokens = int(cfg["ai"].get("max_tokens") or 2400)
    try:
        data = ai.ask(prompt_text, system=system, max_tokens=max_tokens)
        data["source"] = "ai:" + ai.model()
    except Exception as e:
        if force:
            out = fallback_plan(snap, cfg, f"AI 调用失败，按规则开仓：{e}")
            out["invalid"] = out.get("action") == "FLAT"
            return out
        out = _flat(f"AI 调用失败，本轮不交易：{e}", snap, source="none")
        out["invalid"] = True
        return out

    # 硬性要求：理由必须量化；激进模式禁止 FLAT；不达标重试一次
    rejected = (not _cited(data, aggressive=agg)) or (force and str(data.get("action") or "").upper() == "FLAT")
    if rejected:
        try:
            if force and str(data.get("action") or "").upper() == "FLAT":
                note = ("\n\n## 上一次输出被拒（强制持仓）\n"
                        "本模式禁止 FLAT，必须改选 LONG 或 SHORT；"
                        "若倾向空仓，请选更弱的反向并收紧止损，或用反手表达。")
            else:
                note = ("\n\n## 上一次输出被拒\n"
                        f"上一次的 reason/drivers 没有引用具体数据。请重写：reason 至少包含"
                        f"{1 if agg else 2} 个具体数值；若为 FLAT，必须点名否定因子及其数值。")
            data = ai.ask(prompt_text + note, system=system, max_tokens=max_tokens)
            data["source"] = "ai:" + ai.model()
        except Exception:
            pass
        if force and str(data.get("action") or "").upper() == "FLAT":
            out = fallback_plan(snap, cfg, "AI 仍输出 FLAT，按规则强制开仓")
            _carry_text(out, data)
            out["invalid"] = out.get("action") == "FLAT"
            return out
        if not _cited(data, aggressive=agg):
            if force:
                out = fallback_plan(snap, cfg, "AI 未按量化要求输出，按规则开仓")
                _carry_text(out, data)
                out["invalid"] = out.get("action") == "FLAT"
                return out
            out = _flat("AI 未按硬性要求引用因子数据，本轮不交易", snap,
                        source=data.get("source") or "ai")
            out["invalid"] = True
            _carry_text(out, data)
            return out

    plan, err = risk.validate_plan(data, price, cfg)
    if plan is None:
        _log(f"AI 指令无效（{err}），source={data.get('source') or 'ai'}, "
             f"symbol={config.symbol()}, action={data.get('action')!r}")
        if force:
            out = fallback_plan(snap, cfg, f"AI 指令无效（{err}），按规则开仓")
            _carry_text(out, data)
            out["invalid"] = out.get("action") == "FLAT"
            return out
        out = _flat(f"AI 指令无效（{err}），本轮不交易", snap,
                    source=data.get("source") or "ai")
        out["invalid"] = True
        _carry_text(out, data)
        return out

    out = dict(plan)
    out.update({
        "date": snap["today"],
        "ts": snap["generated_at"],
        "price": price,
        "basis": snap["quote"]["basis"],
        "source": data.get("source") or "ai",
        "status": "pending",
        "invalid": False,
    })
    _carry_text(out, data)
    return out


_TEXT_FIELDS = ("regime", "bias_h1", "bias_daily", "bull_case", "bear_case", "reason",
                "macro_summary", "cross_asset_summary", "news_summary", "technical_summary",
                "positioning_summary", "memory_applied", "event_risk", "risk", "invalidation",
                "position_plan")
_LIST_FIELDS = ("drivers", "scenarios")


def _carry_text(out: dict, data: dict) -> None:
    for k in _TEXT_FIELDS:
        if not out.get(k) and data.get(k):
            out[k] = str(data[k])
    for k in _LIST_FIELDS:
        if not out.get(k) and data.get(k):
            out[k] = data[k]
    if out.get("confidence") is None:
        out["confidence"] = data.get("confidence") or 0
    if out.get("hold_hours") is None:
        out["hold_hours"] = data.get("hold_hours")


def fallback_plan(snap: dict, cfg: dict, reason: str) -> dict:
    """强制开仓模式的规则兜底：AI 失败/违规时用 15m/1h 信号给出可下单的计划。"""
    price = float(snap["quote"]["price"])
    r = cfg["risk"]
    tf = (snap.get("tech") or {}).get("tf") or {}
    pos = snap.get("position") or {"side": "FLAT"}
    score = 0.0
    for key in ("15m", "1h"):
        f = tf.get(key) or {}
        trend = str(f.get("trend") or "")
        score += 1 if ("多" in trend and "空" not in trend) else (-1 if "空" in trend else 0)
        rsi = float(f.get("rsi") or 50)
        score += 1 if rsi >= 55 else (-1 if rsi <= 45 else 0)
    chg = float((snap.get("tech") or {}).get("chg_1d") or 0)
    if abs(chg) >= 1.0:
        score += 1 if chg > 0 else -1
    allow_flat = config.allow_flat(cfg)
    vol_pct = abs(chg)
    # Extreme volatility or no edge -> flat when allowed.
    if allow_flat and (vol_pct >= 35 or abs(score) < 0.5):
        out = _flat(f"高波动/信号不足，空仓观望: {reason}", snap, source="rule-fallback")
        out["confidence"] = 0.2
        return out
    # Moderate volatility but clear direction -> be decisive (do not force flat).
    if abs(score) < 0.5:
        score = 1 if pos.get("side") == "LONG" else (-1 if pos.get("side") == "SHORT" else 1)
    side = "LONG" if score > 0 else "SHORT"
    atr_px = float((tf.get("15m") or {}).get("atr") or 0) or float((tf.get("1h") or {}).get("atr") or 0)
    base_dist = atr_px / price * 100 if atr_px else 0.5
    lo = max(0.35, float(r["min_stop_pct"]) + 0.15)
    hi = min(float(r["max_stop_pct"]) * 0.9, 8.0)
    dist = min(hi, max(lo, round(base_dist * 1.1, 2)))
    rr = max(float(r["min_rr"]), 1.2)
    off = min(0.1, float(cfg["execution"].get("entry_zone_tolerance_pct") or 0.8) / 4)
    elo, ehi = risk._rpx(price * (1 - off / 100), price), risk._rpx(price * (1 + off / 100), price)
    sign = 1 if side == "LONG" else -1
    cand = {
        "action": side, "entry_low": elo, "entry_high": ehi,
        "stop": risk._rpx(price * (1 - sign * dist / 100), price),
        "tp": risk._rpx(price * (1 + sign * dist * rr / 100), price),
        "leverage": min(int(r["max_leverage"]), 10),
        "risk_pct": float(r["risk_pct_per_trade"]), "confidence": 0.55,
        "drivers": [f"15m RSI {(tf.get('15m') or {}).get('rsi')}", f"24h涨跌 {chg}%"],
        "reason": str(reason)[:80], "memory_applied": "按最近复盘策略执行",
        "position_plan": "按规则给出的方向与保护价执行",
    }
    valid, err = risk.validate_plan(cand, price, cfg)
    if valid is None:
        for d in (0.6, 1.0, 1.5, 2.0, 3.0):
            if not (lo <= d <= hi):
                continue
            cand["stop"] = risk._rpx(price * (1 - sign * d / 100), price)
            cand["tp"] = risk._rpx(price * (1 + sign * d * rr / 100), price)
            valid, err = risk.validate_plan(cand, price, cfg)
            if valid is not None:
                break
    if valid is None:
        out = _flat(f"规则兜底也无法生成有效仓位（{err}）", snap, source="rule-fallback")
        out["invalid"] = True
        return out
    out = dict(valid)
    out.update({"date": snap["today"], "ts": snap["generated_at"], "price": price,
                "basis": snap["quote"]["basis"], "source": "rule-fallback",
                "status": "pending", "invalid": False})
    _carry_text(out, cand)
    return out


def _flat(reason: str, snap: dict, source: str = "rule") -> dict:
    return {
        "date": snap["today"], "ts": snap["generated_at"], "action": "FLAT",
        "entry_low": None, "entry_high": None, "stop": None, "tp": None,
        "leverage": 0, "risk_pct": 0.0, "rr": None, "stop_dist_pct": None,
        "regime": "", "bias_h1": "", "bias_daily": "", "drivers": [],
        "bull_case": "", "bear_case": "", "scenarios": [],
        "reason": reason, "macro_summary": "", "cross_asset_summary": "",
        "news_summary": "", "technical_summary": "", "positioning_summary": "",
        "memory_applied": "", "event_risk": "", "risk": "", "invalidation": "",
        "position_plan": "", "hold_hours": None, "confidence": 0.0,
        "price": float(snap["quote"]["price"]), "basis": snap["quote"]["basis"],
        "source": source, "status": "pending", "invalid": False,
    }
