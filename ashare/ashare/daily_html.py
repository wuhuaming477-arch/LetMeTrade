# -*- coding: utf-8 -*-
"""每日指令邮件模板：固定版式，纯内联样式 + 表格，兼容主流邮箱。"""

from __future__ import annotations

from html import escape as esc

RED = "#c62828"   # A股：涨/买入
GREEN = "#2e7d32"  # 跌/卖出
GREY = "#6b7280"
AMBER = "#b45309"  # 只完成一腿

ACTION_STYLE = {
    "BUY": ("买入", RED),
    "SELL": ("卖出", GREEN),
    "SWITCH": ("转仓", "#1d4ed8"),
    "HOLD": ("持仓不动", GREY),
}

SETTLE_STYLE = {
    "filled": ("已触价成交", RED),
    "executed": ("转仓两腿成交", RED),
    "missed": ("未触价 · 未交易", GREEN),
    "sold_only": ("只卖出未买入", AMBER),
    "blocked_t1": ("触价但T+1锁定", GREY),
    "no_data": ("数据缺失", GREY),
    "superseded": ("已被覆盖", GREY),
}


def _money(v) -> str:
    return "-" if v is None else f"{float(v):,.2f}"


def _pct(v) -> str:
    if v is None:
        return "-"
    v = float(v)
    color = RED if v > 0 else (GREEN if v < 0 else GREY)
    return f'<span style="color:{color}">{v:+.2f}%</span>'


def _th(text: str, align: str = "left") -> str:
    return (f'<th align="{align}" style="padding:8px 10px;background:#f3f4f6;border-bottom:1px solid #e5e7eb;'
            f'font-size:12px;color:#374151;font-weight:600;white-space:nowrap">{text}</th>')


def _td(text: str, align: str = "left", color: str = "#111827", bold: bool = False) -> str:
    weight = "600" if bold else "400"
    return (f'<td align="{align}" style="padding:8px 10px;border-bottom:1px solid #f0f0f0;'
            f'font-size:13px;color:{color};font-weight:{weight}">{text}</td>')


def _section(title: str, body: str, subtitle: str = "") -> str:
    sub = f'<div style="font-size:12px;color:{GREY};margin-top:2px">{esc(subtitle)}</div>' if subtitle else ""
    return f"""
<table width="100%" cellpadding="0" cellspacing="0" style="margin:0 0 18px 0;border:1px solid #e5e7eb;border-radius:8px;border-collapse:separate">
  <tr><td style="padding:14px 18px 6px 18px">
    <div style="font-size:15px;font-weight:700;color:#111827">{esc(title)}</div>{sub}
  </td></tr>
  <tr><td style="padding:6px 18px 16px 18px">{body}</td></tr>
</table>"""


def _leg_row(tag: str, color: str, code, name, lo, hi, shares, amount) -> str:
    return (
        "<tr>"
        + _td(f'<span style="color:{color};font-weight:700">{tag}</span>', "left")
        + _td(f'<b>{esc(str(name))}</b> {esc(str(code))}', "left")
        + _td(f'<b style="color:{color}">{lo:.3f} – {hi:.3f}</b>', "right")
        + _td(f'{int(shares)} 股', "right")
        + _td(f'{_money(amount)} 元', "right")
        + "</tr>"
    )


