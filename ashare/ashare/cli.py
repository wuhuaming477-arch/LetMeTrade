# -*- coding: utf-8 -*-
"""命令行入口。所有命令均为只读，不下单、不连接任何账户。"""

from __future__ import annotations

import argparse
import datetime as dt
import getpass
import json
import os
import sys

# 关闭 akshare 内部 tqdm 进度条，避免污染命令行输出
os.environ.setdefault("TQDM_DISABLE", "1")

from . import __version__, ai, cache, config, daily, datasource, indicators, levels, mailer, pipeline, portfolio, report, score
from . import daemon as daemon_mod


def _json_out(obj) -> None:
    print(json.dumps(obj, ensure_ascii=False, indent=2, default=str))


def _fmt_ts(v) -> str:
    s = str(v or "")
    if len(s) >= 14 and s[:14].isdigit():
        return f"{s[0:4]}-{s[4:6]}-{s[6:8]} {s[8:10]}:{s[10:12]}:{s[12:14]}"
    return s or "-"


def _session(now: dt.datetime | None = None) -> str:
    now = now or dt.datetime.now()
    if now.weekday() >= 5:
        return "休市（周末）"
    t = now.time()
    if dt.time(9, 15) <= t < dt.time(9, 30):
        return "集合竞价"
    if dt.time(9, 30) <= t <= dt.time(11, 30) or dt.time(13, 0) <= t <= dt.time(15, 0):
        return "交易中"
    if dt.time(11, 30) < t < dt.time(13, 0):
        return "午间休市"
    if t < dt.time(9, 15):
        return "开盘前"
    return "已收盘"


def _fail(msg: str, as_json: bool = False) -> int:
    if as_json:
        _json_out({"error": msg})
    else:
        print(f"数据不可用: {msg}")
    return 2


# ---------------------------------------------------------------- 命令实现

def cmd_status(args) -> int:
    cfg = config.load()
    ci = cache.info()
    st = {
        "version": __version__,
        "now": dt.datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
        "session": _session(),
        "sources": ["腾讯行情", "新浪行情", "akshare(新浪历史)"],
        "watchlist_n": len(cfg["watchlist"]),
        "indices_n": len(cfg["indices"]),
        "capital": cfg["capital"],
        "cache_n": len(ci),
        "cache_dir": str(config.CACHE_DIR),
    }
    try:
        q = datasource.quote(cfg["watchlist"][0]) if cfg["watchlist"] else None
        st["last_data"] = _fmt_ts(q.get("time")) if q else None
    except Exception:
        st["last_data"] = None
    st["northbound"] = datasource.northbound()
    if args.json:
        _json_out(st)
    else:
        print(report.render_status(st))
    return 0


def cmd_quote(args) -> int:
    cfg = config.load()
    symbols = args.symbols or (cfg["watchlist"] + cfg["indices"])
    try:
        qs = datasource.quotes(symbols)
    except Exception as e:
        return _fail(str(e), args.json)
    rows = [v for k, v in qs.items()]
    if args.json:
        _json_out(rows)
    else:
        print(report.render_quote(rows))
    return 0


def cmd_market(args) -> int:
    cfg = config.load()
    now = dt.datetime.now()
    try:
        qs = datasource.quotes(cfg["indices"])
    except Exception as e:
        return _fail(str(e), args.json)
    indices = []
    for code in cfg["indices"]:
        q = qs.get(code)
        if q:
            indices.append({
                "symbol": code,
                "name": q.get("name"),
                "price": q.get("price"),
                "pct_chg": q.get("pct_chg"),
                "amount": q.get("amount"),
            })
    m = {
        "now": now.strftime("%Y-%m-%d %H:%M:%S"),
        "session": _session(now),
        "indices": indices,
        "northbound": datasource.northbound(),
    }
    if args.breadth:
        try:
            m["breadth"] = datasource.breadth()
        except Exception as e:
            m["breadth"] = {"available": False, "error": str(e)}
    if args.json:
        _json_out(m)
    else:
        print(report.render_market(m))
    return 0


