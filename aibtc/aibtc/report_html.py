# -*- coding: utf-8 -*-
"""邮件模板：小时交易报告 + 7 天复盘 + 运行错误。

全部内联样式，兼容常见邮箱客户端。
"""

from __future__ import annotations

from html import escape as esc

from . import config

RED = "#c62828"
GREEN = "#2e7d32"
GREY = "#6b7280"
DARK = "#111827"
BLUE = "#1d4ed8"

SIDE_CN = {"LONG": "做多", "SHORT": "做空", "FLAT": "空仓"}


def _money(v, suffix="") -> str:
    return "-" if v is None else f"{float(v):,.2f}{suffix}"


def _th(text: str, align: str = "left") -> str:
    return (f'<th align="{align}" style="padding:8px 10px;background:#f3f4f6;'
            f'border-bottom:1px solid #e5e7eb;font-size:12px;color:#374151;'
            f'font-weight:600;white-space:nowrap">{text}</th>')


def _td(text, align: str = "left", color: str = DARK, bold: bool = False) -> str:
    return (f'<td align="{align}" style="padding:8px 10px;border-bottom:1px solid #f0f0f0;'
            f'font-size:13px;color:{color};font-weight:{600 if bold else 400}">{text}</td>')


def runtime_block(cfg: dict | None = None) -> str:
    """把当前运行模式（激进/平稳）与生效参数写进邮件网页，便于核对。"""
    cfg = cfg or config.load()
    agg = config.is_aggressive(cfg)
    r = cfg.get("risk") or {}
    e = cfg.get("execution") or {}
    label = "激进高频（AGGRESSIVE）" if agg else "平稳小时（STEADY）"
    rows = [
        ("交易模式", label),
        ("交易间隔", f"{config.interval_min(cfg)} 分钟"),
        ("是否保持空仓", "否 · 每次触发必须开仓（禁止 FLAT）" if not config.allow_flat(cfg)
                     else "是 · 允许 FLAT 空仓观望"),
        ("复利策略", (f"开启 · 基准 {r.get('risk_pct_per_trade')}% "
                    f"→ 上限 {r.get('max_risk_pct', '-')}%（系数 {e.get('compound_factor', 1)}）"
                    if e.get("compound") else "关闭")),
        ("逐笔复盘迭代", "开启 · 每笔平仓后更新胜率与策略" if e.get("evolve_each_trade", True)
                     else "关闭 · 仅周报归并"),
        ("单笔风险 / 杠杆上限", f"{r.get('risk_pct_per_trade')}% / {r.get('max_leverage')}x"),
        ("止损区间 / 最低盈亏比", f"{r.get('min_stop_pct')}% ~ {r.get('max_stop_pct')}% / ≥ {r.get('min_rr')}"),
        ("名目上限 / 日亏上限", f"权益 {r.get('max_notional_pct')}% / {r.get('daily_loss_limit_pct')}%"),
        ("每日最多开仓 / 冷却", f"{r.get('max_trades_per_day')} 次 / {r.get('cooldown_min')} 分钟"),
        ("开仓方式 / 套利", f"{str(e.get('entry_mode') or 'market').upper()} / "
                        f"{'允许基差·费率·跨资产反手套利' if e.get('arbitrage') else '禁止'}"),
    ]
    trs = "".join(
        f'<tr><td style="padding:5px 0;font-size:13px;color:{GREY}">{esc(str(k))}</td>'
        f'<td style="padding:5px 0 5px 12px;font-size:13px"><b>{esc(str(v))}</b></td></tr>'
        for k, v in rows
    )
    return _section("运行模式与生效参数",
                    f'<table width="100%" cellpadding="0" cellspacing="0" style="border-collapse:collapse">{trs}</table>',
                    "参数来自 .env（TRADING_MODE / TRADE_INTERVAL_MIN / ALLOW_FLAT / AGG_*）与 config.json")


def _section(title: str, body: str, sub: str = "") -> str:
    subline = (f'<div style="font-size:12px;color:{GREY};margin-top:2px">{esc(sub)}</div>'
               if sub else "")
    return f"""
<table width="100%" cellpadding="0" cellspacing="0" style="margin:0 0 18px 0;border:1px solid #e5e7eb;border-radius:8px;border-collapse:separate">
  <tr><td style="padding:14px 18px 6px 18px">
    <div style="font-size:15px;font-weight:700;color:{DARK}">{esc(title)}</div>{subline}
  </td></tr>
  <tr><td style="padding:6px 18px 16px 18px">{body}</td></tr>
</table>"""


def _pnl_color(v) -> str:
    return RED if (v or 0) >= 0 else GREEN


