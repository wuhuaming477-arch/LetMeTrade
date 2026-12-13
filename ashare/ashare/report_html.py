# -*- coding: utf-8 -*-
"""HTML 邮件模板（内联样式，兼容主流邮箱客户端）。"""

from __future__ import annotations

CSS = """
body{margin:0;padding:0;background:#eef1f6;-webkit-text-size-adjust:100%;}
.wrap{width:100%;background:#eef1f6;padding:24px 0;}
.card{width:680px;max-width:92%;margin:0 auto;background:#ffffff;border-radius:12px;overflow:hidden;
      font-family:-apple-system,BlinkMacSystemFont,'Segoe UI','PingFang SC','Microsoft YaHei',sans-serif;
      color:#1f2937;font-size:14px;line-height:1.6;box-shadow:0 6px 24px rgba(15,23,42,.08);}
.head{background:#0f172a;padding:26px 28px;color:#ffffff;}
.head h1{margin:0 0 6px;font-size:20px;font-weight:600;letter-spacing:.5px;}
.head .meta{font-size:12px;color:#94a3b8;}
.body{padding:24px 28px 8px;}
.idx{width:100%;border-collapse:collapse;margin:0 0 18px;}
.idx td{width:33.3%;padding:12px;background:#f8fafc;border:1px solid #e5e7eb;text-align:center;}
.idx .nm{font-size:12px;color:#64748b;}
.idx .px{font-size:18px;font-weight:600;margin-top:2px;}
.sum{background:#f0f9ff;border-left:4px solid #0284c7;padding:14px 16px;margin:0 0 22px;color:#0c4a6e;font-size:13.5px;}
h2{font-size:15px;margin:24px 0 10px;padding-left:9px;border-left:3px solid #2563eb;color:#0f172a;}
table.tb{width:100%;border-collapse:collapse;font-size:12.5px;}
table.tb th{background:#f1f5f9;color:#475569;font-weight:600;padding:8px 6px;border-bottom:1px solid #e2e8f0;text-align:left;white-space:nowrap;}
table.tb td{padding:8px 6px;border-bottom:1px solid #f1f5f9;vertical-align:top;}
table.tb td.num{text-align:right;font-variant-numeric:tabular-nums;}
.up{color:#c62828;font-weight:600;}
.down{color:#2e7d32;font-weight:600;}
.tag{display:inline-block;padding:1px 7px;border-radius:10px;font-size:11px;background:#eef2ff;color:#4338ca;}
.pos{background:#e8f5e9;color:#1b5e20;}
.warn{background:#fff7ed;color:#9a3412;}
ul.risk{margin:6px 0 0 18px;padding:0;color:#475569;font-size:12.5px;}
ul.risk li{margin-bottom:6px;}
.foot{padding:18px 28px 26px;color:#94a3b8;font-size:11.5px;border-top:1px solid #f1f5f9;}
.badge{display:inline-block;margin-left:8px;padding:1px 8px;border-radius:10px;background:#1e293b;color:#cbd5e1;font-size:11px;}
"""


def _num(v, d=2):
    if v is None:
        return "-"
    try:
        return f"{v:,.{d}f}"
    except Exception:
        return str(v)


def _pct(v, signed=True):
    if v is None:
        return "-"
    return f"{v:+.2f}%" if signed else f"{v:.2f}%"


def _cls(v):
    if v is None:
        return ""
    return "up" if v > 0 else ("down" if v < 0 else "")


def _tag(direction: str) -> str:
    if direction in ("看多", "偏多"):
        return '<span class="tag pos">%s</span>' % direction
    if direction in ("看空", "偏空"):
        return '<span class="tag warn">%s</span>' % direction
    return '<span class="tag">%s</span>' % (direction or "-")


def _zone(z):
    if not z:
        return "-"
    return f"{_num(z[0])} ~ {_num(z[1])}"


