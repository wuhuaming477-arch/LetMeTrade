# -*- coding: utf-8 -*-
"""命令行入口：小时交易、周报、状态、对账、手动平仓、配置检查。"""

from __future__ import annotations

import argparse
import json
import os

os.environ.setdefault("TQDM_DISABLE", "1")

from . import (ai, broker as broker_mod, config, datasource, engine, exchange,
               ledger, macro, mailer, memory, weekly)


def _out(obj) -> None:
    print(json.dumps(obj, ensure_ascii=False, indent=2, default=str))


def cmd_trade(args) -> int:
    res = engine.run(use_mail=args.mail, use_ai=not args.no_ai)
    if args.json:
        _out(res)
        return 0 if not res.get("error") else 2
    if res.get("skipped"):
        print(res.get("error"))
        return 0
    if res.get("error"):
        print("运行失败: " + str(res["error"]))
        return 2
    if res.get("action") == "MULTI":
        print(f"多币种运行：{', '.join(res.get('symbols') or [])}")
        for r in (res.get("results") or []):
            if r.get("skipped"):
                print(f"- {r.get('symbol')}: 跳过（{r.get('reason')}）")
                continue
            p = r.get("position") or {}
            print(f"- {r.get('symbol')}: 决策 {r.get('action')}｜执行 {r.get('exec_kind')} "
                  f"{r.get('exec_note') or ''}｜持仓 {p.get('side')} {p.get('qty')}")
        return 0
    p = res.get("position") or {}
    print(f"决策 {res['action']}｜执行 {res.get('exec_kind')} {res.get('exec_note') or ''}")
    print(f"持仓 {p.get('side')} {p.get('qty')} 未实现 {p.get('unrealized')} USDT")
    print(f"报告 {res.get('html')}")
    print(f"标题 {res.get('subject')}")
    if args.mail:
        print("邮件: " + ("已发送" if res.get("sent") else str(res.get("mail_message"))))
    return 0


def cmd_weekly(args) -> int:
    res = weekly.run(use_mail=args.mail, use_ai=not args.no_ai)
    if args.json:
        _out(res)
        return 0
    s = res["stats"]
    print(f"{res['week']} 近7天 {s['trades']} 笔｜胜率 {s['win_rate']}%｜"
          f"净盈亏 {s['pnl_usdt']} USDT｜最大回撤 {s['max_drawdown_pct']}%")
    print(f"记忆归并: {res.get('memory_source')}｜覆盖 {res.get('coverage')} 天")
    print(f"报告 {res['html']}")
    if args.mail:
        print("邮件: " + ("已发送" if res["sent"] else str(res.get("mail_message"))))
    return 0


def cmd_symbol(args) -> int:
    cur = config.symbol()
    multi_cfg = config.load().get("multi_symbol", {})
    multi_enabled = bool(multi_cfg.get("enabled", False))
    if not args.name:
        if multi_enabled:
            print(f"多币种模式已启用，最大持仓 {multi_cfg.get('max_positions', 3)} 种")
            print(f"当前活跃品种: {' / '.join(config.SYMBOLS)}")
            print("使用 /symbol <name> 切换单个品种，或使用 /multi_status 查看全部状态")
        else:
            print(f"当前品种 {cur}（{config.unit()}）｜可选 {' / '.join(config.SYMBOLS)}")
        return 0
    pos = ledger.load_position()
    if pos and pos.get("side") in ("LONG", "SHORT") and not args.force:
        print(f"当前还有 {pos.get('side')} 持仓（{pos.get('qty')}），切换品种会让本地记录与交易所错位；"
              f"确认要切请加 --force")
        return 2
    try:
        new = config.set_symbol(args.name)
    except ValueError as e:
        print(str(e))
        return 2
    print(f"已切换 {cur} → {new}（{config.unit()}）")
    return 0


