# -*- coding: utf-8 -*-
"""命令行入口：行情、每日指令、复盘、配置检查。"""

from __future__ import annotations

import argparse
import json
import os

# 关闭 akshare 内部进度条
os.environ.setdefault("TQDM_DISABLE", "1")

from . import ai, config, daily, datasource, ledger, mailer, review


def _out(obj) -> None:
    print(json.dumps(obj, ensure_ascii=False, indent=2, default=str))


def cmd_quote(args) -> int:
    q = datasource.quote()
    if args.json:
        _out(q)
        return 0
    print(f"BTCUSDT  现价 {q['price']}  24h开盘 {q['prev_close']}  高 {q['high']} 低 {q['low']}")
    print(f"数据时间 {q['time']} ｜ 基差 {q['basis']:+.2f}（K线基准 {q['gc_price']:.2f}）｜ 源 {q['source']}")
    if q.get("mirror_errors"):
        print("镜像明细: " + " | ".join(q["mirror_errors"]))
    return 0


def cmd_daily(args) -> int:
    res = daily.run(use_mail=args.mail, use_ai=not args.no_ai, out=args.out)
    if args.json:
        _out(res)
        return 0
    print(f"方向: {res['action']}  来源: {res['source']}  结算: {res['settled']} 笔")
    print(f"报告: {res['html']}")
    print(f"标题: {res['subject']}")
    if args.mail:
        print("邮件: " + ("已发送" if res["sent"] else str(res.get("mail_message"))))
    return 0


def cmd_review(args) -> int:
    res = review.run(use_mail=args.mail, out=args.out)
    if args.json:
        _out(res)
        return 0
    if not res.get("html"):
        print(res.get("reason"))
        return 0
    wins, cov = review.windows()
    print(f"账本覆盖 {cov} 天，统计窗口: {', '.join(str(w['days']) for w in wins)}")
    for w in wins:
        s = w["stats"]
        print(f"  近{w['label']}: 指令{s['issued']} 成交{s['traded']} 胜{s['won']} 负{s['lost']} "
              f"胜率{s['win_rate']}% 累计{s['total_pnl_pct']}%")
    print(f"报告: {res['html']}")
    if args.mail:
        print("邮件: " + ("已发送" if res["sent"] else str(res.get("mail_message"))))
    return 0


def cmd_ai(args) -> int:
    config.load()  # 先加载 .env，否则 .env 里的 Key 读不到，会误报“未配置”
    provs = ai._providers()
    if not provs:
        print("未配置 AI_API_KEY / AI_FALLBACK_KEY（检查本目录 .env）")
        return 1
    if args.action == "test":
        ok_any = False
        for p in provs:
            try:
                data = ai._ask_one(p, '只输出 JSON：{"ok": true}')
                print(f"[通过] {p['name']} {p['model']} → {data}")
                ok_any = True
            except Exception as e:
                print(f"[失败] {p['name']} {p['model']} → {e}")
        return 0 if ok_any else 2
    for p in provs:
        print(f"{p['name']:9s} {p['model']:22s} {p['base']}")
    return 0


def cmd_mail(args) -> int:
    ok, msg = mailer.config_ok()
    if args.action == "test":
        if not ok:
            print(msg)
            return 2
        ok2, msg2 = mailer.send_html("比特币指令 - SMTP 测试", "<p>如果你看到这封邮件，SMTP 与抄送配置正常。</p>")
        print(msg2)
        return 0 if ok2 else 2
    print(msg if not ok else "SMTP 配置完整")
    cc = mailer.cc_recipients()
    if cc:
        print("抄送: " + ", ".join(cc))
    return 0


def cmd_sources(args) -> int:
    """检查行情与新闻镜像的存活情况。"""
    from . import flows, news

    q = datasource.quote()
    print(f"报价命中: {q['source']}  现价 {q['price']}")
    nw = news.headlines(limit=10)
    m = nw.get("mirror") or {}
    print("新闻-国内: " + ("、".join(m.get("国内") or []) or "全部失效"))
    print("新闻-国外: " + ("、".join(m.get("国外") or []) or "全部失效"))
    if m.get("失败"):
        print("失败明细: " + " | ".join(m["失败"]))
    for name, v in (("资金费率", flows.funding_rate()), ("持仓量", flows.open_interest()),
                    ("多空比", flows.long_short()), ("恐惧贪婪", flows.fear_greed()),
                    ("主导率", flows.dominance())):
        print(f"{name}: {v.get('src', '-') if v else '不可用'} {v if args.verbose else ''}".rstrip())
    return 0


def build_parser():
    p = argparse.ArgumentParser(prog="btc", description="比特币日内交易指令（只给建议，不自动下单）")
    sub = p.add_subparsers(dest="cmd", required=True)

    s = sub.add_parser("quote", help="BTCUSDT 现价与基差")
    s.add_argument("--json", action="store_true")
    s.set_defaults(func=cmd_quote)

    s = sub.add_parser("daily", help="生成今日唯一指令（可发邮件）")
    s.add_argument("--mail", action="store_true")
    s.add_argument("--no-ai", action="store_true")
    s.add_argument("--out", default=None)
    s.add_argument("--json", action="store_true")
    s.set_defaults(func=cmd_daily)

    s = sub.add_parser("review", help="复盘：7天/30天/365天胜率")
    s.add_argument("--mail", action="store_true")
    s.add_argument("--out", default=None)
    s.add_argument("--json", action="store_true")
    s.set_defaults(func=cmd_review)

    s = sub.add_parser("history", help="查看指令账本")
    s.add_argument("--limit", type=int, default=20)
    s.set_defaults(func=lambda a: (_out(ledger.load()[-a.limit:]), 0)[1])

    s = sub.add_parser("ai", help="模型通道检查/测试")
    s.add_argument("action", choices=["check", "test"], nargs="?", default="check")
    s.set_defaults(func=cmd_ai)

    s = sub.add_parser("mail", help="邮件配置检查/测试")
    s.add_argument("action", choices=["check", "test"], nargs="?", default="check")
    s.set_defaults(func=cmd_mail)

    s = sub.add_parser("sources", help="行情/新闻镜像存活检查")
    s.add_argument("--verbose", action="store_true")
    s.set_defaults(func=cmd_sources)
    return p


def main() -> None:
    args = build_parser().parse_args()
    raise SystemExit(args.func(args))