def cmd_indicators(args) -> int:
    tf_list = [t.strip() for t in args.tf.split(",") if t.strip()]
    sig_map = {}
    for tf in tf_list:
        try:
            sig_map[tf] = indicators.compute(score._tf_df(args.symbol, tf), tf)
        except Exception as e:
            sig_map[tf] = []
            print(f"[{tf}] 不可用: {e}", file=sys.stderr)
    if args.json:
        payload = {"symbol": datasource.display_code(args.symbol), "timeframes": {}}
        for tf, sigs in sig_map.items():
            sc, cov, n = indicators.weighted_score(sigs)
            payload["timeframes"][tf] = {"score": sc, "coverage": cov, "available": n, "indicators": sigs}
        _json_out(payload)
    else:
        print(report.render_indicators(sig_map, args.all))
    return 0


def cmd_levels(args) -> int:
    try:
        lv = levels.analyze(datasource.daily(args.symbol))
    except Exception as e:
        return _fail(str(e), args.json)
    if args.json:
        _json_out(lv)
    else:
        print(report.render_levels(lv))
    return 0


def cmd_advice(args) -> int:
    try:
        a = score.build_advice(args.symbol, args.capital)
    except Exception as e:
        return _fail(str(e), args.json)
    if args.json:
        _json_out(a)
    else:
        print(report.render_advice(a))
    return 0


def cmd_scan(args) -> int:
    cfg = config.load()
    symbols = cfg["watchlist"]
    try:
        qs = datasource.quotes(symbols)
    except Exception as e:
        return _fail(str(e), args.json)

    rows = []
    for sym in symbols:
        try:
            d = datasource.daily(sym)
            sigs = indicators.compute(d, "daily")
            sc, cov, n = indicators.weighted_score(sigs)
            lv = levels.analyze(d)
            q = qs.get(datasource.full_symbol(sym), {})
            vals = {s["key"]: s["value"] for s in sigs}
            rows.append({
                "code": datasource.display_code(sym),
                "name": q.get("name"),
                "price": q.get("price"),
                "pct_chg": q.get("pct_chg"),
                "turnover": q.get("turnover"),
                "score": sc,
                "direction": score.direction(sc),
                "rsi": vals.get("rsi14"),
                "vol_ratio": vals.get("vol_ratio"),
                "dist_high20": vals.get("dist_high20"),
                "atr_pct": lv.get("atr_pct") if lv.get("status") == "ok" else None,
            })
        except Exception:
            rows.append({"code": datasource.display_code(sym), "name": None, "score": None, "direction": "数据不可用"})

    if args.sort == "pct":
        rows.sort(key=lambda r: -(r.get("pct_chg") or -999))
    elif args.sort == "score":
        rows.sort(key=lambda r: -(r.get("score") or -9))
    if args.json:
        _json_out(rows)
    else:
        print(report.render_scan(rows))
    return 0


def cmd_watchlist(args) -> int:
    if args.action == "add":
        ok = config.add(args.symbol)
        print("已加入自选" if ok else "已在自选中")
    elif args.action == "rm":
        ok = config.remove(args.symbol)
        print("已移除" if ok else "不在自选中")
    else:
        cfg = config.load()
        print("\n".join(cfg["watchlist"]) if cfg["watchlist"] else "（空）")
    return 0


def cmd_cache(args) -> int:
    if args.action == "clear":
        n = cache.clear()
        print(f"已清理 {n} 个缓存文件")
    else:
        rows = cache.info()
        if args.json:
            _json_out(rows)
        else:
            print(report.table(["缓存", "大小(KB)", "年龄(秒)"], [[r["name"], r["size_kb"], r["age_sec"]] for r in rows], right_cols=[1, 2]))
    return 0


# ---------------------------------------------------------------- 报告与定时

def cmd_report(args) -> int:
    cfg = config.load()
    try:
        res = pipeline.run(
            cfg,
            use_mail=args.mail,
            out=args.out,
            use_ai=not args.no_ai,
            symbols=args.symbols or None,
            breadth=args.breadth,
        )
    except Exception as e:
        return _fail(str(e), args.json)
    if args.json:
        _json_out(res)
        return 0
    print(f"报告已生成: {res['html']}")
    print(f"结论来源: {res['source']}")
    if args.mail:
        print(res.get("mail_message", "未发送"))
    return 0


