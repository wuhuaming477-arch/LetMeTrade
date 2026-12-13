# -*- coding: utf-8 -*-
"""比特币指令邮件模板：每日指令 + 复盘统计，全部内联样式，兼容邮箱。"""

from __future__ import annotations

from html import escape as esc

RED = "#c62828"
GREEN = "#2e7d32"
GREY = "#6b7280"
DARK = "#111827"

ACTION_STYLE = {
    "LONG": ("做多", RED),
    "SHORT": ("做空", GREEN),
    "FLAT": ("今日空仓", GREY),
}


def _money(v) -> str:
    return "-" if v is None else f"{float(v):,.2f}"


def _th(text: str, align: str = "left") -> str:
    return (f'<th align="{align}" style="padding:8px 10px;background:#f3f4f6;border-bottom:1px solid #e5e7eb;'
            f'font-size:12px;color:#374151;font-weight:600;white-space:nowrap">{text}</th>')


def _td(text: str, align: str = "left", color: str = DARK, bold: bool = False) -> str:
    return (f'<td align="{align}" style="padding:8px 10px;border-bottom:1px solid #f0f0f0;'
            f'font-size:13px;color:{color};font-weight:{600 if bold else 400}">{text}</td>')


def _section(title: str, body: str, sub: str = "") -> str:
    subline = f'<div style="font-size:12px;color:{GREY};margin-top:2px">{esc(sub)}</div>' if sub else ""
    return f"""
<table width="100%" cellpadding="0" cellspacing="0" style="margin:0 0 18px 0;border:1px solid #e5e7eb;border-radius:8px;border-collapse:separate">
  <tr><td style="padding:14px 18px 6px 18px">
    <div style="font-size:15px;font-weight:700;color:{DARK}">{esc(title)}</div>{subline}
  </td></tr>
  <tr><td style="padding:6px 18px 16px 18px">{body}</td></tr>
</table>"""


def _card(p: dict) -> str:
    label, color = ACTION_STYLE[p["action"]]
    if p["action"] == "FLAT":
        head = f'<div style="font-size:32px;font-weight:800;color:{color};letter-spacing:2px">空仓 · 今日不交易</div>'
        body = f'<div style="font-size:14px;color:#374151;margin-top:10px">{esc(p.get("reason") or "无优势信号")}</div>'
    else:
        head = (f'<div style="font-size:32px;font-weight:800;color:{color};letter-spacing:2px">'
                f'{label} BTCUSDT · {p["leverage"]}x</div>')
        body = f"""
<table width="100%" cellpadding="0" cellspacing="0" style="margin-top:10px">
<tr>
  <td style="padding:6px 0;font-size:13px">入场区 <b style="color:{color}">{p['entry_low']} - {p['entry_high']}</b></td>
  <td style="padding:6px 0;font-size:13px">止损 <b style="color:{GREEN}">{p['stop']}</b></td>
  <td style="padding:6px 0;font-size:13px">止盈 <b style="color:{RED}">{p['tp']}</b></td>
</tr>
<tr>
  <td style="padding:6px 0;font-size:13px">杠杆 <b>{p['leverage']}x</b></td>
  <td style="padding:6px 0;font-size:13px">保证金占用 <b>{p['margin_pct']}%</b></td>
  <td style="padding:6px 0;font-size:13px">盈亏比 <b>{p['rr']}</b></td>
</tr>
</table>
<div style="font-size:12px;color:{GREY};margin-top:8px">
挂单方式：入场区内限价单，未成交则当日不交易；触及止损或止盈即离场，不留隔夜。
保证金占用按账户 0.5% 风险预算反推，仅代表仓位比例，不涉及本金。
{f"预计持仓 {p.get('hold_hours')} 小时内｜" if p.get("hold_hours") else "预计持仓 未给出｜"}波动状态 {esc(p.get("regime") or "-")}
</div>"""
    return f"""
<table width="100%" cellpadding="0" cellspacing="0" style="margin:0 0 18px 0;border:2px solid {color};border-radius:10px">
  <tr><td style="padding:18px 22px;background:#ffffff">
    <div style="font-size:11px;color:{GREY};letter-spacing:3px;margin-bottom:6px">TODAY'S ONLY TRADE</div>
    {head}{body}
  </td></tr>
</table>"""


