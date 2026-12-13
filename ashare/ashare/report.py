# -*- coding: utf-8 -*-
"""终端渲染：等宽表格 + 文本报告。"""

from __future__ import annotations

import unicodedata


def _w(s: str) -> int:
    return sum(2 if unicodedata.east_asian_width(ch) in "WF" else 1 for ch in str(s))


def _pad(s, width: int, right: bool = False) -> str:
    s = "" if s is None else str(s)
    gap = max(0, width - _w(s))
    return (" " * gap + s) if right else (s + " " * gap)


def table(headers, rows, right_cols=None) -> str:
    if not rows:
        return "（无数据）"
    cells = [[("" if c is None else str(c)) for c in r] for r in rows]
    widths = []
    for i, h in enumerate(headers):
        widths.append(max([_w(h)] + [_w(r[i]) for r in cells]))
    right_cols = set(right_cols or [])
    lines = ["  ".join(_pad(h, widths[i], i in right_cols) for i, h in enumerate(headers))]
    lines.append("  ".join("-" * widths[i] for i in range(len(headers))))
    for r in cells:
        lines.append("  ".join(_pad(r[i], widths[i], i in right_cols) for i in range(len(headers))))
    return "\n".join(lines)


def money(v) -> str:
    if v is None:
        return "-"
    return f"{v:,.0f}"


def num(v, digits=2) -> str:
    if v is None:
        return "-"
    return f"{v:,.{digits}f}"


def pct(v, digits=2) -> str:
    if v is None:
        return "-"
    return f"{v:+.{digits}f}%"


def yi(v) -> str:
    if v is None:
        return "-"
    return f"{v / 1e8:,.1f}亿"


def _hline(title: str) -> str:
    return f"\n【{title}】"


# ---------------------------------------------------------------- 各命令渲染

def render_status(st: dict) -> str:
    lines = [
        f"A股观测 CLI v{st['version']}   {st['now']}",
        f"交易时段: {st['session']}",
        f"数据源: {', '.join(st['sources'])}",
        f"自选股: {st['watchlist_n']} 只   指数: {st['indices_n']} 个   本金: {money(st['capital'])} 元",
        f"缓存条目: {st['cache_n']}   目录: {st['cache_dir']}",
    ]
    if st.get("last_data"):
        lines.append(f"最近行情时间: {st['last_data']}")
    if st.get("northbound"):
        nb = st["northbound"]
        if nb.get("available"):
            lines.append(f"北向资金({nb['date']}): {nb['net_buy_yi']:+.2f} 亿")
        else:
            lines.append(f"北向资金: 不可用（{nb.get('reason', '接口无数据')}）")
    return "\n".join(lines)


def render_quote(q: dict) -> str:
    headers = ["代码", "名称", "现价", "涨跌幅", "今开", "最高", "最低", "换手", "量比", "成交额", "PE(TTM)", "PB"]
    rows = []
    for it in q:
        rows.append(
            [
                str(it["symbol"])[-6:],
                it.get("name"),
                num(it.get("price")),
                pct(it.get("pct_chg")),
                num(it.get("open")),
                num(it.get("high")),
                num(it.get("low")),
                num(it.get("turnover")) + "%" if it.get("turnover") is not None else "-",
                num(it.get("vol_ratio")),
                yi(it.get("amount")),
                num(it.get("pe_ttm")),
                num(it.get("pb")) if it.get("pb") else "-",
            ]
        )
    return table(headers, rows, right_cols=range(2, len(headers)))


def render_indicators(sig_map: dict, show_all: bool = False) -> str:
    out = []
    for tf, sigs in sig_map.items():
        if not sigs:
            out.append(_hline(tf) + "\n（数据不可用）")
            continue
        ok = [s for s in sigs if s["status"] == "ok"]
        score = sum(s["signal"] * s["weight"] for s in ok) / sum(s["weight"] for s in ok) if ok else None
        rows_all = sorted(ok, key=lambda s: -abs(s["signal"] * s["weight"]))
        shown = rows_all if show_all else rows_all[:10]
        rows = [
            [
                s["name"].split(" @")[0],
                num(s["value"], 4),
                s["unit"],
                f"{s['signal']:+.3f}",
                num(s["weight"], 1),
                "偏多" if s["signal"] > 0.05 else ("偏空" if s["signal"] < -0.05 else "中性"),
            ]
            for s in shown
        ]
        out.append(
            _hline(f"{tf}  可用 {len(ok)}/{len(sigs)}  加权信号 {score:+.3f}" if score is not None else f"{tf} 不可用")
        )
        out.append(table(["指标", "数值", "单位", "信号", "权重", "倾向"], rows, right_cols=[1, 3, 4]))
    return "\n".join(out)