def cmd_daemon(args) -> int:
    if args.stop:
        ok = daemon_mod.stop()
        print("已停止 daemon" if ok else "未找到运行中的 daemon")
        return 0
    if args.once:
        res = daemon_mod.run_once(use_mail=not args.no_mail, use_ai=not args.no_ai)
        print(f"报告: {res['html']}  邮件: {res.get('mail_message', '未发送')}")
        return 0
    try:
        daemon_mod.loop(use_mail=not args.no_mail, use_ai=not args.no_ai)
    except KeyboardInterrupt:
        return 130
    return 0


def cmd_mail(args) -> int:
    if args.action == "setup":
        print("QQ邮箱授权码获取路径：QQ邮箱 → 设置 → 账户 → POP3/IMAP/SMTP → 开启服务 → 生成授权码")
        print("（授权码是 16 位字符串，不是 QQ 登录密码）\n")
        user = input("QQ 邮箱地址: ").strip()
        if not user:
            print("邮箱地址不能为空")
            return 1
        pwd = getpass.getpass("SMTP 授权码（输入不显示）: ").strip()
        if not pwd:
            print("授权码不能为空")
            return 1
        to = input(f"收件邮箱（回车默认 {user}）: ").strip() or user
        config.update_env(
            {
                "SMTP_HOST": "smtp.qq.com",
                "SMTP_PORT": "465",
                "SMTP_USER": user,
                "SMTP_PASS": pwd,
                "MAIL_FROM": user,
                "MAIL_TO": to,
            }
        )
        print("\n已写入 .env：", config.ROOT / ".env")
        print("下一步验证：python -m ashare mail test")
        return 0

    if args.action == "pass":
        pwd = getpass.getpass("SMTP 授权码（输入不显示）: ").strip()
        if not pwd:
            print("授权码不能为空")
            return 1
        config.update_env({"SMTP_PASS": pwd})
        ok, msg = mailer.config_ok()
        print("已更新 SMTP_PASS。" + ("配置完整，可执行: python -m ashare mail test" if ok else msg))
        return 0

    ok, msg = mailer.config_ok()
    if args.action == "test":
        if not ok:
            print(msg)
            return 2
        ok2, msg2 = mailer.send_html("A股观测 - SMTP 测试", "<p>如果你看到这封邮件，SMTP 配置正常。</p>", config.load())
        print(msg2)
        return 0 if ok2 else 2
    print(msg if not ok else "SMTP 配置完整（SMTP_USER / SMTP_PASS / MAIL_TO 均已设置）")
    cc = mailer.cc_recipients()
    if cc:
        print("抄送: " + ", ".join(cc))
    return 0


def cmd_ai(args) -> int:
    if args.action == "setup":
        print("Gemini Key: https://aistudio.google.com/apikey")
        print("千问 Key:   阿里云百炼控制台 → API-KEY 管理\n")
        base = input("主通道 base_url（回车用 Gemini）: ").strip() or "https://generativelanguage.googleapis.com/v1beta/openai"
        model_name = input("主通道模型（回车用 gemini-2.5-flash）: ").strip() or "gemini-2.5-flash"
        key = getpass.getpass("主通道 API Key（输入不显示）: ").strip()
        if not key:
            print("主通道 Key 不能为空")
            return 1
        fb_base = input("备用 base_url（回车用千问）: ").strip() or "https://dashscope.aliyuncs.com/compatible-mode/v1"
        fb_model = input("备用模型（回车用 qwen-plus）: ").strip() or "qwen-plus"
        fb_key = getpass.getpass("备用 API Key（回车跳过，输入不显示）: ").strip()
        upd = {
            "AI_BASE_URL": base,
            "AI_MODEL": model_name,
            "AI_API_KEY": key,
            "AI_FALLBACK_BASE_URL": fb_base,
            "AI_FALLBACK_MODEL": fb_model,
        }
        if fb_key:
            upd["AI_FALLBACK_KEY"] = fb_key
        config.update_env(upd)
        print("\n已写入 .env，下一步验证：python -m ashare ai test")
        return 0

    provs = ai._providers()
    if not provs:
        print("未配置 AI_API_KEY / AI_FALLBACK_KEY，报告将使用规则引擎。")
        print("配置：python -m ashare ai setup")
        return 1

    if args.action == "test":
        ok_any = False
        for p in provs:
            try:
                data = ai._ask_one(p, '只输出 JSON：{"ok": true, "msg": "pong"}')
                print(f"[通过] {p['name']} {p['model']} → {data}")
                ok_any = True
            except Exception as e:
                print(f"[失败] {p['name']} {p['model']} → {e}")
        return 0 if ok_any else 2

    for p in provs:
        print(f"{p['name']:9s} {p['model']:20s} {p['base']}")
    return 0