def _settled(rows: list[dict]) -> str:
    if not rows:
        return ""
    trs = []
    for r in rows:
        status = {
            "won": '<span style="color:#c62828;font-weight:600">止盈</span>',
            "lost": '<span style="color:#2e7d32;font-weight:600">止损</span>',
            "no_entry": '<span style="color:#6b7280;font-weight:600">未成交</span>',
        }.get(r.get("status"), r.get("status", ""))
        pnl = r.get("pnl_pct")
        pnl_txt = "-" if pnl is None else f'<span style="color:{RED if pnl > 0 else GREEN}">{pnl:+.2f}%</span>'
        trs.append(
            "<tr>" + _td(str(r.get("date", ""))) + _td(ACTION_STYLE.get(r.get("action"), ("-", GREY))[0])
            + _td(f'{r.get("entry_low", "-")}~{r.get("entry_high", "-")}')
            + _td(f'{r.get("leverage", "-")}x') + _td(status) + _td(pnl_txt, "right") + "</tr>"
        )
    table = f"""
<table width="100%" cellpadding="0" cellspacing="0" style="border-collapse:collapse">
<tr>{_th("日期")}{_th("方向")}{_th("入场区")}{_th("杠杆")}{_th("结果")}{_th("盈亏(含杠杆)", "right")}</tr>
{''.join(trs)}
</table>"""
    return _section("上一笔复盘", table)


def _intraday(rows: list[dict], cur_price: float) -> str:
    """今日逐小时指令时间线，体现同一交易日内是否连贯。"""
    if not rows:
        return ""
    trs = []
    for r in rows:
        name, color = ACTION_STYLE.get(r.get("action"), ("-", GREY))
        px = r.get("price_at_issue")
        delta = f"{(cur_price / float(px) - 1) * 100:+.2f}%" if px else "-"
        rng = (f'{r.get("entry_low")}~{r.get("entry_high")}'
               if r.get("entry_low") is not None else "-")
        trs.append(
            "<tr>" + _td(str(r.get("ts") or "-")) + _td(f'<b style="color:{color}">{name}</b>')
            + _td(rng) + _td(f'{r.get("stop") if r.get("stop") is not None else "-"}')
            + _td(str(px) if px is not None else "-", "right")
            + _td(f'<span style="color:{RED if delta.startswith("+") else GREEN}">{delta}</span>', "right")
            + "</tr>"
        )
    table = f"""
<table width="100%" cellpadding="0" cellspacing="0" style="border-collapse:collapse">
<tr>{_th("时间")}{_th("方向")}{_th("入场区")}{_th("止损")}{_th("发出价", "right")}{_th("至今涨跌", "right")}</tr>
{''.join(trs)}
</table>"""
    return _section("今日指令时间线", table, "同一天的每一次决策都基于前面的决策，方向若仍有效应延续")