def render_levels(lv: dict) -> str:
    if lv.get("status") != "ok":
        return f"数据不可用: {lv.get('reason', '')}"
    out = [
        f"现价 {num(lv['price'])}   日线 ATR {num(lv['atr_1d'])} ({num(lv['atr_pct'])}%)   数据日期 {lv.get('as_of')}",
        "",
        "支撑位（由近到远）",
        table(
            ["价格", "触碰次数", "最近触碰"],
            [[num(s["price"]), s["touches"], s["last_touch"]] for s in lv["supports"]] or [["-", "-", "-"]],
            right_cols=[0, 1],
        ),
        "",
        "阻力位（由近到远）",
        table(
            ["价格", "触碰次数", "最近触碰"],
            [[num(s["price"]), s["touches"], s["last_touch"]] for s in lv["resistances"]] or [["-", "-", "-"]],
            right_cols=[0, 1],
        ),
        "",
        "区间统计",
        table(
            ["周期", "高", "低", "涨跌", "区间位置", "距高点", "距低点"],
            [
                [
                    f"{h['days']}日",
                    num(h.get("high")),
                    num(h.get("low")),
                    pct(h.get("ret_pct")),
                    num(h.get("range_pos"), 3),
                    pct(h.get("from_high_pct")),
                    pct(h.get("from_low_pct")),
                ]
                for h in lv["horizons"]
                if h.get("high") is not None
            ],
            right_cols=range(1, 7),
        ),
        "",
        f"参考买入区 {num(lv['zones']['buy_low'])} ~ {num(lv['zones']['buy_high'])}   "
        f"卖出区 {num(lv['zones']['sell_low'])} ~ {num(lv['zones']['sell_high'])}   "
        f"止损参考 {num(lv['zones']['stop_ref'])}",
        f"均线: MA20 {num(lv['ma']['ma20'])}  MA60 {num(lv['ma']['ma60'])}  MA250 {num(lv['ma']['ma250'])}",
    ]
    return "\n".join(out)


def render_market(m: dict) -> str:
    out = [
        f"时间 {m['now']}   交易时段: {m['session']}",
        "",
        table(
            ["指数", "现价", "涨跌幅", "成交额"],
            [[i["name"], num(i["price"]), pct(i["pct_chg"]), yi(i.get("amount"))] for i in m["indices"]],
            right_cols=[1, 2, 3],
        ),
    ]
    b = m.get("breadth")
    if b and b.get("available"):
        out += [
            "",
            f"涨跌家数: 上涨 {b['up']}  下跌 {b['down']}  平盘 {b['flat']}   "
            f"涨停 {b['limit_up']}  跌停 {b['limit_down']}   中位涨幅 {pct(b['median_pct'])}",
        ]
    elif b and b.get("error"):
        out += ["", f"涨跌家数: 不可用（{b['error']}）"]
    else:
        out += ["", "涨跌家数: 未加载（加 --breadth 拉取，首次约 1~2 分钟）"]
    nb = m.get("northbound")
    if nb and nb.get("available"):
        out += ["", f"北向资金({nb['date']}): {nb['net_buy_yi']:+.2f} 亿"]
    elif nb:
        out += ["", f"北向资金: 不可用（{nb.get('reason', '接口无数据')}）"]
    return "\n".join(out)


def render_scan(rows: list[dict]) -> str:
    headers = ["代码", "名称", "现价", "涨跌幅", "日线分", "方向", "RSI14", "量比", "距20日高", "换手"]
    body = []
    for r in rows:
        body.append(
            [
                r["code"],
                r["name"],
                num(r.get("price")),
                pct(r.get("pct_chg")),
                f"{r['score']:+.3f}" if r.get("score") is not None else "-",
                r.get("direction", "-"),
                num(r.get("rsi")),
                num(r.get("vol_ratio")),
                pct(r.get("dist_high20")),
                num(r.get("turnover")) + "%" if r.get("turnover") is not None else "-",
            ]
        )
    return table(headers, body, right_cols=range(2, len(headers)))


def _ts(v) -> str:
    s = str(v or "")
    if len(s) >= 14 and s[:14].isdigit():
        return f"{s[0:4]}-{s[4:6]}-{s[6:8]} {s[8:10]}:{s[10:12]}:{s[12:14]}"
    return s or "-"


def _shares(r) -> str:
    if r.get("shares"):
        return f"{r['shares']}股"
    return f"不足1手(¥{r.get('lot_cost') or 0:,.0f})"