def _exec_card(exec_result: dict, plan: dict, position: dict, local: dict | None) -> str:
    kind = exec_result.get("kind") or "NOOP"
    note = exec_result.get("note") or ""
    p = exec_result.get("position") or local or {}
    tr = exec_result.get("trade") or {}

    if kind in ("OPEN", "REVERSE") and exec_result.get("executed"):
        side = p.get("side") or plan.get("action")
        color = RED if side == "LONG" else GREEN
        is_pending = bool(exec_result.get("pending") or p.get("order_id"))
        if is_pending:
            verb = "挂单" + SIDE_CN.get(side, side)
            side_txt = ""
        else:
            verb = "新开" if kind == "OPEN" else "反手"
            side_txt = " " + SIDE_CN.get(side, side)
        head = (f'<div style="font-size:30px;font-weight:800;color:{color};letter-spacing:2px">'
                f'{verb}{side_txt} {config.symbol()} · {p.get("leverage") or plan.get("leverage")}x</div>')
        price_label = "挂单价" if is_pending else "成交"
        body = f"""
<table width="100%" cellpadding="0" cellspacing="0" style="margin-top:10px">
<tr>
  <td style="padding:6px 0;font-size:13px">数量 <b>{p.get('qty')}</b> {config.unit()}</td>
  <td style="padding:6px 0;font-size:13px">{price_label} <b>{p.get('entry')}</b></td>
  <td style="padding:6px 0;font-size:13px">止损 <b style="color:{GREEN}">{p.get('stop') or plan.get('stop')}</b></td>
  <td style="padding:6px 0;font-size:13px">止盈 <b style="color:{RED}">{p.get('tp') or plan.get('tp')}</b></td>
</tr>
<tr>
  <td style="padding:6px 0;font-size:13px">风险 <b>{p.get('risk_usdt') if p.get('risk_usdt') is not None else '-'} USDT</b></td>
  <td style="padding:6px 0;font-size:13px">盈亏比 <b>{plan.get('rr')}</b></td>
  <td style="padding:6px 0;font-size:13px">置信度 <b>{plan.get('confidence')}</b></td>
  <td style="padding:6px 0;font-size:13px">预计持有 <b>{plan.get('hold_hours') or '-'}h</b></td>
</tr>
</table>
<div style="font-size:12px;color:{GREY};margin-top:8px">{"保护单：止盈/止损已随 Maker 挂单附带，成交后自动激活为 OCO；未成交不追价。" if is_pending else "保护单：止损/止盈已挂交易所侧（closePosition），任务中断仍有效。"}{esc(note)}</div>"""
    elif kind == "CLOSE" and exec_result.get("executed"):
        pnl = tr.get("pnl_usdt")
        color = _pnl_color(pnl)
        head = (f'<div style="font-size:30px;font-weight:800;color:{color};letter-spacing:2px">'
                f'已平仓 · {pnl:+.2f} USDT</div>' if pnl is not None else
                '<div style="font-size:30px;font-weight:800;color:#6b7280">已平仓</div>')
        body = f"""
<table width="100%" cellpadding="0" cellspacing="0" style="margin-top:10px">
<tr>
  <td style="padding:6px 0;font-size:13px">方向 <b>{SIDE_CN.get(tr.get('side'), tr.get('side') or '-')}</b></td>
  <td style="padding:6px 0;font-size:13px">开仓 <b>{tr.get('entry') or '-'}</b></td>
  <td style="padding:6px 0;font-size:13px">平仓 <b>{tr.get('exit') or '-'}</b></td>
  <td style="padding:6px 0;font-size:13px">持有 <b>{tr.get('hold_hours') or '-'}h</b></td>
</tr>
<tr>
  <td style="padding:6px 0;font-size:13px">保证金收益率 <b style="color:{color}">{tr.get('pnl_pct_margin') if tr.get('pnl_pct_margin') is not None else '-'}%</b></td>
  <td style="padding:6px 0;font-size:13px">手续费 <b>{tr.get('fees') or 0}</b></td>
  <td colspan="2" style="padding:6px 0;font-size:13px">平仓原因 <b>{esc(str(tr.get('close_reason') or note))}</b></td>
</tr>
</table>"""
    elif kind == "ADJUST":
        head = '<div style="font-size:28px;font-weight:800;color:#1d4ed8;letter-spacing:2px">保护单已调整</div>'
        body = f'<div style="font-size:13px;color:#374151;margin-top:10px">{esc(note)}</div>'
    elif kind == "ERROR":
        head = '<div style="font-size:28px;font-weight:800;color:#b91c1c;letter-spacing:2px">执行异常</div>'
        body = f'<div style="font-size:13px;color:#374151;margin-top:10px">{esc(note)}</div>'
    elif position.get("side") != "FLAT":
        color = RED if position["side"] == "LONG" else GREEN
        up = position.get("unrealized")
        head = (f'<div style="font-size:28px;font-weight:800;color:{color};letter-spacing:2px">'
                f'持有{SIDE_CN.get(position["side"], position["side"])} · {up if up is not None else "-"} USDT</div>')
        body = (f'<div style="font-size:13px;color:#374151;margin-top:10px">'
                f'目标方向与当前持仓一致，维持仓位。{esc(note)}</div>')
    else:
        head = '<div style="font-size:28px;font-weight:800;color:#6b7280;letter-spacing:2px">空仓观望</div>'
        body = f'<div style="font-size:13px;color:#374151;margin-top:10px">{esc(note or "无优势信号，不开仓")}</div>'

    return f"""
<table width="100%" cellpadding="0" cellspacing="0" style="margin:0 0 18px 0;border:2px solid #111827;border-radius:10px">
  <tr><td style="padding:18px 22px;background:#ffffff">
    <div style="font-size:11px;color:{GREY};letter-spacing:3px;margin-bottom:6px">HOURLY EXECUTION · AI TARGET POSITION</div>
    {head}{body}
  </td></tr>
</table>"""


