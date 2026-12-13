# -*- coding: utf-8 -*-
"""把市场快照、真实持仓、近期交易与分层记忆拼成决策提示词。"""

from __future__ import annotations

import datetime as dt
import re

from . import ai, config, memory, risk

SYSTEM = (
    "你是一个每天 24 小时、每小时被唤醒一次的 {sym} 永续合约交易系统。"
    "你不是给出一次性建议，而是管理一个持续存在的真实仓位：每次输出的是目标持仓方向。"
    "你必须优先保护本金，严格遵守给定约束，只依据提供的数据决策，不得编造数据。"
    "你的经验来自系统注入的分层记忆（原则/模式/教训），必须显式运用并接受历史证据修正。"
    "输出纯 JSON，不要 markdown，不要解释。"
)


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
        "### 跨资产（风险偏好 / 美元 / 利率）",
    ]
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


def build(snap: dict, ctx: dict, cfg: dict) -> str:
    q = snap["quote"]
    price = float(q["price"])
    r = cfg["risk"]
    pos = snap.get("position") or {"side": "FLAT", "qty": 0}
    acct = snap.get("account") or {}
    e = cfg["execution"]
    tol = e.get("entry_zone_tolerance_pct", 1.5)
    if str(e.get("entry_mode") or "market").lower() == "maker":
        entry_desc = (f"开仓用 Maker 限价单（post-only，只吃挂不吃单）：价格取现价另一侧 "
                      f"{e.get('maker_offset_pct', 0.05)}%，并落在你给的入场区内；"
                      f"{e.get('maker_wait_sec', 40)}s 内未成交则撤单放弃本次开仓（不会追价成交）。"
                      f"因此入场区必须贴近现价（{tol}%内），否则很可能不成交。")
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
        *_pos_block(pos, snap.get("local"), acct),
        *_decisions_block(snap.get("recent_decisions") or []),
        *_trades_block(snap.get("recent_trades") or []),
        *_memory_block(ctx),
        *_market_block(snap),
        "",
        "## 硬约束（违反会被系统降级为不交易）",
        f"1. 单笔风险 risk_pct ≤ {r['risk_pct_per_trade']}%（按权益×风险%÷止损距离计算仓位）。",
        f"2. 杠杆 1~{r['max_leverage']}x；止损距离 {r['min_stop_pct']}%~{r['max_stop_pct']}%；"
        f"盈亏比 ≥ {r['min_rr']}。",
        "3. LONG：stop < 现价、tp > 现价；SHORT 相反；止损/止盈必须给具体数字。",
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
        '  "leverage": 5, "risk_pct": 1.0, "hold_hours": 6, "confidence": 0.0,',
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
    return "\n".join(L)


_CITE_KW = ("费率", "基差", "主动买卖", "买卖比", "大户", "成交量", "量能", "链上", "市值占比",
            "未平仓", "持仓量", "多空", "RSI", "MACD", "均线", "EMA", "ATR", "振幅", "涨跌",
            "布林", "支撑", "阻力", "新闻", "事件", "CPI", "恐惧")
_NUM_RE = re.compile(r"-?\d+(?:\.\d+)?")


def _cited(data: dict) -> bool:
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
    return len(nums) >= 2 and any(k in text for k in _CITE_KW)


def decide(snap: dict, cfg: dict | None = None) -> dict:
    cfg = cfg or config.load()
    price = float(snap["quote"]["price"])
    ctx = memory.load_context(cfg)
    snap["memory"] = ctx
    try:
        data = ai.ask(build(snap, ctx, cfg), system=SYSTEM.format(sym=config.symbol()),
                      max_tokens=int(cfg["ai"].get("max_tokens") or 2400))
        data["source"] = "ai:" + ai.model()
    except Exception as e:
        out = _flat(f"AI 调用失败，本轮不交易：{e}", snap, source="none")
        out["invalid"] = True
        return out

    # 硬性要求：理由必须量化，且 FLAT 必须点名否定因子；不达标重试一次
    if not _cited(data):
        try:
            note = ("\n\n## 上一次输出被拒\n"
                    "上一次的 reason/drivers 没有引用具体数据。请重写：reason 至少包含两个具体数值；"
                    "若为 FLAT，必须点名否定交易的因子及其数值。")
            data = ai.ask(build(snap, ctx, cfg) + note,
                          system=SYSTEM.format(sym=config.symbol()),
                          max_tokens=int(cfg["ai"].get("max_tokens") or 2400))
            data["source"] = "ai:" + ai.model()
        except Exception:
            pass
        if not _cited(data):
            out = _flat("AI 未按硬性要求引用因子数据，本轮不交易", snap,
                        source=data.get("source") or "ai")
            out["invalid"] = True
            _carry_text(out, data)
            return out

    plan, err = risk.validate_plan(data, price, cfg)
    if plan is None:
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