def render_daily(snap: dict, p: dict) -> str:
    q, t = snap["quote"], snap["tech"]
    macro = p.get("macro_summary") or "-"
    cross_txt = p.get("cross_asset_summary") or "-"
    nws = p.get("news_summary") or "-"
    tech_txt = p.get("technical_summary") or "-"
    pos_txt = p.get("positioning_summary") or "-"
    inst_txt = p.get("institutional_summary") or "-"
    risk = p.get("risk") or "-"
    inval = p.get("invalidation") or "-"
    bull = p.get("bull_case") or "-"
    bear = p.get("bear_case") or "-"
    hold = p.get("hold_hours")

    drivers = p.get("drivers") or []
    drivers_html = "<div style='font-size:13px;line-height:1.9'>" + (
        "".join(f"· {esc(str(x))}<br>" for x in drivers) if drivers else "-"
    ) + "</div>"

    scenarios = p.get("scenarios") or []
    sc_rows = "".join(
        "<tr>" + _td(esc(str(s.get("name", "")))) + _td(f'{s.get("prob", "-")}%', "right")
        + _td(f'{s.get("target", "-")}', "right") + "</tr>"
        for s in scenarios
    ) or "<tr>" + _td("无") + _td("") + _td("") + "</tr>"

    tf_rows = "".join(
        "<tr>" + _td(name) + _td(t["tf"][name]["trend"]) + _td(str(t["tf"][name]["rsi"]), "right")
        + _td(str(t["tf"][name]["macd_hist"]), "right") + _td(str(t["tf"][name]["atr"]), "right")
        + _td(f'{t["tf"][name]["dist_ema20_pct"]:+.2f}%', "right")
        + _td(f'{t["tf"][name]["roc5"]:+.2f}%', "right") + "</tr>"
        for name in ("15m", "1h", "1d", "1w")
    )

    cross_rows = "".join(
        "<tr>" + _td(esc(name)) + _td(f'{v["price"]}', "right")
        + _td(f'<span style="color:{RED if (v["chg_1d"] or 0) > 0 else GREEN}">{v["chg_1d"]:+.2f}%</span>', "right")
        + _td("-" if v.get("chg_5d") is None else f'{v["chg_5d"]:+.2f}%', "right") + "</tr>"
        for name, v in (snap.get("cross") or {}).items()
    ) or "<tr>" + _td("跨资产数据暂不可用") + _td("") + _td("") + _td("") + "</tr>"

    nw = snap.get("news") or {}
    mirror = nw.get("mirror") or {}
    cn_alive = "、".join(mirror.get("国内") or []) or "全部失效"
    us_alive = "、".join(mirror.get("国外") or []) or "全部失效"
    mirror_line = (f"镜像状态：国内 {esc(cn_alive)} ｜ 国外 {esc(us_alive)}"
                   + (f" ｜ 回退缓存" if nw.get("stale") else ""))
    news_rows = "".join(
        "<tr>" + _td(esc((it.get("time") or "")[11:16] or "-"))
        + _td(esc(it.get("src") or "")) + _td(esc(it["text"][:110])) + "</tr>"
        for it in (nw.get("items") or [])[:14]
    ) or "<tr>" + _td("暂无可用新闻") + _td("") + _td("") + "</tr>"

    lv, lvd = t["levels"], t["levels_daily"]
    tech_tbl = f"""
<table width="100%" cellpadding="0" cellspacing="0" style="border-collapse:collapse">
<tr>{_th("周期")}{_th("趋势")}{_th("RSI", "right")}{_th("MACD柱", "right")}{_th("ATR", "right")}{_th("距EMA20", "right")}{_th("5期动量", "right")}</tr>
{tf_rows}
</table>
<table width="100%" cellpadding="0" cellspacing="0" style="margin-top:8px;font-size:12px;color:{GREY};line-height:1.8">
<tr><td>60m 支撑 {', '.join(map(str, lv['supports']))} ｜ 阻力 {', '.join(map(str, lv['resistances']))}</td></tr>
<tr><td>日线支撑 {', '.join(map(str, lvd['supports']))} ｜ 阻力 {', '.join(map(str, lvd['resistances']))}</td></tr>
<tr><td>波动状态 {t['regime']} ｜ ATR 分位 {t['atr_percentile']} ｜ 20日区间位置 {t['range_pos_20']} ｜ 60日区间位置 {t['range_pos_60']}</td></tr>
</table>"""

    dm = (snap.get("flows") or {}).get("dominance") or {}
    cross_tbl = f"""
<table width="100%" cellpadding="0" cellspacing="0" style="border-collapse:collapse">
<tr>{_th("资产")}{_th("最新", "right")}{_th("日涨跌", "right")}{_th("5日", "right")}</tr>
{cross_rows}
</table>
<div style="font-size:12px;color:{GREY};margin-top:6px">BTC 市值占比 {dm.get('btc_dominance', '-')}% ｜ 全市场市值 {dm.get('total_mcap_bn', '-')} 十亿美元</div>"""

    fl = snap.get("flows") or {}
    fr, oi, ls, fng = fl.get("funding") or {}, fl.get("oi") or {}, fl.get("longshort") or {}, fl.get("fng") or {}

    inst_rows = []
    if fr:
        rate = fr.get("rate_pct") or 0
        inst_rows.append(
            "<tr>" + _td("永续资金费率") + _td(f"{rate:+.4f}%", "right", RED if rate > 0 else GREEN)
            + _td(esc(str(fr.get("src") or ""))) + "</tr>"
        )
    if oi:
        chg = oi.get("chg_1d_pct")
        inst_rows.append(
            "<tr>" + _td("未平仓合约") + _td(f'{oi.get("contracts") or 0:,.0f} BTC', "right")
            + _td("-" if chg is None else f"{chg:+.2f}%", "right", RED if (chg or 0) > 0 else GREEN)
            + "</tr>"
        )
    if ls:
        inst_rows.append(
            "<tr>" + _td("多空账户比") + _td(str(ls.get("ratio")), "right")
            + _td(f'多 {ls.get("long_pct")}% / 空 {ls.get("short_pct")}%') + "</tr>"
        )
    if fng:
        v = fng.get("value") or 0
        inst_rows.append(
            "<tr>" + _td("恐惧贪婪指数") + _td(f'{v}（{esc(str(fng.get("label_cn") or ""))}）', "right",
                                              RED if v >= 55 else GREEN)
            + _td("-" if fng.get("chg") is None else f'{fng.get("chg"):+d}') + "</tr>"
        )
    if dm:
        inst_rows.append(
            "<tr>" + _td("BTC 市值占比") + _td(f'{dm.get("btc_dominance")}%', "right") + _td("CoinGecko") + "</tr>"
        )
    inst_tbl = ("<table width='100%' cellpadding='0' cellspacing='0' style='border-collapse:collapse'>"
                f"<tr>{_th('指标')}{_th('数值', 'right')}{_th('备注/变化', 'right')}</tr>"
                + "".join(inst_rows) + "</table>") if inst_rows else \
               "<div style='font-size:13px;color:#6b7280'>数据暂不可用</div>"

    ev_rows = "".join(
        "<tr>" + _td(str(ev.get("date", ""))[5:]) + _td(str(ev.get("time", "")))
        + _td(esc(str(ev.get("region", "")))) + _td(esc(str(ev.get("title", ""))[:60]))
        + _td(esc(str(ev.get("forecast") or "-")))
        + _td("已过" if (ev.get("hours") is not None and ev["hours"] < 0)
              else (f'{ev["hours"]} 小时' if ev.get("hours") is not None else "-"))
        + "</tr>"
        for ev in (fl.get("events") or [])[:10]
    ) or "<tr>" + _td("未来 3 天暂无关键事件") + _td("") + _td("") + _td("") + _td("") + _td("") + "</tr>"

    ev_tbl = f"""
<table width="100%" cellpadding="0" cellspacing="0" style="border-collapse:collapse">
<tr>{_th("日期")}{_th("时间")}{_th("地区")}{_th("事件")}{_th("预期")}{_th("倒计时")}</tr>
{ev_rows}
</table>"""

    header = f"""
<div style="font-size:12px;color:{GREY};letter-spacing:2px">BTCUSDT DAILY DISCIPLINE</div>
<div style="font-size:24px;font-weight:800;color:{DARK};margin:6px 0 4px 0">比特币日内指令 · {snap['today']}</div>
<div style="font-size:12px;color:{GREY}">生成 {snap['generated_at']} ｜ 现价 {q['price']} ｜ 24h振幅 {round((q['high']-q['low'])/max(1e-9,q['prev_close'])*100,2)}% ｜ 来源 {esc(p.get('source') or '-')}</div>"""

    clash = f"""
<table width="100%" cellpadding="0" cellspacing="0" style="border-collapse:collapse">
<tr>
  <td width="50%" valign="top" style="padding:6px 10px 6px 0;border-right:1px solid #f0f0f0">
    <div style="font-size:12px;color:{RED};font-weight:700;margin-bottom:4px">做多理由</div>
    <div style="font-size:13px;line-height:1.8">{esc(bull)}</div>
  </td>
  <td width="50%" valign="top" style="padding:6px 0 6px 10px">
    <div style="font-size:12px;color:{GREEN};font-weight:700;margin-bottom:4px">做空理由</div>
    <div style="font-size:13px;line-height:1.8">{esc(bear)}</div>
  </td>
</tr>
</table>"""

    body = f"""
<div style="background:#f9fafb;padding:24px 0;font-family:-apple-system,BlinkMacSystemFont,'Segoe UI','PingFang SC','Microsoft YaHei',sans-serif">
<table width="100%" cellpadding="0" cellspacing="0" style="max-width:760px;margin:0 auto;background:#ffffff;padding:24px 26px;border-radius:10px">
<tr><td>{header}</td></tr>
<tr><td>{_card(p)}</td></tr>
<tr><td>{_section("决策依据", f'<div style="font-size:13px;line-height:1.8;margin-bottom:10px">{esc(p.get("reason") or "-")}</div>{clash}')}</td></tr>
<tr><td>{_section("驱动因子", drivers_html)}</td></tr>
<tr><td>{_section("情景分析", f'<table width="100%" cellpadding="0" cellspacing="0" style="border-collapse:collapse"><tr>{_th("情景")}{_th("概率", "right")}{_th("目标价", "right")}</tr>{sc_rows}</table>')}</td></tr>
<tr><td>{_section("宏观环境", f'<div style="font-size:13px;line-height:1.8">{esc(macro)}</div>')}</td></tr>
<tr><td>{_section("跨资产联动", f'<div style="font-size:13px;line-height:1.8;margin-bottom:8px">{esc(cross_txt)}</div>{cross_tbl}')}</td></tr>
<tr><td>{_section("合约与资金情绪", f'<div style="font-size:13px;line-height:1.8;margin-bottom:8px">{esc(inst_txt)}</div>{inst_tbl}')}</td></tr>
<tr><td>{_section("未来事件", f'<div style="font-size:13px;line-height:1.8;margin-bottom:8px">{esc(p.get("event_risk") or "-")}</div>{ev_tbl}')}</td></tr>
<tr><td>{_section("技术面", f'<div style="font-size:13px;line-height:1.8;margin-bottom:8px">{esc(tech_txt)}</div>{tech_tbl}')}</td></tr>
<tr><td>{_section("持仓与情绪", f'<div style="font-size:13px;line-height:1.8">{esc(pos_txt)}<br><span style="color:{GREY}">基差 {q["basis"]:+.2f} ｜ 波动状态 {esc(t["regime"])} ｜ 预计持仓 {hold if hold else "-"} 小时</span></div>')}</td></tr>
<tr><td>{_section("消息面", f'<div style="font-size:12px;color:{GREY};margin-bottom:6px">{mirror_line}</div><div style="font-size:13px;line-height:1.8;margin-bottom:8px">{esc(nws)}</div><table width="100%" cellpadding="0" cellspacing="0" style="border-collapse:collapse"><tr>{_th("时间")}{_th("来源")}{_th("快讯")}</tr>{news_rows}</table>')}</td></tr>
<tr><td>{_settled(snap.get("settled") or [])}</td></tr>
<tr><td>{_intraday(snap.get("intraday") or [], q["price"])}</td></tr>
<tr><td>{_section("风险与失效条件", f'<div style="font-size:13px;line-height:1.8">风险：{esc(risk)}<br>失效：{esc(inval)}</div>')}</td></tr>
<tr><td style="padding-top:8px;border-top:1px solid #e5e7eb;font-size:11px;color:{GREY};line-height:1.7">
行情与K线来自币安 / OKX / 火币 / Coinbase / Yahoo 多源镜像，按基差（{q['basis']:+.2f}）平移至现价口径；
消息面为国内（同花顺/新浪/东财/OKX）与国外（Cointelegraph/Decrypt/TheBlock/CoinDesk/币安）多源镜像。
本邮件由程序按固定规则生成，仅作纪律执行参考，不构成投资建议。杠杆交易风险极高，止损价不保证成交。
</td></tr>
</table>
</div>"""
    return f"""<!doctype html><html lang="zh-CN"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1"><title>比特币指令 {snap['today']}</title></head>
<body style="margin:0;padding:0;background:#f9fafb">{body}</body></html>"""