def _switch_card(d: dict) -> str:
    color = ACTION_STYLE["SWITCH"][1]
    body = f"""
<table width="100%" cellpadding="0" cellspacing="0" style="border-collapse:collapse">
<tr>{_th("方向")}{_th("标的")}{_th("挂单区间", "right")}{_th("数量", "right")}{_th("金额", "right")}</tr>
{_leg_row("卖出 →", GREEN, d["sell_symbol"], d["sell_name"], d["sell_price_low"], d["sell_price_high"], d["sell_shares"], float(d["sell_shares"]) * float(d["sell_price_high"]))}
{_leg_row("买入 →", RED, d["buy_symbol"], d["buy_name"], d["buy_price_low"], d["buy_price_high"], d["buy_shares"], float(d["buy_shares"]) * float(d["buy_price_high"]))}
</table>"""
    detail = f"""
<div style="font-size:15px;color:#111827;margin-top:12px">
  先卖后买，两腿同一天执行；卖出资金回笼后用于买入。
</div>
<div style="font-size:12px;color:{GREY};margin-top:8px">
  执行方式：两腿分别挂限价单；任一腿未在区间内成交，则按实际成交情况结算（只有卖腿成交时现金回笼，次日重新安排）。
</div>
<div style="font-size:13px;color:#111827;margin-top:12px;line-height:1.7">
  <b>转仓理由：</b>{esc(d.get("reason") or "-")}
</div>
<div style="font-size:13px;color:#111827;margin-top:6px;line-height:1.7">
  <b>失效条件：</b>{esc(d.get("invalidate") or "-")}
</div>"""
    return f"""
<table width="100%" cellpadding="0" cellspacing="0" style="margin:0 0 18px 0;border:2px solid {color};border-radius:10px">
  <tr><td style="padding:18px 22px;background:#ffffff">
    <div style="font-size:11px;color:{GREY};letter-spacing:3px;margin-bottom:6px">TODAY'S ONLY ACTION</div>
    <div style="font-size:34px;font-weight:800;color:{color};letter-spacing:2px">转仓</div>
    <div style="font-size:16px;color:#111827;margin-top:6px">
      {esc(str(d["sell_name"]))}（{esc(str(d["sell_symbol"]))}） <span style="color:{GREY}">→</span>
      {esc(str(d["buy_name"]))}（{esc(str(d["buy_symbol"]))}）
    </div>
    {detail}
    <div style="margin-top:12px">{body}</div>
  </td></tr>
</table>"""


def _instruction_card(d: dict) -> str:
    label, color = ACTION_STYLE[d["action"]]
    if d["action"] == "SWITCH":
        return _switch_card(d)
    if d["action"] == "HOLD":
        main = f'<div style="font-size:34px;font-weight:800;color:{color};letter-spacing:2px">持仓不动 · 今日不交易</div>'
        detail = ('<div style="font-size:14px;color:#374151;margin-top:10px">'
                  '今日不挂单、不调仓，按现有结构继续持有；下一次报告重新评估。</div>')
    else:
        main = (f'<div style="font-size:34px;font-weight:800;color:{color};letter-spacing:2px">'
                f'{label} {esc(str(d["name"]))}</div>')
        detail = f"""
<div style="font-size:15px;color:#111827;margin-top:10px">
  代码 <b>{esc(str(d["symbol"]))}</b> ｜ 挂单价 <b style="color:{color}">{d["price_low"]:.3f} – {d["price_high"]:.3f}</b>
  ｜ 数量 <b>{int(d["shares"])} 股</b> ｜ 约 <b>{_money(d["amount"])} 元</b>
</div>
<div style="font-size:12px;color:{GREY};margin-top:8px">
  执行方式：限价单，价格区间内挂单；区间内未成交则视为当日未交易，次日重新评估。
  {"止损 " + f"{d['stop_loss']:.3f}" if d.get("stop_loss") else ""}
  {"｜目标 " + f"{d['take_profit']:.3f}" if d.get("take_profit") else ""}
</div>"""
    return f"""
<table width="100%" cellpadding="0" cellspacing="0" style="margin:0 0 18px 0;border:2px solid {color};border-radius:10px">
  <tr><td style="padding:18px 22px;background:#ffffff">
    <div style="font-size:11px;color:{GREY};letter-spacing:3px;margin-bottom:6px">TODAY'S ONLY ACTION</div>
    {main}{detail}
  </td></tr>
</table>"""