def cmd_status(args) -> int:
    cfg = config.load()
    ex = exchange.create()
    info = {
        "exchange": ex.name,
        "symbol": cfg["symbol"],
        "base": ex.base,
        "keys_configured": ex.configured,
        "demo": bool(getattr(ex, "is_testnet", False)),
        "live_config": cfg["execution"].get("live"),
        "dry_run_env": config.env_bool("DRY_RUN"),
        "trading_mode": cfg.get("_mode") or config.trading_mode(cfg),
        "interval_min": config.interval_min(cfg),
        "allow_flat": config.allow_flat(cfg),
        "compound": bool(cfg["execution"].get("compound")),
        "evolve_each_trade": bool(cfg["execution"].get("evolve_each_trade", True)),
        "entry_mode": str(cfg["execution"].get("entry_mode") or "market").lower(),
        "maker_wait_sec": cfg["execution"].get("maker_wait_sec"),
        "maker_unfilled": cfg["execution"].get("maker_unfilled"),
    }
    if hasattr(ex, "_inst"):
        info["inst_id"] = ex._inst(cfg["symbol"])
    if ex.configured:
        try:
            acct = ex.account()
            pos = ex.position(cfg["symbol"])
            orders = ex.open_orders(cfg["symbol"])
            info.update({
                "account": acct,
                "position": {k: pos.get(k) for k in ("side", "qty", "entry", "mark",
                                                     "unrealized", "leverage", "liq")},
                "open_orders": [
                    {"id": o.get("orderId"), "type": o.get("type"), "side": o.get("side"),
                     "stopPrice": o.get("stopPrice"), "closePosition": o.get("closePosition")}
                    for o in orders
                ],
            })
        except Exception as e:
            info["error"] = str(e)
    info["local_position"] = ledger.load_position()
    info["day"] = ledger.load_day()
    info["stats_7d"] = ledger.stats(7)
    info["memory"] = {
        "principles": memory.PRINCIPLES.exists(),
        "principles_aggressive": memory.PRINCIPLES_AGG.exists(),
        "patterns": memory.PATTERNS.exists(),
        "evolution": memory.EVOLUTION.exists(),
        "lessons": len(list(memory.LESSONS.glob("*.md"))),
    }
    info["review"] = memory.review_state()
    if args.json:
        _out(info)
        return 0
    print(f"交易所 {info['exchange']}{'（模拟盘）' if info['demo'] else ''}"
          f"｜合约 {info.get('inst_id') or info['symbol']}｜接口 {info['base']}"
          f"｜密钥 {'已配置' if ex.configured else '未配置'}"
          f"｜live={info['live_config']} DRY_RUN={info['dry_run_env']}")
    print(f"模式 {info['trading_mode']}｜间隔 {info['interval_min']} 分钟｜"
          f"{'强制开仓' if not info['allow_flat'] else '允许空仓'}｜"
          f"复利 {'开' if info['compound'] else '关'}｜"
          f"逐笔复盘 {'开' if info['evolve_each_trade'] else '关'}"
          f"｜自动复盘胜率 {info['review'].get('win_rate')}%（{info['review'].get('trades', 0)} 笔）")
    print(f"开仓 {('Maker 限价（post-only，等待 ' + str(info['maker_wait_sec']) + 's，未成交' + str(info['maker_unfilled']) + '）') if info['entry_mode'] == 'maker' else '市价 Taker'}"
          f"｜平仓/止损止盈 Taker 市价（触发后按市价成交）")
    acct = info.get("account")
    if acct:
        print(f"权益 {acct['equity']} USDT｜可用 {acct['available']}｜未实现 {acct['unrealized']}")
    pos = info.get("position")
    if pos:
        print(f"持仓 {pos['side']} {pos['qty']} {config.unit()}｜开仓 {pos['entry']}｜标记 {pos['mark']}"
              f"｜未实现 {pos['unrealized']}｜杠杆 {pos['leverage']}x")
    orders = info.get("open_orders") or []
    print(f"交易所挂单 {len(orders)} 个"
          + ("：" + ", ".join(f"{o['type']}@{o['stopPrice']}" for o in orders) if orders else ""))
    loc = info.get("local_position")
    if loc:
        print(f"本地记录 {loc.get('side')} {loc.get('qty')}｜止损 {loc.get('stop')}"
              f"｜止盈 {loc.get('tp')}｜开于 {loc.get('opened_at')}")
    d = info["day"]
    print(f"当日：起始权益 {d.get('start_equity')}｜已实现 {d.get('realized_pnl')}"
          f"｜开仓 {d.get('opens')} 次｜停止 {d.get('halted')}")
    if info.get("error"):
        print("账户查询失败: " + info["error"])
    return 0