def _account_block(account: dict, day: dict, stats: dict) -> str:
    eq = account.get("equity")
    start = day.get("start_equity")
    day_pct = None
    if eq and start:
        day_pct = (float(eq) / float(start) - 1) * 100
    rows = f"""
<table width="100%" cellpadding="0" cellspacing="0" style="border-collapse:collapse">
<tr>
  <td style="padding:6px 0;font-size:13px">账户权益 <b>{_money(eq, ' USDT')}</b></td>
  <td style="padding:6px 0;font-size:13px">可用 <b>{_money(account.get('available'), ' USDT')}</b></td>
  <td style="padding:6px 0;font-size:13px">未实现 <b style="color:{_pnl_color(account.get('unrealized'))}">{_money(account.get('unrealized'), ' USDT')}</b></td>
  <td style="padding:6px 0;font-size:13px">今日权益变化 <b style="color:{_pnl_color(day_pct)}">{'-' if day_pct is None else f'{day_pct:+.2f}%'}</b></td>
</tr>
<tr>
  <td style="padding:6px 0;font-size:13px">今日已实现 <b style="color:{_pnl_color(day.get('realized_pnl'))}">{_money(day.get('realized_pnl'), ' USDT')}</b></td>
  <td style="padding:6px 0;font-size:13px">今日开仓次数 <b>{day.get('opens', 0)}</b></td>
  <td style="padding:6px 0;font-size:13px">近7天交易 <b>{stats.get('trades', 0)}</b> 笔</td>
  <td style="padding:6px 0;font-size:13px">近7天胜率 <b>{stats.get('win_rate') if stats.get('win_rate') is not None else '-'}%</b></td>
</tr>
</table>"""
    return _section("账户与当日状态", rows,
                    "风控状态：" + ("已停止开仓" if day.get("halted") else "正常"))


def _position_block(position: dict, local: dict | None) -> str:
    if not position or position.get("side") == "FLAT":
        body = f'<div style="font-size:13px;color:#374151">交易所当前无 {config.symbol()} 持仓。</div>'
    else:
        mark = position.get("mark") or 0
        entry = position.get("entry") or 0
        pct = (float(mark) / float(entry) - 1) * 100 * (1 if position["side"] == "LONG" else -1) if entry else 0
        stop = (local or {}).get("stop")
        tp = (local or {}).get("tp")
        up_txt = f"{position.get('unrealized')} USDT（{pct:+.2f}%）"
        updn = f'<span style="color:{_pnl_color(pct)}">{up_txt}</span>'
        body = f"""
<table width="100%" cellpadding="0" cellspacing="0" style="border-collapse:collapse">
<tr>{_th("方向")}{_th("数量")}{_th("开仓均价", "right")}{_th("标记价", "right")}{_th("浮动盈亏", "right")}{_th("杠杆", "right")}{_th("强平价", "right")}</tr>
<tr>{_td(SIDE_CN.get(position['side'], position['side']), DARK, RED if position['side'] == 'LONG' else GREEN, True)}
{_td(f"{position.get('qty')} {config.unit()}")}{_td(entry, "right")}{_td(mark, "right")}
{_td(updn, "right")}
{_td(f"{position.get('leverage')}x", "right")}{_td(position.get('liq') or "-", "right")}</tr>
</table>
<div style="font-size:12px;color:{GREY};margin-top:6px">
交易所侧保护：止损 {stop if stop else '未设置'} ｜ 止盈 {tp if tp else '未设置'} ｜
{'有保护单' if stop else '无保护单（下一轮优先处理）'}
</div>"""
    return _section("真实持仓", body)