def _reason_block(d: dict) -> str:
    m = d.get("macro_summary") or "-"
    mi = d.get("micro_summary") or "-"
    fl = d.get("flow_summary") or "-"
    vl = d.get("value_logic") or "-"
    pp = d.get("position_plan") or "-"
    why = d.get("reason") or "-"
    rk = d.get("risk") or "-"
    ca = d.get("cross_asset_summary") or ""
    lq = d.get("liquidity_summary") or ""
    va = d.get("valuation_summary") or ""
    body = f"""
<table width="100%" cellpadding="0" cellspacing="0">
  <tr><td style="padding:4px 0 10px 0;font-size:13px;color:#111827;line-height:1.75">
    <b>决策依据：</b>{esc(why)}
  </td></tr>
  <tr><td style="padding:0 0 8px 0;font-size:13px;color:#111827;line-height:1.75">
    <b>仓位安排：</b>{esc(pp)}
  </td></tr>
  <tr><td style="padding:0;font-size:13px;color:#111827;line-height:1.75">
    <b>主要风险：</b>{esc(rk)}
  </td></tr>
</table>"""
    macro = _section("宏观解读", f'<div style="font-size:13px;line-height:1.8;color:#111827">{esc(m)}</div>')
    extra = "".join(
        f'<div style="font-size:13px;line-height:1.8;color:#111827">{esc(t)}</div>'
        for t in (ca, lq, va) if t
    )
    micro = _section("微观与资金", f'<div style="font-size:13px;line-height:1.8;color:#111827">{esc(mi)}<br><br>{esc(fl)}</div>'
                                  + (f'<div style="margin-top:8px">{extra}</div>' if extra else ""))
    value = _section("长期价值支撑", f'<div style="font-size:13px;line-height:1.8;color:#111827">{esc(vl)}</div>')
    return _section("今日决策", body) + macro + micro + value


def _positions(rows: list[dict]) -> str:
    if not rows:
        return _section("持仓核对", '<div style="font-size:13px;color:#111827">当前空仓</div>')
    trs = []
    label = rows[0].get("price_label", "现价")
    as_of = rows[0].get("as_of") or ""
    for p in rows:
        color = RED if p["pnl"] >= 0 else GREEN
        trs.append(
            "<tr>"
            + _td(f'{esc(str(p["symbol"]))} {esc(str(p["name"]))}', bold=True)
            + _td(f'{p["shares"]:.0f}', "right")
            + _td(f'{p["cost"]:.3f}', "right")
            + _td(f'{p["price"]:.3f}', "right")
            + _td(f'<span style="color:{color}">{p["pnl_pct"]:+.2f}%</span>', "right")
            + _td(f'{p["mv"]:,.0f}', "right")
            + _td(f'{p["weight"]}%', "right")
            + _td(f'{p["sellable"]:.0f}', "right")
            + "</tr>"
        )
    body = f"""
<table width="100%" cellpadding="0" cellspacing="0" style="border-collapse:collapse">
<tr>{_th("标的")}{_th("持股", "right")}{_th("成本", "right")}{_th(label, "right")}{_th("浮盈", "right")}{_th("市值", "right")}{_th("占比", "right")}{_th("可卖(T+1)", "right")}</tr>
{''.join(trs)}
</table>"""
    note = "可卖数量为今日可卖上限，T+1 买入部分不可卖"
    if label == "昨收":
        note += f"；当前为盘前/非交易时段，上表价格是上一交易日收盘价（行情时间 {as_of or '未知'}），不是今日现价"
    elif as_of:
        note += f"；行情时间 {as_of}"
    return _section("持仓核对", body, note)