def cmd_sync(args) -> int:
    try:
        ex, broker = broker_mod.connect()
    except Exception as e:
        print(str(e))
        return 2
    res = broker.sync(read_only=args.read_only)
    if args.json:
        _out(res)
        return 0
    pos = res["position"]
    print(f"持仓 {pos['side']} {pos['qty']} {config.unit()}｜开仓 {pos['entry']}｜标记 {pos['mark']}")
    for e in res["events"]:
        print(f"- [{e.get('type')}] {e.get('detail') or e.get('reason') or ''}")
    if not res["events"]:
        print("本地与交易所一致，无事件")
    return 0


def cmd_close(args) -> int:
    if not args.yes:
        print("真实平仓需要加 --yes 确认")
        return 2
    try:
        ex, broker = broker_mod.connect()
    except Exception as e:
        print(str(e))
        return 2
    res = broker.close_position(args.reason or "手动平仓")
    if args.json:
        _out(res)
        return 0 if res.get("executed") else 2
    print(res.get("note"))
    tr = res.get("trade")
    if tr:
        print(f"盈亏 {tr.get('pnl_usdt')} USDT（保证金 {tr.get('pnl_pct_margin')}%）")
    return 0 if res.get("executed") else 2


def cmd_history(args) -> int:
    if args.trades:
        _out(ledger.all_trades()[-args.limit:])
    else:
        _out(ledger.recent_decisions(args.limit))
    return 0


def cmd_memory(args) -> int:
    ctx = memory.load_context()
    _out(ctx)
    return 0


def cmd_macro(args) -> int:
    brief = macro.daily_brief(refresh=args.refresh, use_ai=not args.no_ai)
    if args.json:
        _out(brief)
        return 0
    print(f"日期 {brief.get('date')}｜来源 {brief.get('source')}｜"
          f"风险偏好 {brief.get('risk_bias')}｜缓存命中 {brief.get('cached')}")
    print("摘要：" + (brief.get("summary") or "-"))
    for e in (brief.get("events") or [])[:6]:
        print(f"- {e.get('date')} {e.get('time')} [{e.get('region')}] {e.get('title')}"
              f"（{'已公布' if (e.get('hours') or 0) < 0 else '还有'} {abs(e.get('hours') or 0)}h）")
    return 0


def cmd_ai(args) -> int:
    config.load()
    provs = ai._providers()
    if not provs:
        print("未配置 AI_API_KEY / AI_FALLBACK_KEY（检查本目录 .env）")
        return 1
    if args.action == "test":
        ok_any = False
        for p in provs:
            try:
                data = ai._ask_one(p, '只输出 JSON：{"ok": true}', max_tokens=50)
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
        ok2, msg2 = mailer.send_html("AI 自动交易 - SMTP 测试",
                                     "<p>如果你看到这封邮件，SMTP 配置正常。</p>")
        print(msg2)
        return 0 if ok2 else 2
    print(msg if not ok else "SMTP 配置完整")
    cc = mailer.cc_recipients()
    if cc:
        print("抄送: " + ", ".join(cc))
    return 0