def _decision_block(plan: dict) -> str:
    act = plan.get("action")
    color = RED if act == "LONG" else (GREEN if act == "SHORT" else GREY)
    body = f"""
<div style="font-size:24px;font-weight:800;color:{color};letter-spacing:1px">
目标方向：{SIDE_CN.get(act, act)}
</div>
<table width="100%" cellpadding="0" cellspacing="0" style="margin-top:10px;border-collapse:collapse">
<tr>
  <td style="padding:6px 0;font-size:13px">入场参考区 <b>{plan.get('entry_low') if plan.get('entry_low') is not None else '-'} ~ {plan.get('entry_high') if plan.get('entry_high') is not None else '-'}</b></td>
  <td style="padding:6px 0;font-size:13px">止损 <b>{plan.get('stop') if plan.get('stop') is not None else '-'}</b></td>
  <td style="padding:6px 0;font-size:13px">止盈 <b>{plan.get('tp') if plan.get('tp') is not None else '-'}</b></td>
  <td style="padding:6px 0;font-size:13px">盈亏比 <b>{plan.get('rr') if plan.get('rr') is not None else '-'}</b></td>
</tr>
<tr>
  <td style="padding:6px 0;font-size:13px">杠杆 <b>{plan.get('leverage') or '-'}x</b></td>
  <td style="padding:6px 0;font-size:13px">风险预算 <b>{plan.get('risk_pct') or '-'}%</b></td>
  <td style="padding:6px 0;font-size:13px">置信度 <b>{plan.get('confidence') if plan.get('confidence') is not None else '-'}</b></td>
  <td style="padding:6px 0;font-size:13px">来源 <b>{esc(str(plan.get('source') or '-'))}</b></td>
</tr>
</table>
<div style="font-size:13px;line-height:1.8;margin-top:10px">
{esc(plan.get('reason') or '-')}
</div>
<div style="font-size:12px;color:{BLUE};margin-top:6px">
持仓处理：{esc(plan.get('position_plan') or '-')}<br>
记忆运用：{esc(plan.get('memory_applied') or '-')}
</div>"""
    return _section("本次决策", body, "目标方向与真实持仓的差由系统自动执行")


def _clash(plan: dict) -> str:
    return f"""
<table width="100%" cellpadding="0" cellspacing="0" style="border-collapse:collapse">
<tr>
  <td width="50%" valign="top" style="padding:6px 10px 6px 0;border-right:1px solid #f0f0f0">
    <div style="font-size:12px;color:{RED};font-weight:700;margin-bottom:4px">做多理由</div>
    <div style="font-size:13px;line-height:1.8">{esc(plan.get('bull_case') or '-')}</div>
  </td>
  <td width="50%" valign="top" style="padding:6px 0 6px 10px">
    <div style="font-size:12px;color:{GREEN};font-weight:700;margin-bottom:4px">做空理由</div>
    <div style="font-size:13px;line-height:1.8">{esc(plan.get('bear_case') or '-')}</div>
  </td>
</tr>
</table>"""