def _settled(records: list[dict], stats: dict | None = None) -> str:
    if not records:
        return ""
    trs = []
    for r in records:
        ins = r["instruction"]
        if ins["action"] == "SWITCH":
            name = f'卖{ins.get("sell_symbol") or "-"} → 买{ins.get("buy_symbol") or "-"}'
            rng = (f'卖{ins.get("sell_price_low")}~{ins.get("sell_price_high")} / '
                   f'买{ins.get("buy_price_low")}~{ins.get("buy_price_high")}')
        else:
            name = f'{ins.get("symbol") or "-"} {ins.get("name") or ""}'.strip()
            rng = f'{ins.get("price_low")}~{ins.get("price_high")}'
        label, color = SETTLE_STYLE.get(r["status"], (str(r["status"]), GREY))
        trs.append(
            "<tr>" + _td(ins["date"]) + _td(name) + _td(ACTION_STYLE.get(ins["action"], (ins["action"], ""))[0])
            + _td(rng)
            + _td(f'高{r.get("check_high", ins.get("check_high"))} / 低{r.get("check_low", ins.get("check_low"))}')
            + _td(f'<span style="color:{color};font-weight:600">{label}</span>') + "</tr>"
        )
    body = f"""
<table width="100%" cellpadding="0" cellspacing="0" style="border-collapse:collapse">
<tr>{_th("日期")}{_th("标的")}{_th("动作")}{_th("指令区间")}{_th("当日高低")}{_th("核对结果")}</tr>
{''.join(trs)}
</table>"""
    sub = "转仓两腿分别按当日最高/最低核对；只有卖腿成交时计入 sold_only，次日需重新安排"
    if stats:
        sub += f"｜累计计入胜率分母 {stats.get('win_rate_denominator', 0)} 笔（executed+filled）"
    return _section("上次指令核对", body, sub)


# ---------------------------------------------------------------- 宏观 / 跨资产 / 宽度

def _num(v, suffix: str = "", digits: int = 2) -> str:
    if v is None:
        return "-"
    return f"{float(v):+.{digits}f}{suffix}"


def _macro_rows(items: list[tuple[str, dict, str, str]]) -> str:
    """items: (标签, 数据项, 最新期格式字符串, 上期格式字符串)。"""
    out = []
    for label, item, latest, prev in items:
        if not item or not item.get("available"):
            reason = esc(str((item or {}).get("reason") or "接口不可用"))
            out.append("<tr>" + _td(label, bold=True) + _td("不可用", "left", GREY)
                       + _td("-", "left", GREY) + _td(reason, "left", GREY) + "</tr>")
            continue
        out.append("<tr>" + _td(label, bold=True) + _td(latest) + _td(prev)
                   + _td(esc(str(item.get("as_of") or "-"))) + "</tr>")
    return "".join(out)


def _china_macro(m: dict) -> str:
    c = m.get("china") or {}

    def pick(key: str, fmt) -> tuple[dict, str, str]:
        item = c.get(key) or {}
        rows = item.get("rows") or []
        latest = fmt(rows[-1]) if rows else "-"
        prev = fmt(rows[-2]) if len(rows) > 1 else "-"
        return item, latest, prev

    def fmt_cpi(r):
        return f'{_num(r.get("yoy"), "%")} / {_num(r.get("mom"), "%")}'

    def fmt_ppi(r):
        return _num(r.get("yoy"), "%")

    def fmt_pmi(r):
        return f'制造业 {r.get("mfg")} / 非制造业 {r.get("non_mfg")}'

    def fmt_m2(r):
        return f'{_num(r.get("yoy"), "%")} / {_num(r.get("mom"), "%")}'

    def fmt_srf(r):
        v = r.get("amount_yi")
        return "-" if v is None else f"{float(v):,.0f} 亿元"

    def fmt_lpr(r):
        return f'1年 {r.get("lpr1y")}% / 5年 {r.get("lpr5y")}%'

    items = [
        ("CPI 同比/环比", *pick("cpi", fmt_cpi)),
        ("PPI 同比", *pick("ppi", fmt_ppi)),
        ("PMI 制造业/非制造业", *pick("pmi", fmt_pmi)),
        ("M2 同比/环比", *pick("m2", fmt_m2)),
        ("社融增量（当月）", *pick("shrzgm", fmt_srf)),
        ("LPR 1年/5年", *pick("lpr", fmt_lpr)),
    ]
    body = f"""
<table width="100%" cellpadding="0" cellspacing="0" style="border-collapse:collapse">
<tr>{_th("指标")}{_th("最新一期")}{_th("上一期")}{_th("统计期 / 报价日")}</tr>
{_macro_rows(items)}
</table>"""
    return body