def cmd_sources(args) -> int:
    from . import flows, news

    q = datasource.quote()
    print(f"报价命中 {q['source']} 现价 {q['price']}")
    nw = news.headlines(limit=10)
    m = nw.get("mirror") or {}
    print("新闻-国内: " + ("、".join(m.get("国内") or []) or "全部失效"))
    print("新闻-国外: " + ("、".join(m.get("国外") or []) or "全部失效"))
    for name, v in (("资金费率", flows.funding_rate()), ("持仓量", flows.open_interest()),
                    ("多空比", flows.long_short()), ("恐惧贪婪", flows.fear_greed()),
                    ("主导率", flows.dominance()), ("链上", flows.onchain()),
                    ("主动买卖", flows.taker_ratio()), ("大户持仓", flows.top_ratio()),
                    ("费率分位", flows.funding_stats()), ("期现基差", flows.basis())):
        print(f"{name}: {v.get('src', '-') if v else '不可用'}")
    return 0


def cmd_multi_status(args) -> int:
    cfg = config.load()
    multi_cfg = cfg.get("multi_symbol", {})
    multi_enabled = bool(multi_cfg.get("enabled", False))
    max_pos = multi_cfg.get("max_positions", 3)
    if not multi_enabled:
        print("多币种模式未启用")
        print("使用 config.json 启用: 将 multi_symbol.enabled 设为 true")
        return 0
    print(f"多币种模式: 已启用")
    print(f"最大持仓数量: {max_pos}")
    # Get selected symbols from last run
    # Check state for positions
    pos = ledger.load_position()
    print(f"当前持仓: {pos}")
    # Check decisions
    decisions = ledger.recent_decisions(limit=10)
    print(f"最近决策: {len(decisions)} 条")
    # Show configured symbols
    print(f"可用币种: {' / '.join(config.SYMBOLS)}")
    return 0


def cmd_multi(args) -> int:
    cfg = config.load()
    multi_cfg = cfg.get("multi_symbol", {})
    
    if args.enable:
        multi_cfg["enabled"] = True
        cfg["multi_symbol"] = multi_cfg
        config.save(cfg)
        print("多币种模式已启用")
        return 0
    
    if args.disable:
        multi_cfg["enabled"] = False
        cfg["multi_symbol"] = multi_cfg
        config.save(cfg)
        print("多币种模式已禁用")
        return 0
    
    if args.status:
        return cmd_multi_status(args)
    
    # Default: show status
    return cmd_multi_status(args)


def cmd_pending(args) -> int:
    if args.clear:
        ledger.clear_pending()
        print("已清除本地挂单记录")
        return 0
    pend = ledger.load_pending()
    if not pend:
        print("无本地挂单记录")
        return 0
    if args.check:
        try:
            ex, _ = broker_mod.connect()
        except Exception as e:
            print(str(e))
            return 2
        ev = broker_mod.reconcile_pending(ex)
        if ev:
            print(ev.get("detail") or ev.get("type"))
            if args.json:
                _out(ev)
        else:
            print("无本地挂单记录")
        return 0
    print(json.dumps(pend, ensure_ascii=False, indent=2, default=str))
    return 0


def cmd_config(args) -> int:
    cfg = config.load()
    bkey, bsecret = config.binance_creds()
    okey, osecret, opass = config.okx_creds()
    view = dict(cfg)
    view["_secrets"] = {
        "exchange": cfg.get("exchange") or "binance",
        "binance_key": bool(bkey), "binance_secret": bool(bsecret),
        "okx_key": bool(okey), "okx_secret": bool(osecret), "okx_passphrase": bool(opass),
        "okx_demo": config.env_bool("OKX_DEMO"),
        "ai": bool(os.getenv("AI_API_KEY")), "ai_fallback": bool(os.getenv("AI_FALLBACK_KEY")),
        "smtp": bool(os.getenv("SMTP_USER") and os.getenv("SMTP_PASS")),
        "mail_to": bool(os.getenv("MAIL_TO")),
        "base_url": config.env("OKX_BASE") or config.env("BINANCE_FUTURES_BASE")
        or ("demo" if config.env_bool("OKX_DEMO") else
            "testnet" if config.env_bool("BINANCE_TESTNET") else "live"),
        "dry_run": config.env_bool("DRY_RUN"),
    }
    _out(view)
    return 0