def _stat_block(title: str, s: dict, days: int) -> str:
    wr = s.get("win_rate")
    wr_color = RED if (wr or 0) >= 50 else GREEN
    body = f"""
<table width="100%" cellpadding="0" cellspacing="0" style="border-collapse:collapse">
<tr>
  <td style="padding:8px 0;font-size:13px">指令 <b>{s['issued']}</b> 天</td>
  <td style="padding:8px 0;font-size:13px">成交 <b>{s['traded']}</b> 笔</td>
  <td style="padding:8px 0;font-size:13px">止盈 <b style="color:{RED}">{s['won']}</b></td>
  <td style="padding:8px 0;font-size:13px">止损 <b style="color:{GREEN}">{s['lost']}</b></td>
  <td style="padding:8px 0;font-size:13px">未成交 <b>{s['no_entry']}</b></td>
</tr>
<tr>
  <td style="padding:8px 0;font-size:13px">胜率 <b style="color:{wr_color}">{'-' if wr is None else str(wr) + '%'}</b></td>
  <td style="padding:8px 0;font-size:13px">平均单笔 <b>{'-' if s['avg_pnl_pct'] is None else f"{s['avg_pnl_pct']:+.2f}%"}</b></td>
  <td style="padding:8px 0;font-size:13px">累计 <b>{'-' if s['total_pnl_pct'] is None else f"{s['total_pnl_pct']:+.2f}%"}</b></td>
  <td style="padding:8px 0;font-size:13px">最佳/最差 <b>{'-' if s['best'] is None else f"{s['best']:+.2f}% / {s['worst']:+.2f}%"}</b></td>
  <td style="padding:8px 0;font-size:13px">多/空 <b>{s['longs']}/{s['shorts']}</b></td>
</tr>
</table>"""
    return _section(f"{title}胜率（近 {days} 天）", body)