def _rates_table(m: dict) -> str:
    r = m.get("rates") or {}
    trs = []
    b = r.get("cn10y") or {}
    if b.get("available"):
        trs.append("<tr>" + _td("中国10年期国债收益率", bold=True) + _td(f'{b.get("cn10y")}%', "right")
                   + _td(f'近5日 {b.get("cn10y_chg5d")} pct', "right") + _td(esc(str(b.get("as_of") or "-"))) + "</tr>")
        if b.get("us10y") is not None:
            trs.append("<tr>" + _td("美国10年期国债收益率", bold=True) + _td(f'{b["us10y"]}%', "right")
                       + _td("-", "right") + _td(esc(str(b.get("as_of") or "-"))) + "</tr>")
    else:
        trs.append("<tr>" + _td("中国10年期国债收益率", bold=True) + _td("不可用", "right", GREY)
                   + _td("-", "right") + _td(esc(str(b.get("reason") or "-")), color=GREY) + "</tr>")
    fx = r.get("usdcny") or {}
    if fx.get("available"):
        trs.append("<tr>" + _td("USDCNY 在岸", bold=True) + _td(f'{fx.get("price")}', "right")
                   + _td(_pct(fx.get("pct")), "right") + _td(esc(str(fx.get("as_of") or "-"))) + "</tr>")
    else:
        trs.append("<tr>" + _td("USDCNY 在岸", bold=True) + _td("不可用", "right", GREY)
                   + _td("-", "right") + _td(esc(str(fx.get("reason") or "-")), color=GREY) + "</tr>")
    dxy = r.get("dxy") or {}
    trs.append("<tr>" + _td("美元指数", bold=True) + _td("不可用", "right", GREY) + _td("-", "right")
               + _td(esc(str(dxy.get("reason") or "-")), color=GREY) + "</tr>")
    return f"""
<table width="100%" cellpadding="0" cellspacing="0" style="border-collapse:collapse">
<tr>{_th("项目")}{_th("最新", "right")}{_th("变化", "right")}{_th("数据时间 / 说明")}</tr>
{''.join(trs)}
</table>"""


def _cross_asset_table(m: dict) -> str:
    ca = m.get("cross_asset") or {}
    if not ca.get("available"):
        return '<div style="font-size:13px;color:#6b7280">数据源暂不可用：' + esc(str(ca.get("reason") or "-")) + "</div>"
    trs = "".join(
        "<tr>" + _td(it["name"], bold=True) + _td(f'{it["price"]:,}', "right")
        + _td(_pct(it.get("pct")), "right") + _td(esc(str(it.get("as_of") or "-"))) + "</tr>"
        for it in ca["items"]
    )
    note = f'<div style="font-size:11px;color:{GREY};margin-top:6px">{esc(ca["reason"])}</div>' if ca.get("reason") else ""
    return f"""
<table width="100%" cellpadding="0" cellspacing="0" style="border-collapse:collapse">
<tr>{_th("资产")}{_th("最新", "right")}{_th("日涨跌", "right")}{_th("报价时间")}</tr>
{trs}
</table>{note}"""


def _macro_sections(m: dict) -> str:
    if not m:
        return _section("宏观环境", '<div style="font-size:13px;color:#6b7280">宏观快照不可用</div>')
    china = _section("宏观环境 · 中国", _china_macro(m), "数据来自 akshare 公开宏观库，接口只提供统计月份")
    rates = _section("宏观环境 · 利率与汇率", _rates_table(m),
                     "国债收益率为中债口径；USDCNY 为在岸即期；取不到的维度标注不可用，不做估算")
    return china + rates