def build_parser():
    p = argparse.ArgumentParser(
        prog="aibtc", description="加密货币合约 AI 自动交易（真实持仓 + 真实下单）")
    sub = p.add_subparsers(dest="cmd", required=True)

    s = sub.add_parser("trade", aliases=["hourly"], help="按当前模式执行一次决策与交易（稳健 60 分钟 / 激进 15 分钟）")
    s.add_argument("--mail", action="store_true")
    s.add_argument("--no-ai", action="store_true")
    s.add_argument("--json", action="store_true")
    s.set_defaults(func=cmd_trade)

    s = sub.add_parser("weekly", help="生成 7 天实盘周报并归并记忆")
    s.add_argument("--mail", action="store_true")
    s.add_argument("--no-ai", action="store_true")
    s.add_argument("--json", action="store_true")
    s.set_defaults(func=cmd_weekly)

    s = sub.add_parser("symbol", help="查看或切换交易品种（BTC / ETH）")
    s.add_argument("name", nargs="?", help="BTC / ETH / ETHUSDT")
    s.add_argument("--force", action="store_true", help="持仓中也强制切换")
    s.set_defaults(func=cmd_symbol)

    s = sub.add_parser("multi", help="多币种模式管理（同时持仓多种高流动性/高波动币种）")
    s.add_argument("--enable", action="store_true", help="启用多币种模式")
    s.add_argument("--disable", action="store_true", help="禁用多币种模式")
    s.add_argument("--max-positions", type=int, default=3, help="最大同时持仓数量")
    s.add_argument("--status", action="store_true", help="查看多币种模式状态")
    s.set_defaults(func=cmd_multi)

    s = sub.add_parser("status", help="查看交易所持仓、挂单、当日风控与近7天统计")
    s.add_argument("--json", action="store_true")
    s.set_defaults(func=cmd_status)

    s = sub.add_parser("sync", help="对账并补挂丢失的保护单（不下新仓）")
    s.add_argument("--read-only", action="store_true")
    s.add_argument("--json", action="store_true")
    s.set_defaults(func=cmd_sync)

    s = sub.add_parser("close", help="手动平掉当前持仓（需 --yes）")
    s.add_argument("--yes", action="store_true")
    s.add_argument("--reason", default="手动平仓")
    s.add_argument("--json", action="store_true")
    s.set_defaults(func=cmd_close)

    s = sub.add_parser("history", help="查看决策/成交记录")
    s.add_argument("--trades", action="store_true")
    s.add_argument("--limit", type=int, default=20)
    s.set_defaults(func=cmd_history)

    s = sub.add_parser("memory", help="查看当前注入提示词的记忆内容")
    s.set_defaults(func=cmd_memory)

    s = sub.add_parser("macro", help="查看当天宏观简报（每天只抓一次接口）")
    s.add_argument("--refresh", action="store_true", help="强制重新抓取当天宏观接口")
    s.add_argument("--no-ai", action="store_true", help="跳过 AI 精简，只用规则版摘要")
    s.add_argument("--json", action="store_true")
    s.set_defaults(func=cmd_macro)

    s = sub.add_parser("ai", help="模型通道检查/测试")
    s.add_argument("action", choices=["check", "test"], nargs="?", default="check")
    s.set_defaults(func=cmd_ai)

    s = sub.add_parser("mail", help="邮件配置检查/测试")
    s.add_argument("action", choices=["check", "test"], nargs="?", default="check")
    s.set_defaults(func=cmd_mail)

    s = sub.add_parser("sources", help="行情/新闻数据源存活检查")
    s.set_defaults(func=cmd_sources)

    s = sub.add_parser("pending", help="查看/核对/清除本地 Maker 挂单记录")
    s.add_argument("--check", action="store_true", help="与交易所核对状态并自动清理")
    s.add_argument("--clear", action="store_true", help="直接清除本地记录")
    s.add_argument("--json", action="store_true")
    s.set_defaults(func=cmd_pending)

    s = sub.add_parser("config", help="查看配置与密钥就绪状态（不显示密钥）")
    s.set_defaults(func=cmd_config)
    return p


def main() -> None:
    args = build_parser().parse_args()
    raise SystemExit(args.func(args))