def _market_blocks(snap: dict) -> list[str]:
    q, t = snap["quote"], snap["tech"]
    lv, lvd = t["levels"], t["levels_daily"]
    tf_rows = "".join(
        "<tr>" + _td(name) + _td(t["tf"][name]["trend"]) + _td(str(t["tf"][name]["rsi"]), "right")
        + _td(str(t["tf"][name]["macd_hist"]), "right") + _td(str(t["tf"][name]["atr"]), "right")
        + _td(f'{t["tf"][name]["dist_ema20_pct"]:+.2f}%', "right")
        + _td(f'{t["tf"][name]["roc5"]:+.2f}%', "right") + "</tr>"
        for name in ("15m", "1h", "1d", "1w")
    )
    tech = f"""
<table width="100%" cellpadding="0" cellspacing="0" style="border-collapse:collapse">
<tr>{_th("周期")}{_th("趋势")}{_th("RSI", "right")}{_th("MACD柱", "right")}{_th("ATR", "right")}{_th("距EMA20", "right")}{_th("5期动量", "right")}</tr>
{tf_rows}
</table>
<div style="font-size:12px;color:{GREY};margin-top:8px;line-height:1.8">
60m 支撑 {', '.join(map(str, lv['supports']))} ｜ 阻力 {', '.join(map(str, lv['resistances']))}<br>
日线支撑 {', '.join(map(str, lvd['supports']))} ｜ 阻力 {', '.join(map(str, lvd['resistances']))}<br>
波动状态 {t['regime']} ｜ ATR 分位 {t['atr_percentile']} ｜ 20日区间位置 {t['range_pos_20']} ｜ 60日区间位置 {t['range_pos_60']}
</div>"""
    cross_rows = "".join(
        "<tr>" + _td(esc(name)) + _td(str(v["price"]), "right")
        + _td(f'<span style="color:{_pnl_color(v["chg_1d"])}">{v["chg_1d"]:+.2f}%</span>', "right")
        + _td("-" if v.get("chg_5d") is None else f'{v["chg_5d"]:+.2f}%', "right") + "</tr>"
        for name, v in (snap.get("cross") or {}).items()
    ) or "<tr>" + _td("跨资产数据暂不可用") + _td("") + _td("") + _td("") + "</tr>"
    cross = f"""
<table width="100%" cellpadding="0" cellspacing="0" style="border-collapse:collapse">
<tr>{_th("资产")}{_th("最新", "right")}{_th("日涨跌", "right")}{_th("5日", "right")}</tr>
{cross_rows}
</table>"""

    fl = snap.get("flows") or {}
    fr, oi, ls, fng = fl.get("funding") or {}, fl.get("oi") or {}, fl.get("longshort") or {}, fl.get("fng") or {}
    rows = []
    if fr:
        rate = fr.get("rate_pct") or 0
        rows.append("<tr>" + _td("资金费率") +
                    _td(f"{rate:+.4f}%", "right", _pnl_color(rate)) + _td("极端值对应拥挤风险") + "</tr>")
    if oi:
        chg = oi.get("chg_1d_pct")
        rows.append("<tr>" + _td("未平仓合约") +
                    _td(f'{oi.get("contracts") or 0:,.0f} {config.unit()}', "right") +
                    _td("-" if chg is None else f"{chg:+.2f}%", "right") + "</tr>")
    if ls:
        rows.append("<tr>" + _td("多空账户比") + _td(str(ls.get("ratio")), "right") +
                    _td(f'多 {ls.get("long_pct")}% / 空 {ls.get("short_pct")}%') + "</tr>")
    if fng:
        rows.append("<tr>" + _td("恐惧贪婪") +
                    _td(f'{fng.get("value")}（{esc(str(fng.get("label_cn") or ""))}）', "right") +
                    _td("-" if fng.get("chg") is None else f'{fng.get("chg"):+d}') + "</tr>")
    inst = ("<table width='100%' cellpadding='0' cellspacing='0' style='border-collapse:collapse'>"
            f"<tr>{_th('指标')}{_th('数值', 'right')}{_th('备注')}</tr>" + "".join(rows) + "</table>") \
        if rows else "<div style='font-size:13px;color:#6b7280'>数据暂不可用</div>"

    ev_rows = "".join(
        "<tr>" + _td(str(ev.get("date", ""))[5:]) + _td(str(ev.get("time", "")))
        + _td(esc(str(ev.get("region", "")))) + _td(esc(str(ev.get("title", ""))[:60]))
        + _td(esc(str(ev.get("forecast") or "-")))
        + _td("已过" if (ev.get("hours") is not None and ev["hours"] < 0)
              else (f'{ev["hours"]} 小时' if ev.get("hours") is not None else "-"))
        + "</tr>"
        for ev in (fl.get("events") or [])[:10]
    ) or "<tr>" + _td("未来 3 天暂无关键事件") + _td("") + _td("") + _td("") + _td("") + _td("") + "</tr>"
    events = f"""
<table width="100%" cellpadding="0" cellspacing="0" style="border-collapse:collapse">
<tr>{_th("日期")}{_th("时间")}{_th("地区")}{_th("事件")}{_th("预期")}{_th("倒计时")}</tr>
{ev_rows}
</table>"""

    nw = snap.get("news") or {}
    mirror = nw.get("mirror") or {}
    news_rows = "".join(
        "<tr>" + _td(esc((it.get("time") or "")[11:16] or "-"))
        + _td(esc(it.get("src") or "")) + _td(esc(it["text"][:110])) + "</tr>"
        for it in (nw.get("items") or [])[:12]
    ) or "<tr>" + _td("暂无可用新闻") + _td("") + _td("") + "</tr>"
    mirror_line = ("国内 " + ("、".join(mirror.get("国内") or []) or "失效")
                   + " ｜ 国外 " + ("、".join(mirror.get("国外") or []) or "失效"))
    news_block = (f'<div style="font-size:12px;color:{GREY};margin-bottom:6px">镜像：{esc(mirror_line)}</div>'
                  '<table width="100%" cellpadding="0" cellspacing="0" style="border-collapse:collapse">'
                  f'<tr>{_th("时间")}{_th("来源")}{_th("快讯")}</tr>{news_rows}</table>')

    return [
        _section("技术面", tech),
        _section("跨资产", cross),
        _section("合约与情绪", inst),
        _section("未来事件", events),
        _section("消息面", news_block),
    ]


def _trades_table(rows: list[dict], limit: int = 8) -> str:
    trs = []
    for r in rows[-limit:][::-1]:
        pnl = r.get("pnl_usdt")
        trs.append(
            "<tr>" + _td(str(r.get("closed_at", ""))[5:16])
            + _td(SIDE_CN.get(r.get("side"), r.get("side") or "-"))
            + _td(f'{r.get("entry")} → {r.get("exit")}')
            + _td(f'{r.get("qty")}', "right")
            + _td(f'<span style="color:{_pnl_color(pnl)}">{pnl:+.2f}</span>', "right")
            + _td(esc(str(r.get("close_reason") or "")[:30])) + "</tr>"
        )
    if not trs:
        trs.append("<tr>" + _td("暂无已平仓交易") + _td("") + _td("") + _td("") + _td("") + _td("") + "</tr>")
    table = (f'<table width="100%" cellpadding="0" cellspacing="0" style="border-collapse:collapse">'
             f'<tr>{_th("平仓时间")}{_th("方向")}{_th("开→平")}{_th("数量", "right")}'
             f'{_th("盈亏(USDT)", "right")}{_th("平仓原因")}</tr>' + "".join(trs) + "</table>")
    return table