def _width_section(snap: dict) -> str:
    m = snap.get("macro") or {}
    lq = m.get("liquidity") or {}
    v = m.get("valuation") or {}
    trs = []
    if lq.get("available"):
        if lq.get("amount_yi") is not None:
            trs.append("<tr>" + _td("沪深两市成交额", bold=True)
                       + _td(f'{lq["amount_yi"]:,.2f} 亿元', "right") + _td(esc(str(lq.get("amount_as_of") or "-"))) + "</tr>")
        if lq.get("up") is not None:
            trs.append("<tr>" + _td("上涨 / 下跌家数", bold=True)
                       + _td(f'{lq.get("up")} / {lq.get("down")}', "right") + _td(esc(str(lq.get("breadth_as_of") or "-"))) + "</tr>")
            trs.append("<tr>" + _td("涨停 / 跌停家数", bold=True)
                       + _td(f'{lq.get("limit_up")} / {lq.get("limit_down")}', "right") + _td("") + "</tr>")
            trs.append("<tr>" + _td("个股涨跌幅中位数", bold=True) + _td(_pct(lq.get("median_pct")), "right") + _td("") + "</tr>")
    else:
        trs.append("<tr>" + _td("成交额 / 涨跌家数", bold=True) + _td("不可用", "right", GREY)
                   + _td(esc(str(lq.get("reason") or lq.get("breadth_reason") or "-")), color=GREY) + "</tr>")
    pe = v.get("hs300_pe") or {}
    if pe.get("available"):
        trs.append("<tr>" + _td("沪深300 滚动PE", bold=True)
                   + _td(f'{pe["pe"]}（历史分位 {pe["pct_rank"]}%）', "right") + _td(esc(str(pe.get("as_of") or "-"))) + "</tr>")
    else:
        trs.append("<tr>" + _td("沪深300 滚动PE", bold=True) + _td("不可用", "right", GREY)
                   + _td(esc(str(pe.get("reason") or "-")), color=GREY) + "</tr>")
    mg = v.get("margin") or {}
    if mg.get("available"):
        trs.append("<tr>" + _td("两融余额（沪市）", bold=True)
                   + _td(f'{mg["sh_balance_yi"]:,.2f} 亿元', "right") + _td(esc(str(mg.get("as_of") or "-"))) + "</tr>")
    else:
        trs.append("<tr>" + _td("两融余额（沪市）", bold=True) + _td("不可用", "right", GREY)
                   + _td(esc(str(mg.get("reason") or "-")), color=GREY) + "</tr>")
    aa = v.get("all_a_pe") or {}
    if aa.get("available"):
        trs.append("<tr>" + _td("全A PE（中位/加权）", bold=True)
                   + _td(f'{aa["pe_median"]} / {aa.get("pe_weighted") or "-"}'
                         f'（近10年分位 {aa.get("pct_10y_median") or "-"}%）', "right")
                   + _td(esc(str(aa.get("as_of") or "-"))) + "</tr>")
    else:
        trs.append("<tr>" + _td("全A PE 分位", bold=True) + _td("不可用", "right", GREY)
                   + _td(esc(str(aa.get("reason") or "-")), color=GREY) + "</tr>")
    for name, x in (v.get("boards") or {}).items():
        if not isinstance(x, dict):
            continue
        if x.get("available"):
            trs.append("<tr>" + _td(f"{name} PE", bold=True)
                       + _td(f'{x["pe"]}（分位 {x["pct_rank"]}%）', "right")
                       + _td(esc(str(x.get("as_of") or "-"))) + "</tr>")
        else:
            trs.append("<tr>" + _td(f"{name} PE", bold=True) + _td("不可用", "right", GREY)
                       + _td(esc(str(x.get("reason") or "-")), color=GREY) + "</tr>")
    table1 = f"""
<table width="100%" cellpadding="0" cellspacing="0" style="border-collapse:collapse">
<tr>{_th("项目")}{_th("数值", "right")}{_th("时间 / 说明")}</tr>
{''.join(trs)}
</table>"""

    ff = m.get("fund_flow") or {}
    if ff.get("available"):
        def rows(items, color):
            return "".join(
                "<tr>" + _td(esc(r["name"])) + _td(f'{r["pct"]:+.2f}%', "right", RED if r["pct"] > 0 else GREEN)
                + _td(f'{r["net"]:+.2f} 亿', "right", color, True) + _td(esc(r.get("leader") or "-")) + "</tr>"
                for r in items[:5]
            )
        table2 = f"""
<table width="100%" cellpadding="0" cellspacing="0" style="border-collapse:collapse">
<tr>{_th("主力净流入前5")}{_th("涨跌", "right")}{_th("主力净额", "right")}{_th("领涨股")}</tr>
{rows(ff["inflow"], RED)}
<tr><td colspan="4" style="height:6px"></td></tr>
<tr>{_th("主力净流出前5")}{_th("涨跌", "right")}{_th("主力净额", "right")}{_th("领跌股")}</tr>
{rows(ff["outflow"], GREEN)}
</table>"""
    else:
        table2 = ('<div style="font-size:13px;color:#6b7280;margin-top:10px">行业资金流不可用：'
                  + esc(str(ff.get("reason") or "-")) + "</div>")
    body = table1 + '<div style="height:14px"></div>' + table2
    return _section("资金与宽度", body, "成交额与涨跌家数为全市场口径；行业资金流单位亿元，按主力净额排序")