def render_review(windows: list[dict], coverage: int) -> str:
    blocks = "".join(_stat_block(w["label"], w["stats"], w["days"]) for w in windows)
    if not blocks:
        blocks = _section("样本不足", '<div style="font-size:13px;color:#374151">尚无已完成结算的指令</div>')
    note = ("统计口径：只统计已结算（止盈/止损）的指令，未成交不计入胜率；"
            "盈亏按实际杠杆计算。"
            f"当前账本覆盖 {coverage} 天。不足 30 天不显示月度、不足 365 天不显示年度。")
    body = f"""
<div style="background:#f9fafb;padding:24px 0;font-family:-apple-system,BlinkMacSystemFont,'Segoe UI','PingFang SC','Microsoft YaHei',sans-serif">
<table width="100%" cellpadding="0" cellspacing="0" style="max-width:760px;margin:0 auto;background:#ffffff;padding:24px 26px;border-radius:10px">
<tr><td>
  <div style="font-size:12px;color:{GREY};letter-spacing:2px">BTCUSDT WEEKLY REVIEW</div>
  <div style="font-size:24px;font-weight:800;color:{DARK};margin:6px 0 14px 0">比特币指令复盘 · 近 7 天</div>
</td></tr>
<tr><td>{blocks}</td></tr>
<tr><td>{_section("统计说明", f'<div style="font-size:12px;color:{GREY};line-height:1.8">{note}</div>')}</td></tr>
<tr><td style="padding-top:8px;border-top:1px solid #e5e7eb;font-size:11px;color:{GREY};line-height:1.7">
复盘仅用于评估策略稳定性，不构成投资建议。同日先触止损后触止盈的情况按止损计（保守口径）。
</td></tr>
</table>
</div>"""
    return f"""<!doctype html><html lang="zh-CN"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1"><title>比特币复盘</title></head>
<body style="margin:0;padding:0;background:#f9fafb">{body}</body></html>"""