def render(snapshot: dict, decision: dict) -> str:
    idx_html = []
    for name, v in snapshot["index"].items():
        idx_html.append(
            "<td><div class='nm'>{nm}</div><div class='px'>{px}</div>"
            "<div class='{cls}' style='font-size:12px'>{pct}</div></td>".format(
                nm=name, px=_num(v.get("price")), cls=_cls(v.get("pct_chg")), pct=_pct(v.get("pct_chg"))
            )
        )

    # 标的评分表
    rows = []
    for it in snapshot["items"]:
        if it.get("error"):
            rows.append(
                f"<tr><td>{it['symbol']}</td><td colspan='5' style='color:#94a3b8'>数据不可用</td></tr>"
            )
            continue
        sc = {s["key"]: s for s in it.get("scores", [])}
        q = it["quote"]
        rows.append(
            "<tr><td><b>{code}</b><br><span style='color:#64748b'>{name}</span></td>"
            "<td class='num'>{px}</td><td class='num {cls}'>{pct}</td>"
            "<td class='num'>{s1}</td><td class='num'>{s2}</td><td class='num'>{s3}</td></tr>".format(
                code=it["symbol"], name=it["name"], px=_num(q.get("price")), cls=_cls(q.get("pct_chg")),
                pct=_pct(q.get("pct_chg")),
                s1=_tag(sc.get("short", {}).get("direction")),
                s2=_tag(sc.get("mid", {}).get("direction")),
                s3=_tag(sc.get("long", {}).get("direction")),
            )
        )

    # 操作建议
    pick_rows = []
    for p in decision.get("picks", []):
        pick_rows.append(
            "<tr><td><b>{code}</b> {name}</td><td>{action}</td><td class='num'>{zone}</td>"
            "<td class='num'>{stop}</td><td class='num'>{target}</td><td class='num'>{w}%</td>"
            "<td style='color:#64748b'>{why}</td></tr>".format(
                code=p.get("code"), name=p.get("name", ""), action=p.get("action", "-"),
                zone=_zone(p.get("zone")), stop=_num(p.get("stop")), target=_num(p.get("target")),
                w=p.get("weight_pct", 0), why=p.get("why", ""),
            )
        )
    if not pick_rows:
        pick_rows.append("<tr><td colspan='7' style='color:#94a3b8'>本期不给出参与标的</td></tr>")

    sh = decision.get("short", {})
    mid = decision.get("mid", {})
    lo = decision.get("long", {})
    total = int(sh.get("position_pct", 0)) + int(mid.get("position_pct", 0)) + int(lo.get("position_pct", 0))
    cash = max(0, 100 - total)
    cap = snapshot["capital"]

    def _matrix(key, label):
        d = decision.get(key, {})
        return (
            "<tr><td><b>{lb}</b></td><td>{dir}</td><td class='num'>{sc}</td>"
            "<td class='num'>{cf}</td><td class='num'>{pos}%</td><td>{st}</td></tr>".format(
                lb=label,
                dir=_tag(d.get("direction", "-")),
                sc=_num(d.get("score"), 2),
                cf=f"{int((d.get('confidence') or 0) * 100)}%",
                pos=d.get("position_pct", 0),
                st=d.get("stance", "-"),
            )
        )

    risks = "".join(f"<li>{r}</li>" for r in decision.get("risks", []))
    src = decision.get("source", "rule")
    src_label = "AI 整理" if str(src).startswith("ai") else "规则引擎"

    html = """<!DOCTYPE html>
<html lang="zh-CN"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
<title>{title}</title><style>{css}</style></head>
<body><div class="wrap"><div class="card">
  <div class="head">
    <h1>A股科技 / 科创50 三周期观察</h1>
    <div class="meta">{time} · {session} · 本金 {capital} 元<span class="badge">{src}</span></div>
  </div>
  <div class="body">
    <table class="idx"><tr>{idx}</tr></table>
    <div class="sum">{summary}</div>

    <h2>三周期方向与仓位</h2>
    <table class="tb">
      <tr><th>期限</th><th>方向</th><th class="num">分数</th><th class="num">置信度</th><th class="num">建议仓位</th><th>操作口径</th></tr>
      {m1}{m2}{m3}
    </table>

    <h2>标的评分</h2>
    <table class="tb">
      <tr><th>标的</th><th class="num">现价</th><th class="num">涨跌</th><th>短线</th><th>中线</th><th>长线</th></tr>
      {rows}
    </table>

    <h2>操作建议（只做多，A股无法做空）</h2>
    <table class="tb">
      <tr><th>标的</th><th>动作</th><th class="num">买入区</th><th class="num">止损</th><th class="num">目标</th><th class="num">仓位</th><th>理由</th></tr>
      {picks}
    </table>

    <h2>仓位分配</h2>
    <table class="tb">
      <tr><th>用途</th><th class="num">占比</th><th class="num">金额(元)</th><th>说明</th></tr>
      <tr><td>短线（1~3日）</td><td class="num">{sh}%</td><td class="num">{sha}</td><td>T+1，次日才能卖</td></tr>
      <tr><td>中线（1~3月）</td><td class="num">{mid}%</td><td class="num">{mida}</td><td>分批，跌破止损减仓</td></tr>
      <tr><td>长线（6~12月）</td><td class="num">{lo}%</td><td class="num">{loa}</td><td>不设硬止损，控制单档金额</td></tr>
      <tr><td><b>现金</b></td><td class="num"><b>{cash}%</b></td><td class="num"><b>{casha}</b></td><td>留给极端回撤</td></tr>
    </table>

    <h2>风险提示</h2>
    <ul class="risk">{risks}</ul>
  </div>
  <div class="foot">
    数据来源：腾讯/新浪公开行情 + akshare 历史K线；指标为程序化计算（25 指标 × 5 周期），结论由{src_label}生成。<br>
    本邮件仅供研究参考，不构成投资建议。A股 T+1，涨跌停可能导致无法成交，请自行决策并控制仓位。
  </div>
</div></div></body></html>""".format(
        title="A股三周期观察",
        css=CSS,
        time=snapshot["generated_at"],
        session=snapshot["session"],
        capital=f"{cap:,}",
        src=src_label,
        idx="".join(idx_html),
        summary=decision.get("summary", ""),
        m1=_matrix("short", "短线 1~3 日"),
        m2=_matrix("mid", "中线 1~3 月"),
        m3=_matrix("long", "长线 6~12 月"),
        rows="".join(rows),
        picks="".join(pick_rows),
        sh=sh.get("position_pct", 0),
        mid=mid.get("position_pct", 0),
        lo=lo.get("position_pct", 0),
        cash=cash,
        sha=f"{cap * int(sh.get('position_pct', 0)) / 100:,.0f}",
        mida=f"{cap * int(mid.get('position_pct', 0)) / 100:,.0f}",
        loa=f"{cap * int(lo.get('position_pct', 0)) / 100:,.0f}",
        casha=f"{cap * cash / 100:,.0f}",
        risks=risks or "<li>无</li>",
        src_label=src_label,
    )
    return html