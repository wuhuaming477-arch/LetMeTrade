# -*- coding: utf-8 -*-
"""小时级交易主流程。

对账（交易所真实持仓）→ 风控闸门 → 宏观/微观快照 → AI 目标持仓决策
→ 硬约束校验 → 下单/平仓/反手 → 落账 → 邮件。

设计为可重复执行：任何一步失败都不会盲目下单；已存在的仓位始终优先保留保护单。
"""

from __future__ import annotations

import datetime as dt
import traceback

from . import (broker as broker_mod, config, datasource, exchange, flows,
               indicators, ledger, mailer, news, prompt, report_html)

ACTION_CN = {"LONG": "做多", "SHORT": "做空", "FLAT": "空仓"}
WEEKDAYS = ["MON", "TUE", "WED", "THU", "FRI", "SAT", "SUN"]


# ---------------------------------------------------------------- 快照

def snapshot() -> dict:
    q = datasource.quote()
    d = datasource.daily()
    h = datasource.hourly()
    m = datasource.m15()
    w = datasource.weekly()
    ind = indicators.analyze(d, h, m, w, q["price"], q["basis"])
    evs = flows.events(3)
    for e in evs:
        e["hours"] = flows.hours_until(e["date"], e["time"])
    return {
        "generated_at": dt.datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
        "today": ledger.today_str(),
        "quote": q,
        "tech": ind,
        "news": news.headlines(),
        "cross": datasource.cross_assets(),
        "flows": {
            "funding": flows.funding_rate(),
            "oi": flows.open_interest(),
            "longshort": flows.long_short(),
            "fng": flows.fear_greed(),
            "dominance": flows.dominance(),
            "onchain": flows.onchain(),
            "taker": flows.taker_ratio(),
            "top": flows.top_ratio(),
            "fundstats": flows.funding_stats(),
            "basis": flows.basis(),
            "events": evs[:12],
        },
    }


# ---------------------------------------------------------------- 风控闸门

def _would_open(current_side: str, target: str) -> bool:
    return target in ("LONG", "SHORT") and target != current_side


def _open_block_reason(cfg: dict, day: dict, position_side: str, target: str,
                       confidence: float, now_ms: int) -> str:
    if not _would_open(position_side, target):
        return ""
    r = cfg["risk"]
    if day.get("halted"):
        return "当日已触发风控停止，禁止开新仓"
    start = float(day.get("start_equity") or 0)
    if start and (float(day.get("realized_pnl") or 0) / start * 100) <= -float(r["daily_loss_limit_pct"]):
        return "当日已实现亏损达到上限，禁止开新仓"
    if int(day.get("opens") or 0) >= int(r["max_trades_per_day"]):
        return f"当日开仓已达 {r['max_trades_per_day']} 次上限"
    last = day.get("last_close_ts")
    if last and now_ms - int(last) < int(r["cooldown_min"]) * 60000:
        return f"平仓冷却中（{r['cooldown_min']} 分钟），暂不开新仓"
    if float(confidence or 0) < 0.4:
        return f"置信度 {confidence} 低于 0.4，不开新仓"
    return ""


def _daily_loss_hit(cfg: dict, day: dict, unrealized: float) -> bool:
    start = float(day.get("start_equity") or 0)
    if start <= 0:
        return False
    pnl = float(day.get("realized_pnl") or 0) + float(unrealized or 0)
    return pnl / start * 100 <= -float(cfg["risk"]["daily_loss_limit_pct"])


# ---------------------------------------------------------------- 主流程

def run(use_mail: bool = True, use_ai: bool = True, force: bool = False) -> dict:
    cfg = config.load()
    if not ledger.acquire_lock():
        return {"error": "已有任务在运行（state/run.lock）", "skipped": True}
    try:
        return _run_inner(cfg, use_mail, use_ai, force)
    except Exception as e:
        tb = traceback.format_exc()
        _log(f"运行失败: {e}\n{tb}")
        res = {"error": str(e), "html": None, "action": "ERROR", "executed": False}
        if use_mail:
            try:
                html = report_html.render_error(cfg, str(e), tb)
                outbox = config.ROOT / "outbox"
                outbox.mkdir(parents=True, exist_ok=True)
                p = outbox / f"error_{dt.datetime.now():%Y%m%d_%H%M}.html"
                p.write_text(html, encoding="utf-8")
                ok, msg = mailer.send_html(f"{cfg['mail']['subject_prefix']}运行失败", html)
                res.update({"html": str(p), "sent": ok, "mail_message": msg})
            except Exception:
                pass
        return res
    finally:
        ledger.release_lock()