def cmd_pos(args) -> int:
    portfolio.init()
    if args.action == "list":
        pos = portfolio.positions()
        cash = portfolio.cash()
        if getattr(args, "json", False):
            _json_out({"cash": cash, "positions": pos})
            return 0
        if not pos:
            print("当前空仓")
        else:
            qs = datasource.quotes([p["symbol"] for p in pos])
            total = cash
            rows = []
            for p in pos:
                q = qs.get(datasource.full_symbol(p["symbol"]), {})
                price = float(q.get("price") or 0)
                mv = price * p["shares"]
                total += mv
                rows.append((p, q.get("name") or p["name"], price, mv))
            print(f"{'代码':<8}{'名称':<14}{'股数':>8}{'成本':>9}{'现价':>9}{'浮盈':>9}{'市值':>12}{'可卖':>8}")
            for p, name, price, mv in rows:
                pnl = (price / p["cost"] - 1) * 100 if p["cost"] else 0
                print(f"{p['symbol']:<8}{name:<14}{p['shares']:>8.0f}{p['cost']:>9.3f}{price:>9.3f}"
                      f"{pnl:>8.2f}%{mv:>12,.0f}{p['sellable']:>8.0f}")
            print(f"\n持仓市值 {sum(r[3] for r in rows):,.2f} ｜ 现金 {cash:,.2f} ｜ 总资产 {total:,.2f}")
        return 0

    if args.action == "set":
        if len(args.values) < 4:
            print("用法: ashare pos set <代码> <名称> <股数> <成本> [买入日期YYYY-MM-DD]")
            return 1
        code, name = args.values[0], args.values[1]
        shares, cost = float(args.values[2]), float(args.values[3])
        buy_date = args.values[4] if len(args.values) > 4 else None
        portfolio.set_position(code, name, shares, cost, buy_date)
        print(f"已设置 {code} {name} {shares:.0f}股 成本{cost}")
        return 0

    if args.action == "rm":
        if not args.values:
            print("用法: ashare pos rm <代码>")
            return 1
        portfolio.remove_position(args.values[0])
        print(f"已移除 {args.values[0]}")
        return 0

    if args.action == "cash":
        if not args.values:
            print(f"当前现金 {portfolio.cash():,.2f}")
            return 0
        portfolio.set_cash(float(args.values[0]))
        print(f"现金已设为 {float(args.values[0]):,.2f}")
        return 0

    print("用法: ashare pos list|set|rm|cash")
    return 1


def cmd_daily(args) -> int:
    res = daily.run(use_mail=args.mail, use_ai=not args.no_ai, out=args.out)
    if getattr(args, "json", False):
        _json_out(res)
        return 0
    print(f"指令: {res['action']}  来源: {res['source']}")
    print(f"报告: {res['html']}")
    print(f"邮件标题: {res['subject']}")
    if res["sent"]:
        print("邮件已发送")
    elif args.mail:
        print("邮件发送失败:", res.get("mail_message"))
    return 0


# ---------------------------------------------------------------- 参数解析