def _switch_section(snap: dict, d: dict) -> str:
    if d["action"] == "SWITCH":
        sell_amt = float(d["sell_shares"]) * float(d["sell_price_low"])
        buy_amt = float(d["buy_shares"]) * float(d["buy_price_high"])
        cash = float(snap.get("cash") or 0)
        body = f"""
<table width="100%" cellpadding="0" cellspacing="0" style="border-collapse:collapse">
<tr>{_th("腿")}{_th("标的")}{_th("区间", "right")}{_th("股数", "right")}{_th("预计金额", "right")}</tr>
<tr>{_td('卖', bold=True)}{_td(f'{esc(str(d["sell_name"]))} {esc(str(d["sell_symbol"]))}')}
    {_td(f'{d["sell_price_low"]:.3f} – {d["sell_price_high"]:.3f}', "right")}
    {_td(f'{int(d["sell_shares"])}', "right")}{_td(f'{sell_amt:,.2f}', "right")}</tr>
<tr>{_td('买', bold=True)}{_td(f'{esc(str(d["buy_name"]))} {esc(str(d["buy_symbol"]))}')}
    {_td(f'{d["buy_price_low"]:.3f} – {d["buy_price_high"]:.3f}', "right")}
    {_td(f'{int(d["buy_shares"])}', "right")}{_td(f'{buy_amt:,.2f}', "right")}</tr>
</table>
<div style="font-size:13px;color:#111827;margin-top:10px;line-height:1.8">
  <b>资金校验：</b>卖出约 {sell_amt:,.2f} + 现有现金 {cash:,.2f} = {sell_amt + cash:,.2f} 元
  ≥ 买入需要 {buy_amt:,.2f} 元
</div>
<div style="font-size:12px;color:{GREY};margin-top:6px;line-height:1.7">
  转仓理由与失效条件见上方指令卡；两腿分别核对，只有卖腿成交时状态为 sold_only，次日需重新安排。
</div>"""
        return _section("转仓建议", body, "今日唯一动作即转仓，两腿价格区间均在现价 ±5% 内且已通过 T+1/资金校验")

    view = (d.get("switch_view") or "").strip()
    if not view:
        view = "AI 未给出转仓结论（当前为规则引擎模式）：维持现有持仓结构，不做标的替换。"
    body = f'<div style="font-size:13px;line-height:1.8;color:#111827">{esc(view)}</div>'
    return _section("转仓建议", body, "回答「今天是否值得把现有持仓换成另一只标的」")