def _run_inner(cfg: dict, use_mail: bool, use_ai: bool, force: bool) -> dict:
    now = dt.datetime.now()
    ex = exchange.create()
    has_keys = ex.configured
    trading = has_keys and bool(cfg["execution"].get("live", True)) and not config.env_bool("DRY_RUN")
    account, position, local, sync_events = {}, {"side": "FLAT", "qty": 0}, None, []
    broker = None

    if has_keys:
        broker = broker_mod.Broker(ex, cfg)
        broker.dual = ex.dual_side()
        account = ex.account()
        sync = broker.sync(read_only=not trading)
        position, local, sync_events = sync["position"], sync["local"], sync["events"]
        _log(f"对账: 持仓 {position['side']} {position['qty']} 事件 {len(sync_events)}")

    equity = float(account.get("equity") or 0)
    day = ledger.load_day()
    if equity > 0:
        day = ledger.day_start_equity(equity)
    now_ms = int(now.timestamp() * 1000)

    # 当日亏损硬止损：先平仓，再交给 AI 分析原因
    exec_result: dict = {"executed": False, "kind": "NOOP", "note": ""}
    if trading and broker:
        if _daily_loss_hit(cfg, day, position.get("unrealized")):
            if position["side"] != "FLAT":
                exec_result = broker.close_position("当日亏损达到上限，强制平仓")
                day = ledger.load_day()
                day["halted"] = True
                ledger.save_day(day)
                sync = broker.sync(read_only=not trading)
                position, local = sync["position"], sync["local"]
            else:
                day["halted"] = True
                ledger.save_day(day)

    snap = snapshot()
    snap.update({
        "position": position, "local": local, "account": account,
        "recent_decisions": ledger.recent_decisions(int(cfg["ai"]["recent_decisions"])),
        "recent_trades": ledger.recent_trades(int(cfg["ai"]["recent_trades"])),
        "sync_events": sync_events, "day": day,
        "stats": ledger.stats(7),
    })

    mark = float(position.get("mark") or snap["quote"]["price"])
    snap["mark"] = mark

    plan = prompt.decide(snap, cfg) if use_ai else prompt._flat("已禁用 AI，本轮不交易", snap)
    if not use_ai:
        plan["invalid"] = True
    snap["plan"] = plan

    # 指令无效或 AI 失败：保留现有持仓与保护单，不执行
    if plan.get("invalid"):
        if position["side"] != "FLAT":
            exec_result = {"executed": False, "kind": "HOLD",
                           "note": "指令无效/AI 失败，保留现有持仓与保护单"}
        else:
            exec_result = {"executed": False, "kind": "NOOP",
                           "note": plan.get("reason") or "指令无效"}
    elif trading and broker:
        block = _open_block_reason(cfg, day, position["side"], plan["action"],
                                   plan.get("confidence") or 0, now_ms)
        if block:
            if position["side"] != "FLAT" and plan["action"] == position["side"]:
                exec_result = broker.hold_position(plan, mark)
            elif position["side"] != "FLAT":
                exec_result = {"executed": False, "kind": "HOLD",
                               "note": f"风控阻止开新仓，维持原持仓：{block}"}
            else:
                exec_result = {"executed": False, "kind": "NOOP", "note": block}
        else:
            try:
                exec_result = broker.execute(plan, equity, mark, position["side"])
            except Exception as e:
                exec_result = {"executed": False, "kind": "ERROR",
                               "note": f"执行异常: {e}"}
                _log(f"执行异常: {e}\n{traceback.format_exc()}")
    else:
        note = ("未配置交易所密钥，仅分析未下单" if not has_keys
                else "只读模式（execution.live=false 或 DRY_RUN=1），未下单")
        exec_result = {"executed": False, "kind": "NOOP", "note": note}

    # 执行后刷新真实持仓
    if has_keys:
        try:
            account = ex.account()
            position = ex.position(cfg["symbol"])
            local = ledger.load_position()
        except Exception as e:
            exec_result["refresh_error"] = str(e)

    if exec_result.get("kind") in ("OPEN", "REVERSE") and exec_result.get("executed"):
        day = ledger.load_day()
        day["opens"] = int(day.get("opens") or 0) + 1
        ledger.save_day(day)

    _record_decision(cfg, plan, exec_result, position, account, snap)
    if has_keys:
        try:
            ledger.append_equity({
                "ts": now.isoformat(timespec="seconds"), "equity": account.get("equity"),
                "available": account.get("available"), "unrealized": account.get("unrealized"),
                "position_side": position.get("side"), "qty": position.get("qty"),
                "mark": position.get("mark"),
            })
        except Exception:
            pass

    html = report_html.render_hourly(snap, plan, exec_result, position, local,
                                    account, ledger.stats(7), sync_events)
    outbox = config.ROOT / "outbox"
    outbox.mkdir(parents=True, exist_ok=True)
    path = outbox / f"trade_{now:%Y%m%d_%H%M}.html"
    path.write_text(html, encoding="utf-8")

    subject = _subject(cfg, plan, exec_result, position, account)
    sent, msg = (False, "未发送")
    if use_mail:
        sent, msg = mailer.send_html(subject, html)

    _log(f"决策 {plan['action']} 执行 {exec_result.get('kind')}/{exec_result.get('executed')} "
         f"{exec_result.get('note')} 持仓 {position.get('side')} {position.get('qty')} 邮件 {sent}")

    return {
        "html": str(path), "subject": subject, "action": plan["action"],
        "exec_kind": exec_result.get("kind"), "executed": bool(exec_result.get("executed")),
        "exec_note": exec_result.get("note"), "position": position,
        "local": local, "plan": plan, "account": account,
        "sent": sent, "mail_message": msg, "sync_events": sync_events,
        "source": plan.get("source"),
    }