def render_hourly(snap: dict, plan: dict, exec_result: dict, position: dict,
                  local: dict | None, account: dict, stats: dict,
                  sync_events: list[dict] | None = None, cfg: dict | None = None) -> str:
    cfg = cfg or config.load()
    runtime = runtime_block(cfg)
    q = snap["quote"]
    day = snap.get("day") or {}
    header = f"""
<div style="font-size:12px;color:{GREY};letter-spacing:2px">AI AUTO TRADING · {config.symbol()} PERPETUAL</div>
<div style="font-size:24px;font-weight:800;color:{DARK};margin:6px 0 4px 0">AI 自动交易 · {snap['today']}</div>
<div style="font-size:12px;color:{GREY}">运行 {snap['generated_at']} ｜ 现价 {q['price']} ｜
24h振幅 {round((q['high'] - q['low']) / max(1e-9, q['prev_close']) * 100, 2)}% ｜
数据源 {esc(str(q.get('source') or '-'))} ｜ 决策源 {esc(str(plan.get('source') or '-'))}</div>"""

    # 激进模式 AI 不输出 macro_summary，用当天宏观简报兜底，邮件里也能看到
    macro_text = plan.get("macro_summary") or (snap.get("macro") or {}).get("summary") or "-"
    cross_text = plan.get("cross_asset_summary") or "-"
    drivers = plan.get("drivers") or []
    drivers_html = ("<div style='font-size:13px;line-height:1.9'>"
                    + ("".join(f"· {esc(str(x))}<br>" for x in drivers) if drivers else "-")
                    + "</div>")
    scenarios = plan.get("scenarios") or []
    sc_rows = "".join(
        "<tr>" + _td(esc(str(s.get("name", "")))) + _td(f'{s.get("prob", "-")}%', "right")
        + _td(f'{s.get("target", "-")}', "right") + "</tr>" for s in scenarios
    ) or "<tr>" + _td("无") + _td("") + _td("") + "</tr>"
    sc_table = (f'<table width="100%" cellpadding="0" cellspacing="0" style="border-collapse:collapse">'
                f'<tr>{_th("情景")}{_th("概率", "right")}{_th("目标价", "right")}</tr>{sc_rows}</table>')

    sync_html = ""
    if sync_events:
        lines = "".join(f"· {esc(str(e.get('detail') or e.get('reason') or e.get('type')))}<br>"
                        for e in sync_events[:6])
        sync_html = _section("对账事件", f'<div style="font-size:13px;line-height:1.8">{lines}</div>')

    rev = snap.get("review") or {}
    review_html = ""
    if rev and not rev.get("error"):
        review_html = _section(
            "本笔复盘 · 自动迭代",
            f'<div style="font-size:13px;line-height:1.8">'
            f'累计 {rev.get("trades", 0)} 笔｜胜率 {rev.get("win_rate")}%｜净盈亏 {rev.get("pnl_usdt")} USDT<br>'
            f'下一步：{esc(str(rev.get("tweak") or ""))}<br>'
            f'复盘来源：{esc(str(rev.get("source") or "rule"))}</div>')

    market = "".join(_market_blocks(snap))
    body = f"""
<div style="background:#f9fafb;padding:24px 0;font-family:-apple-system,BlinkMacSystemFont,'Segoe UI','PingFang SC','Microsoft YaHei',sans-serif">
<table width="100%" cellpadding="0" cellspacing="0" style="max-width:780px;margin:0 auto;background:#ffffff;padding:24px 26px;border-radius:10px">
<tr><td>{header}</td></tr>
<tr><td>{runtime}</td></tr>
<tr><td>{_exec_card(exec_result, plan, position, local)}</td></tr>
<tr><td>{_account_block(account, day, stats)}</td></tr>
<tr><td>{_position_block(position, local)}</td></tr>
<tr><td>{_decision_block(plan)}</td></tr>
<tr><td>{_section("决策依据", f'<div style="font-size:13px;line-height:1.8;margin-bottom:10px">{esc(plan.get("reason") or "-")}</div>{_clash(plan)}')}</td></tr>
<tr><td>{_section("驱动因子", drivers_html)}</td></tr>
<tr><td>{_section("情景分析", sc_table)}</td></tr>
<tr><td>{_section("宏观与跨资产", f'<div style="font-size:13px;line-height:1.8">{esc(macro_text)} {esc(cross_text)}</div>')}</td></tr>
<tr><td>{sync_html}</td></tr>
<tr><td>{review_html}</td></tr>
{market}
<tr><td>{_section("最近交易", _trades_table(snap.get("recent_trades") or []),
                  f"近7天 {stats.get('trades', 0)} 笔 ｜ 胜率 {stats.get('win_rate')}% ｜ 净盈亏 {stats.get('pnl_usdt')} USDT ｜ 最大回撤 {stats.get('max_drawdown_pct')}%")}</td></tr>
<tr><td>{_section("风险与失效条件", f'<div style="font-size:13px;line-height:1.8">风险：{esc(plan.get("risk") or "-")}<br>失效：{esc(plan.get("invalidation") or "-")}</div>')}</td></tr>
<tr><td style="padding-top:8px;border-top:1px solid #e5e7eb;font-size:11px;color:{GREY};line-height:1.7">
本邮件由程序自动生成并已在交易所执行对应操作。行情为多源镜像；合约交易使用杠杆，风险极高。
止损/止盈为交易所侧条件单，价格不保证成交（尤其跳空/极端行情）。
</td></tr>
</table>
</div>"""
    return (f'<!doctype html><html lang="zh-CN"><head><meta charset="utf-8">'
            f'<meta name="viewport" content="width=device-width,initial-scale=1">'
            f'<title>AI 自动交易 {snap["today"]}</title></head>'
            f'<body style="margin:0;padding:0;background:#f9fafb">{body}</body></html>')