def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(
        prog="ashare",
        description="A 股只读观测 CLI：行情、指标、支撑阻力、三周期建议（不下单）",
    )
    p.add_argument("--version", action="version", version=f"ashare {__version__}")
    sub = p.add_subparsers(dest="cmd", required=True)

    s = sub.add_parser("status", help="数据源与缓存状态")
    s.add_argument("--json", action="store_true")
    s.set_defaults(func=cmd_status)

    s = sub.add_parser("quote", help="实时行情（默认自选股+指数）")
    s.add_argument("symbols", nargs="*")
    s.add_argument("--json", action="store_true")
    s.set_defaults(func=cmd_quote)

    s = sub.add_parser("market", help="大盘指数/情绪")
    s.add_argument("--breadth", action="store_true", help="拉取全市场涨跌家数（较慢）")
    s.add_argument("--json", action="store_true")
    s.set_defaults(func=cmd_market)

    s = sub.add_parser("indicators", help="技术指标（多周期）")
    s.add_argument("symbol")
    s.add_argument("--tf", default="30m,60m,daily", help="30m,60m,daily,weekly,monthly")
    s.add_argument("--all", action="store_true", help="显示全部指标")
    s.add_argument("--json", action="store_true")
    s.set_defaults(func=cmd_indicators)

    s = sub.add_parser("levels", help="支撑/阻力/ATR/区间")
    s.add_argument("symbol")
    s.add_argument("--json", action="store_true")
    s.set_defaults(func=cmd_levels)

    s = sub.add_parser("advice", help="三周期方向与买卖点/仓位建议")
    s.add_argument("symbol")
    s.add_argument("--capital", type=float, default=None, help="本金（元），默认取配置")
    s.add_argument("--json", action="store_true")
    s.set_defaults(func=cmd_advice)

    s = sub.add_parser("scan", help="自选股批量扫描（日线）")
    s.add_argument("--sort", choices=["pct", "score"], default="score")
    s.add_argument("--json", action="store_true")
    s.set_defaults(func=cmd_scan)

    s = sub.add_parser("watchlist", help="自选股管理")
    s.add_argument("action", choices=["list", "add", "rm"], nargs="?", default="list")
    s.add_argument("symbol", nargs="?")
    s.set_defaults(func=cmd_watchlist)

    s = sub.add_parser("cache", help="缓存管理")
    s.add_argument("action", choices=["info", "clear"], nargs="?", default="info")
    s.add_argument("--json", action="store_true")
    s.set_defaults(func=cmd_cache)

    s = sub.add_parser("report", help="生成三周期 HTML 报告（可发邮件）")
    s.add_argument("--mail", action="store_true", help="生成后通过 SMTP 发送")
    s.add_argument("--out", default=None, help="HTML 输出路径")
    s.add_argument("--no-ai", action="store_true", help="不调用模型，只用规则引擎")
    s.add_argument("--breadth", action="store_true", help="附带全市场涨跌家数（较慢）")
    s.add_argument("--symbols", nargs="*", help="覆盖默认篮子")
    s.add_argument("--json", action="store_true")
    s.set_defaults(func=cmd_report)

    s = sub.add_parser("daily", help="每日唯一交易指令（结算→采集→AI→HTML→邮件）")
    s.add_argument("--mail", action="store_true", help="生成后发送邮件")
    s.add_argument("--no-ai", action="store_true", help="不调用模型，只用规则引擎")
    s.add_argument("--out", default=None, help="HTML 输出路径")
    s.add_argument("--json", action="store_true")
    s.set_defaults(func=cmd_daily)

    s = sub.add_parser("pos", help="真实持仓账本（SQLite）")
    s.add_argument("action", choices=["list", "set", "rm", "cash"], nargs="?", default="list")
    s.add_argument("values", nargs="*", help="set: 代码 名称 股数 成本 [买入日期]｜rm: 代码｜cash: 金额")
    s.add_argument("--json", action="store_true")
    s.set_defaults(func=cmd_pos)

    s = sub.add_parser("daemon", help="常驻定时任务（09:00 / 12:45）")
    s.add_argument("--once", action="store_true", help="立即跑一次后退出")
    s.add_argument("--stop", action="store_true", help="停止后台常驻进程")
    s.add_argument("--no-mail", action="store_true", help="只生成 HTML 不发邮件")
    s.add_argument("--no-ai", action="store_true")
    s.set_defaults(func=cmd_daemon)

    s = sub.add_parser("mail", help="邮件配置检查/测试")
    s.add_argument("action", choices=["check", "test", "setup", "pass"], nargs="?", default="check")
    s.set_defaults(func=cmd_mail)

    s = sub.add_parser("ai", help="模型通道检查/测试/配置（主+备）")
    s.add_argument("action", choices=["check", "test", "setup"], nargs="?", default="check")
    s.set_defaults(func=cmd_ai)
    return p


def main() -> None:
    try:
        sys.stdout.reconfigure(errors="replace")
    except Exception:
        pass
    args = build_parser().parse_args()
    if args.cmd == "watchlist":
        if args.action in ("add", "rm") and not args.symbol:
            print("请提供股票代码")
            raise SystemExit(1)
    try:
        raise SystemExit(args.func(args))
    except KeyboardInterrupt:
        raise SystemExit(130)