def _record_decision(cfg, plan, exec_result, position, account, snap) -> None:
    rec = {
        "ts": plan.get("ts") or snap["generated_at"],
        "date": snap["today"],
        "action": plan.get("action"),
        "price": plan.get("price") or snap["quote"]["price"],
        "entry_low": plan.get("entry_low"), "entry_high": plan.get("entry_high"),
        "stop": plan.get("stop"), "tp": plan.get("tp"),
        "leverage": plan.get("leverage"), "risk_pct": plan.get("risk_pct"),
        "confidence": plan.get("confidence"),
        "reason": (plan.get("reason") or "")[:300],
        "memory_applied": (plan.get("memory_applied") or "")[:200],
        "source": plan.get("source"),
        "invalid": bool(plan.get("invalid")),
        "executed": bool(exec_result.get("executed")),
        "exec_kind": exec_result.get("kind"),
        "exec_note": (exec_result.get("note") or "")[:400],
        "equity": account.get("equity"),
        "position_side": position.get("side"),
        "position_qty": position.get("qty"),
        "unrealized": position.get("unrealized"),
        "trade": (exec_result.get("trade") or {}).get("id")
        if isinstance(exec_result.get("trade"), dict) else None,
    }
    ledger.record_decision(rec)


def _subject(cfg, plan, exec_result, position, account) -> str:
    prefix = cfg["mail"]["subject_prefix"] + config.symbol() + " "
    ts = dt.datetime.now().strftime("%m-%d %H:%M")
    kind = exec_result.get("kind")
    if kind in ("OPEN", "REVERSE") and exec_result.get("executed"):
        p = exec_result.get("position") or ledger.load_position() or {}
        action = (p.get("side") or plan["action"])
        return (f"{prefix}{ts} 开{ACTION_CN.get(action, action)} "
                f"{p.get('qty', '-')}{config.unit()} @{p.get('entry', plan.get('price'))} "
                f"{p.get('leverage', plan.get('leverage'))}x")
    if kind == "CLOSE" and exec_result.get("executed"):
        tr = exec_result.get("trade") or {}
        pnl = tr.get("pnl_usdt")
        return f"{prefix}{ts} 平仓 {'+' if (pnl or 0) >= 0 else ''}{pnl} USDT"
    if kind == "ADJUST":
        return f"{prefix}{ts} 调整保护单"
    if position.get("side") != "FLAT":
        up = position.get("unrealized")
        return f"{prefix}{ts} 持有{ACTION_CN.get(position['side'], position['side'])} {up} USDT"
    if exec_result.get("kind") == "ERROR":
        return f"{prefix}{ts} 执行异常"
    return f"{prefix}{ts} 空仓"


def _log(line: str) -> None:
    try:
        p = config.ROOT / "logs" / "trade.log"
        p.parent.mkdir(parents=True, exist_ok=True)
        with open(p, "a", encoding="utf-8") as f:
            f.write(f"[{dt.datetime.now():%Y-%m-%d %H:%M:%S}] {line}\n")
    except Exception:
        pass