# ---------------------------------------------------------------- 周报

def _equity_svg(series: list[dict]) -> str:
    vals = [float(e["equity"]) for e in series if e.get("equity")]
    if len(vals) < 2:
        return ""
    w, h = 680, 140
    lo, hi = min(vals), max(vals)
    span = (hi - lo) or 1
    pts = []
    for i, v in enumerate(vals):
        x = 10 + i * (w - 20) / (len(vals) - 1)
        y = h - 15 - (v - lo) / span * (h - 30)
        pts.append(f"{x:.1f},{y:.1f}")
    color = RED if vals[-1] >= vals[0] else GREEN
    return (f'<svg viewBox="0 0 {w} {h}" width="100%" style="max-width:{w}px;height:auto">'
            f'<rect x="0" y="0" width="{w}" height="{h}" fill="#f9fafb"/>'
            f'<polyline fill="none" stroke="{color}" stroke-width="2" points="{" ".join(pts)}"/>'
            f'<text x="10" y="14" font-size="11" fill="#6b7280">'
            f'{vals[0]:,.2f} → {vals[-1]:,.2f} USDT</text></svg>')


def render_weekly(week: str, days: int, stats: dict, trades: list[dict],
                  equity: list[dict], consolidation: dict, cfg: dict | None = None) -> str:
    cfg = cfg or config.load()
    runtime = runtime_block(cfg)
    wr = stats.get("win_rate")
    pnl = stats.get("pnl_usdt")
    head = f"""
<div style="font-size:12px;color:{GREY};letter-spacing:2px">WEEKLY PERFORMANCE &amp; MEMORY</div>
<div style="font-size:24px;font-weight:800;color:{DARK};margin:6px 0 4px 0">AI 自动交易周报 · {week}</div>
<div style="font-size:12px;color:{GREY}">统计窗口 近 {days} 天 ｜ 生成 {consolidation.get('generated_at', '')}</div>"""

    stats_html = f"""
<table width="100%" cellpadding="0" cellspacing="0" style="border-collapse:collapse">
<tr>
  <td style="padding:8px 0;font-size:13px">交易 <b>{stats.get('trades', 0)}</b> 笔</td>
  <td style="padding:8px 0;font-size:13px">胜率 <b>{'-' if wr is None else str(wr) + '%'}</b></td>
  <td style="padding:8px 0;font-size:13px">净盈亏 <b style="color:{_pnl_color(pnl)}">{pnl if pnl is not None else '-'} USDT</b></td>
  <td style="padding:8px 0;font-size:13px">利润因子 <b>{stats.get('profit_factor') if stats.get('profit_factor') is not None else '-'}</b></td>
</tr>
<tr>
  <td style="padding:8px 0;font-size:13px">平均单笔 <b>{stats.get('avg_usdt')}</b></td>
  <td style="padding:8px 0;font-size:13px">最佳/最差 <b>{stats.get('best')} / {stats.get('worst')}</b></td>
  <td style="padding:8px 0;font-size:13px">最大回撤 <b>{stats.get('max_drawdown_pct')}%</b></td>
  <td style="padding:8px 0;font-size:13px">多/空 <b>{stats.get('longs', 0)}/{stats.get('shorts', 0)}</b></td>
</tr>
<tr>
  <td style="padding:8px 0;font-size:13px">期初权益 <b>{stats.get('equity_start')}</b></td>
  <td style="padding:8px 0;font-size:13px">期末权益 <b>{stats.get('equity_end')}</b></td>
  <td style="padding:8px 0;font-size:13px">平均持有 <b>{stats.get('avg_hold_h')}h</b></td>
  <td style="padding:8px 0;font-size:13px">来源 <b>{esc(str(consolidation.get('source') or '-'))}</b></td>
</tr>
</table>
<div style="margin-top:12px">{_equity_svg(equity)}</div>"""

    mem = consolidation or {}
    lessons = "".join(f"· {esc(str(x))}<br>" for x in (mem.get("lessons") or [])) or "- 无"
    principles = "".join(f"· {esc(str(x))}<br>" for x in (mem.get("principles") or [])) or "- 保持现有原则"
    patterns = "".join(
        f"· <b>{esc(str(p.get('name') or ''))}</b>：{esc(str(p.get('rule') or ''))}"
        f"（{esc(str(p.get('evidence') or '无样本'))}）<br>"
        for p in (mem.get("patterns") or []) if isinstance(p, dict)
    ) or "- 无新增模式"
    summary = esc(str(mem.get("summary") or mem.get("week_summary") or ""))

    body = f"""
<div style="background:#f9fafb;padding:24px 0;font-family:-apple-system,BlinkMacSystemFont,'Segoe UI','PingFang SC','Microsoft YaHei',sans-serif">
<table width="100%" cellpadding="0" cellspacing="0" style="max-width:780px;margin:0 auto;background:#ffffff;padding:24px 26px;border-radius:10px">
<tr><td>{head}</td></tr>
<tr><td>{runtime}</td></tr>
<tr><td>{_section("七天表现", stats_html, "所有数字来自交易所真实成交与权益快照")}</td></tr>
<tr><td>{_section("逐笔明细", _trades_table(trades, 40))}</td></tr>
<tr><td>{_section("本周总结", f'<div style="font-size:13px;line-height:1.8">{summary or "-"}</div>')}</td></tr>
<tr><td>{_section("L1 本周教训", f'<div style="font-size:13px;line-height:1.9">{lessons}</div>')}</td></tr>
<tr><td>{_section("L2 模式更新", f'<div style="font-size:13px;line-height:1.9">{patterns}</div>')}</td></tr>
<tr><td>{_section("L3 原则", f'<div style="font-size:13px;line-height:1.9">{principles}</div>')}</td></tr>
<tr><td style="padding-top:8px;border-top:1px solid #e5e7eb;font-size:11px;color:{GREY};line-height:1.7">
周报由真实交易记录自动汇总，记忆归并结果已写入 memory/ 目录，下一小时决策将直接应用。
历史表现不代表未来收益。杠杆交易风险极高。
</td></tr>
</table>
</div>"""
    return (f'<!doctype html><html lang="zh-CN"><head><meta charset="utf-8">'
            f'<meta name="viewport" content="width=device-width,initial-scale=1">'
            f'<title>AI 自动交易周报 {week}</title></head>'
            f'<body style="margin:0;padding:0;background:#f9fafb">{body}</body></html>')