def render_advice(a: dict) -> str:
    q = a["quote"]
    lv = a["levels"]
    plan = a["plan"]
    out = [
        f"{a['name']}({a['symbol']}) A股观测报告   行情时间 {_ts(a['as_of'])}",
        "",
        f"现价 {num(q.get('price'))}   涨跌 {pct(q.get('pct_chg'))}   "
        f"今开 {num(q.get('open'))}   最高 {num(q.get('high'))}   最低 {num(q.get('low'))}",
        f"换手 {num(q.get('turnover'))}%   量比 {num(q.get('vol_ratio'))}   "
        f"PE(TTM) {num(q.get('pe_ttm'))}   PB {num(q.get('pb'))}   总市值 {yi(q.get('mktcap'))}",
        f"涨停价 {num(q.get('limit_up'))}   跌停价 {num(q.get('limit_down'))}   "
        f"日线ATR {num(lv['atr_1d'])} ({num(lv['atr_pct'])}%)",
    ]
    if a.get("market_ref"):
        ref = "   ".join(f"{k} {pct(v)}" for k, v in a["market_ref"].items())
        out.append(f"大盘环境: {ref}")

    out.append(_hline("三周期方向矩阵"))
    rows = []
    for s in a["scores"]:
        detail = " | ".join(
            f"{tf} {v['score']:+.2f}" for tf, v in s["tfs"].items() if v["score"] is not None
        )
        rows.append(
            [
                s["label"],
                s["direction"],
                f"{s['score']:+.3f}" if s["score"] is not None else "-",
                f"{s['confidence'] * 100:.0f}%",
                f"{s['coverage'] * 100:.0f}%",
                detail or "-",
            ]
        )
    out.append(table(["期限", "方向", "分数", "置信度", "覆盖率", "分周期信号"], rows, right_cols=[2, 3, 4]))

    out.append(_hline("短线操作（1~3 日，T+1）"))
    out.append(
        table(
            ["买点", "买入区间", "金额", "股数", "止损", "风险", "目标", "执行条件"],
            [
                [
                    r["name"],
                    f"{num(r['zone'][0])} ~ {num(r['zone'][1])}",
                    money(r["amount"]),
                    _shares(r),
                    num(r["stop"]),
                    pct(-r["risk_pct"]) if r["risk_pct"] else "不设",
                    " / ".join(num(t) for t in r["targets"]),
                    r["note"],
                ]
                for r in plan["short"]["rows"]
            ],
            right_cols=[2, 3, 4, 5],
        )
    )

    out.append(_hline("中线操作（1~3 月）"))
    out.append(
        table(
            ["档位", "买入区间", "金额", "股数", "止损", "风险", "目标", "说明"],
            [
                [
                    r["name"],
                    f"{num(r['zone'][0])} ~ {num(r['zone'][1])}",
                    money(r["amount"]),
                    _shares(r),
                    num(r["stop"]),
                    pct(-r["risk_pct"]) if r["risk_pct"] else "-",
                    " / ".join(num(t) for t in r["targets"]),
                    r["note"],
                ]
                for r in plan["mid"]["rows"]
            ],
            right_cols=[2, 3, 4, 5],
        )
    )

    out.append(_hline("长线操作（6~12 月）"))
    out.append(
        table(
            ["档位", "买入区间", "金额", "股数", "止损", "目标", "说明"],
            [
                [
                    r["name"],
                    f"{num(r['zone'][0])} ~ {num(r['zone'][1])}",
                    money(r["amount"]),
                    _shares(r),
                    "不设",
                    " / ".join(num(t) for t in r["targets"]),
                    r["note"],
                ]
                for r in plan["long"]["rows"]
            ],
            right_cols=[2, 3],
        )
    )
    out.append(
        "长线最高一档目标为历史高点（来自实际K线）；"
        "另建议每 2 周定投计划金额的 10%，对冲不回调风险。"
    )

    out.append(_hline("仓位总表"))
    alloc = plan["alloc"]
    out.append(
        table(
            ["用途", "金额(元)", "占比"],
            [
                ["短线", money(alloc["short"]), f"{alloc['short'] / plan['capital'] * 100:.0f}%"],
                ["中线", money(alloc["mid"]), f"{alloc['mid'] / plan['capital'] * 100:.0f}%"],
                ["长线", money(alloc["long"]), f"{alloc['long'] / plan['capital'] * 100:.0f}%"],
                ["现金储备", money(alloc["cash"]), f"{alloc['cash'] / plan['capital'] * 100:.0f}%"],
            ],
            right_cols=[1, 2],
        )
    )
    out.append(
        f"止损全部触发时的已实现亏损上限约 {money(plan['risk_total'])} 元 "
        f"（占本金 {plan['risk_total'] / plan['capital'] * 100:.1f}%）。"
    )
    for w in plan.get("warnings") or []:
        out.append(f"注意: {w}")

    out.append(_hline("多空论据（对称呈现）"))
    out.append("看多：")
    for i, x in enumerate(a["bull"], 1):
        out.append(f"  {i}. [{x['tf']}] {x['name']} = {num(x['value'], 4)}{x['unit']}（信号 {x['signal']:+.2f}）")
    out.append("看空：")
    for i, x in enumerate(a["bear"], 1):
        out.append(f"  {i}. [{x['tf']}] {x['name']} = {num(x['value'], 4)}{x['unit']}（信号 {x['signal']:+.2f}）")

    weak = [s for s in a["scores"] if s["score"] is not None and s["direction"] in ("偏多", "看多")]
    if len(weak) == 0:
        out.append("当前全部周期偏空/中性，反面（看多）证据不足，注意单边偏差。")

    out.append(_hline("风险与数据缺口"))
    out.append(f"· 数据缺口: {'; '.join(a['missing']) if a['missing'] else '无'}")
    out.append("· A 股 T+1：当日买入次日才能卖出，短线计划需预留被套一天的风险。")
    out.append("· 涨跌停限制：跌停时可能无法卖出，止损价不代表一定成交。")
    out.append(f"· {a['disclaimer']}")
    return "\n".join(out)