def render(snap: dict, d: dict) -> str:
    label, color = ACTION_STYLE[d["action"]]
    pos_pct = snap["position_pct"]
    source = d.get("source") or "-"
    tail = f"生成 {snap['generated_at']} ｜ {snap['session']} ｜ 结论来源 {esc(source)}"
    if snap.get("quote_as_of"):
        tail += f" ｜ 行情 {snap['quote_as_of']}"
        if not snap.get("quote_live"):
            tail += "（昨收，未开盘）"
    header = f"""
<div style="font-size:12px;color:{GREY};letter-spacing:2px">ASHARE DAILY DISCIPLINE</div>
<div style="font-size:24px;font-weight:800;color:#111827;margin:6px 0 4px 0">每日交易指令 · {snap['today']}</div>
<div style="font-size:12px;color:{GREY}">{tail}</div>
"""

    account = f"""
<table width="100%" cellpadding="0" cellspacing="0">
<tr>
  <td style="padding:6px 0;font-size:13px">总资产 <b>{_money(snap['total'])}</b> 元</td>
  <td style="padding:6px 0;font-size:13px">持仓市值 <b>{_money(snap['market_value'])}</b> 元</td>
  <td style="padding:6px 0;font-size:13px">现金 <b>{_money(snap['cash'])}</b> 元</td>
  <td style="padding:6px 0;font-size:13px">仓位 <b>{pos_pct}%</b></td>
</tr>
</table>"""

    idx_rows = "".join(
        "<tr>" + _td(k) + _td(str(v.get("price") or "-"), "right") + _td(_pct(v.get("pct_chg")), "right") + "</tr>"
        for k, v in snap["index"].items() if isinstance(v, dict)
    )
    idx = f"""
<table width="100%" cellpadding="0" cellspacing="0" style="border-collapse:collapse">
<tr>{_th("指数")}{_th("点位", "right")}{_th("涨跌", "right")}</tr>{idx_rows}
</table>"""

    body = f"""
<div style="background:#f9fafb;padding:24px 0;font-family:-apple-system,BlinkMacSystemFont,'Segoe UI','PingFang SC','Microsoft YaHei',sans-serif">
<table width="100%" cellpadding="0" cellspacing="0" style="max-width:760px;margin:0 auto;background:#ffffff;padding:24px 26px;border-radius:10px">
<tr><td>{header}</td></tr>
<tr><td>{_instruction_card(d)}</td></tr>
<tr><td>{_switch_section(snap, d)}</td></tr>
<tr><td>{_reason_block(d)}</td></tr>
<tr><td>{_section("账户", account)}</td></tr>
<tr><td>{_positions(snap["positions"])}</td></tr>
<tr><td>{_settled(snap.get("settled") or [], snap.get("stats"))}</td></tr>
<tr><td>{_section("指数", idx)}</td></tr>
<tr><td>{_macro_sections(snap.get("macro") or {})}</td></tr>
<tr><td>{_section("跨资产", _cross_asset_table(snap.get("macro") or {}), "海外风险资产日涨跌，红涨绿跌")}</td></tr>
<tr><td>{_width_section(snap)}</td></tr>
<tr><td style="padding-top:8px;border-top:1px solid #e5e7eb;font-size:11px;color:{GREY};line-height:1.7">
本邮件由程序按固定规则生成，仅作研究与纪律执行参考，不构成投资建议。A股 T+1、有涨跌停限制，
止损价不保证成交价。指令未触价即视为当日未交易，持仓不变。标注「不可用」的宏观维度不做任何估算。请以自己的实际成交为准。
</td></tr>
</table>
</div>"""
    return f"""<!doctype html>
<html lang="zh-CN"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">
<title>A股每日指令 {snap['today']}</title></head>
<body style="margin:0;padding:0;background:#f9fafb">{body}</body></html>"""