# ---------------------------------------------------------------- 错误

def render_error(cfg: dict, error: str, tb: str) -> str:
    runtime = runtime_block(cfg)
    body = f"""
<div style="background:#f9fafb;padding:24px;font-family:-apple-system,'PingFang SC','Microsoft YaHei',sans-serif">
<table width="100%" cellpadding="0" cellspacing="0" style="max-width:780px;margin:0 auto;background:#fff;padding:24px;border-radius:10px">
<tr><td>
<div style="font-size:24px;font-weight:800;color:#b91c1c">AI 自动交易运行失败</div>
<div style="font-size:13px;color:#374151;margin:10px 0">{esc(error)}</div>
{runtime}
<pre style="font-size:11px;color:#4b5563;white-space:pre-wrap;background:#f3f4f6;padding:12px;border-radius:6px">{esc(tb[-4000:])}</pre>
<div style="font-size:12px;color:#6b7280">本次未执行任何新指令；已有持仓的交易所侧保护单不受影响。</div>
</td></tr>
</table>
</div>"""
    return (f'<!doctype html><html lang="zh-CN"><head><meta charset="utf-8">'
            f'<title>AI 自动交易运行失败</title></head>'
            f'<body style="margin:0;padding:0;background:#f9fafb">{body}</body></html>')


def render_trade(cfg, snap, plan, exec_result, position, account, day, ctx, review=None) -> str:
    """Compatibility wrapper for engine.run()."""
    local = None
    stats = {}
    try:
        stats = {"day": day, "review": review, "ctx_keys": list((ctx or {}).keys())}
    except Exception:
        stats = {}
    return render_hourly(snap, plan, exec_result, position, local, account, stats, sync_events=None, cfg=cfg)
