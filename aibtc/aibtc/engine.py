# -*- coding: utf-8 -*-
"""Trading loop: hourly/15m.

Flow: sync real position -> daily-loss guard -> snapshot/macro/flows -> AI target plan
-> hard risk validation -> execute/adjust -> record -> email.

Idempotent: lock prevents overlap; existing position is always protected first.
"""
from __future__ import annotations

import datetime as dt
import time
import traceback

from . import (broker as broker_mod, config, datasource, exchange, flows,
               indicators, ledger, macro, mailer, memory, news, prompt, report_html, risk, universe)

ACTION_CN = {"LONG": "做多", "SHORT": "做空", "FLAT": "空仓"}
WEEKDAYS = ["MON", "TUE", "WED", "THU", "FRI", "SAT", "SUN"]


def snapshot(light: bool = False) -> dict:
    q = datasource.quote()
    d = datasource.daily()
    h = datasource.hourly()
    m = datasource.m15()
    w = datasource.weekly()
    q.setdefault("basis", 0.0)
    ind = indicators.analyze(d, h, m, w, q["price"], q.get("basis", 0.0))
    # Macro brief: fetched once per day, reused same day.
    brief = macro.daily_brief()
    if light:
        fl = {
            "funding": flows.funding_rate(), "taker": flows.taker_ratio(),
            "top": flows.top_ratio(), "basis": flows.basis(),
            "fundstats": flows.funding_stats(),
        }
        return {
            "generated_at": dt.datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
            "today": ledger.today_str(), "symbol": config.symbol(),
            "quote": q, "tech": ind,
            "news": news.headlines(limit=5), "cross": {}, "flows": fl,
            "macro": brief,
        }
    return {
        "generated_at": dt.datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
        "today": ledger.today_str(),
        "symbol": config.symbol(),
        "quote": q,
        "tech": ind,
        "news": news.headlines(),
        "cross": brief.get("cross") or {},
        "flows": {
            "funding": flows.funding_rate(),
            "oi": flows.open_interest(),
            "longshort": flows.long_short(),
            "fng": flows.fear_greed(),
            "dominance": flows.dominance(),
            "onchain": flows.onchain(),
            "taker": flows.taker_ratio(),
            "top": flows.top_ratio(),
            "basis": flows.basis(),
            "fundstats": flows.funding_stats(),
        },
        "macro": brief,
    }


def _log(line: str) -> None:
    try:
        p = config.ROOT / "logs" / "trade.log"
        p.parent.mkdir(parents=True, exist_ok=True)
        with open(p, "a", encoding="utf-8") as f:
            f.write(f"[{dt.datetime.now():%Y-%m-%d %H:%M:%S}] {line}\n")
    except Exception:
        pass


def _would_open(current_side: str, target: str) -> bool:
    return target in ("LONG", "SHORT") and target != current_side


def _open_block_reason(cfg: dict, day: dict, position_side: str, target: str,
                       confidence: float, now_ms: int) -> str:
    if not _would_open(position_side, target):
        return ""
    r = cfg["risk"]
    if day.get("halted"):
        return "daily circuit breaker hit, no new position"
    start_eq = float(day.get("start_equity") or 0)
    if start_eq and (float(day.get("realized_pnl") or 0) / start_eq * 100) <= -float(r["daily_loss_limit_pct"]):
        return "daily realized loss limit hit"
    if int(day.get("opens") or 0) >= int(r["max_trades_per_day"]):
        return f"max trades per day reached ({r['max_trades_per_day']})"
    cd = int(r["cooldown_min"] or 0)
    last = day.get("last_close_ts")
    if cd > 0 and last:
        elapsed = int(time.time() * 1000) - int(last)
        if 0 <= elapsed < cd * 60000:
            return f"cooldown active, retry in {cd - elapsed // 60000} min"
    forced = config.is_aggressive(cfg) and not config.allow_flat(cfg)
    min_conf = float((cfg.get("aggressive") or {}).get("min_confidence", 0.25) if config.is_aggressive(cfg) else 0.35)
    if not forced and float(confidence or 0) < min_conf:
        return f"confidence {confidence} below {min_conf}, skip new position"
    return ""


def _daily_loss_hit(cfg: dict, day: dict, unrealized: float) -> bool:
    start = float(day.get("start_equity") or 0)
    if not start:
        return False
    realized = float(day.get("realized_pnl") or 0)
    limit = float(cfg["risk"]["daily_loss_limit_pct"])
    # realized loss hard stop; unrealized also guarded
    if (realized / start * 100) <= -limit:
        return True
    if ((realized + float(unrealized or 0)) / start * 100) <= -limit * 1.5:
        return True
    return False


def _record_decision(cfg, plan, exec_result, position, account, snap) -> None:
    rec = {
        "ts": plan.get("ts") or snap["generated_at"],
        "date": snap["today"],
        "symbol": config.symbol(),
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
        "trade": (exec_result.get("trade") or {}).get("id") if isinstance(exec_result.get("trade"), dict) else None,
    }
    ledger.record_decision(rec)
    ledger.append_equity({
        "ts": rec["ts"], "date": rec["date"], "symbol": rec["symbol"],
        "equity": account.get("equity"), "available": account.get("available"),
        "unrealized": position.get("unrealized"), "price": rec["price"],
        "action": rec["action"], "executed": rec["executed"],
    })


def run(use_mail: bool = True, use_ai: bool = True, force: bool = False) -> dict:
    cfg = config.load()
    if not ledger.acquire_lock():
        return {"error": "already running (state/run.lock)", "skipped": True}
    try:
        return _run_inner(cfg, use_mail, use_ai, force)
    except Exception as e:
        tb = traceback.format_exc()
        _log(f"run failed: {e}\n{tb}")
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
    # 先与交易所核对遗留的 Maker 挂单记录，避免过期记录卡住选币/误以为仍有挂单。
    try:
        _ex0 = exchange.create()
        if _ex0.configured:
            _pev = broker_mod.reconcile_pending(_ex0, cfg)
            if _pev:
                _log(f"pending reconcile: {_pev.get('type')} {_pev.get('detail')}")
    except Exception as e:
        _log(f"pending reconcile failed: {e}")
    # If local state has an open position or pending entry, manage that symbol first (do not orphan it).
    try:
        import json as _json
        _pp = config.ROOT / "state" / "position.json"
        if _pp.exists():
            _pl = _json.loads(_pp.read_text(encoding="utf-8"))
            _psym = config._norm_symbol(_pl.get("symbol"))
            if _psym and float(_pl.get("qty") or 0) > 0:
                config.set_runtime_symbol(_psym)
                cfg["symbol"] = _psym
        _pend = ledger.load_pending()
        if _pend:
            _pendsym = config._norm_symbol(_pend.get("symbol"))
            if _pendsym:
                config.set_runtime_symbol(_pendsym)
                cfg["symbol"] = _pendsym
    except Exception:
        pass

    # Determine which symbols to trade
    multi_cfg = config.load().get("multi_symbol", {})
    multi_enabled = bool(cfg.get("multi_symbol", {}).get("enabled", False) and multi_cfg.get("enabled", False))
    
    if multi_enabled:
        # Multi-symbol mode: get all selected symbols
        ex = exchange.create()
        has_keys = ex.configured
        trading = has_keys and bool(cfg["execution"].get("live", True)) and not config.env_bool("DRY_RUN")
        
        # Pick symbols for this run
        pick_result = universe.pick(ex, cfg)
        selected_symbols = pick_result.get("selected", [config.symbol()])
        
        # If current position exists, ensure it's included
        try:
            import json as _json
            _pp = config.ROOT / "state" / "position.json"
            if _pp.exists():
                _pl = _json.loads(_pp.read_text(encoding="utf-8"))
                _psym = config._norm_symbol(_pl.get("symbol"))
                if _psym and float(_pl.get("qty") or 0) > 0 and _psym not in selected_symbols:
                    selected_symbols.insert(0, _psym)
        except Exception:
            pass
        
        account, position, local, sync_events = {}, {}, None, []
        broker = None
        
        # Process each selected symbol
        all_results = []
        for sym in selected_symbols:
            # Set runtime symbol for this iteration
            config.set_runtime_symbol(sym)
            cfg["symbol"] = sym

            # Pre-check data availability; skip symbols with no usable data
            # instead of aborting the whole multi-symbol run.
            try:
                datasource.quote(sym)
                datasource.bars("15m", 60, symbol=sym)
                datasource.bars("1h", 60, symbol=sym)
            except Exception as e:
                _log(f"multi: skip {sym} ({e})")
                all_results.append({"symbol": sym, "skipped": True,
                                    "reason": f"data unavailable: {e}"[:200]})
                continue


            # Initialize per-symbol state
            sym_has_keys = has_keys
            sym_account, sym_position, sym_local, sym_sync_events = {}, {"side": "FLAT", "qty": 0}, None, []
            sym_broker = None
            
            # Daily self-tuning of trading env params based on win rate / PnL.
            tune_result = None
            try:
                from . import tuner as _tuner
                tune_result = _tuner.tune()
                if tune_result and not tune_result.get("skipped"):
                    _log(f"tuner: mode={tune_result.get('mode')} changed={len((tune_result.get('changed') or {}))}")
                    # reload config so tuned env applies this run
                    cfg = config.load()
                    mode = config.trading_mode(cfg)
                    agg = config.is_aggressive(cfg)
            except Exception as e:
                _log(f"tuner failed: {e}")

            if sym_has_keys:
                sym_broker = broker_mod.Broker(ex, cfg, symbol=config.symbol())
                sym_broker.dual = ex.dual_side()
                sym_account = ex.account()
                sym_sync = sym_broker.sync(read_only=not trading)
                sym_position, sym_local, sym_sync_events = sym_sync["position"], sym_sync["local"], sym_sync["events"]
                pending = sym_sync.get("pending")
                _log(f"sync: pos {sym_position['side']} {sym_position['qty']} pending {bool(pending)} events {len(sym_sync_events)}")
            else:
                sym_position = {"side": "FLAT", "qty": 0}
                sym_local = None
                sym_sync_events = []

            equity = float(sym_account.get("equity") or 0)
            day = ledger.load_day()
            if equity > 0:
                day = ledger.day_start_equity(equity)
            now_ms = int(now.timestamp() * 1000)

            # Daily loss hard stop: close first, then still let AI analyze.
            exec_result: dict = {"executed": False, "kind": "NOOP", "note": ""}
            if trading and sym_broker:
                if _daily_loss_hit(cfg, day, sym_position.get("unrealized")):
                    if sym_position["side"] != "FLAT":
                        exec_result = sym_broker.close_position("daily loss limit hit, force close")
                        day = ledger.load_day()
                        day["halted"] = True
                        ledger.save_day(day)
                        sym_sync = sym_broker.sync(read_only=not trading)
                        sym_position, sym_local, sym_sync_events = sym_sync["position"], sym_sync["local"], sym_sync["events"]
                    else:
                        day["halted"] = True
                        ledger.save_day(day)
                        if ledger.load_pending():
                            exec_result = sym_broker.cancel_pending("daily loss limit hit, cancel pending entry")
                        else:
                            exec_result = {"executed": False, "kind": "HALTED", "note": "daily loss limit hit"}

            agg = config.is_aggressive(cfg)
            snap = snapshot(light=agg)
            snap["position"] = sym_position
            snap["account"] = sym_account
            # Store universe info for this symbol
            snap["universe"] = {"symbol": sym, "reason": "multi-mode", "candidates": []}

            ctx = memory.load_context(cfg)
            plan = prompt.decide(snap, cfg)
            plan = prompt.sanitize(plan, snap, cfg)

            # Dynamic compounding risk based on equity growth vs day-start baseline.
            if plan.get("action") in ("LONG", "SHORT"):
                try:
                    plan["risk_pct"] = risk.compound_risk(
                        float(plan.get("risk_pct") or cfg["risk"]["risk_pct_per_trade"]),
                        equity, float(day.get("start_equity") or equity or 0),
                        factor=1.0,
                        cap=max(float(cfg["risk"]["risk_pct_per_trade"]), 1.0) * 2.5,
                    )
                except Exception:
                    pass

            # Hard gate before opening a new position.
            if trading and sym_broker:
                block = _open_block_reason(cfg, day, sym_position["side"], plan["action"],
                                           plan.get("confidence") or 0, now_ms)
                if block and _would_open(sym_position["side"], plan["action"]):
                    exec_result = {"executed": False, "kind": "BLOCKED", "note": block}
                else:
                    mark = float(sym_position.get("mark") or snap["quote"]["price"])
                    exec_result = sym_broker.execute(plan, equity, mark, sym_position["side"])

            # After execution, refresh position for report/record.
            if has_keys:
                try:
                    sync2 = ex.position(config.symbol())
                    if sync2:
                        sym_position = sync2
                    sym_account = ex.account() or sym_account
                except Exception:
                    pass

            # Persist day counters on successful open.
            if exec_result.get("executed") and exec_result.get("kind") in ("OPEN", "REVERSE"):
                day = ledger.load_day()
                day["opens"] = int(day.get("opens") or 0) + 1
                day["last_open_ts"] = int(time.time() * 1000)
                if equity > 0 and not day.get("start_equity"):
                    day["start_equity"] = equity
                ledger.save_day(day)
            # On close, store cooldown anchor.
            if exec_result.get("executed") and exec_result.get("kind") in ("CLOSE", "REVERSE"):
                day = ledger.load_day()
                day["last_close_ts"] = int(time.time() * 1000)
                # realized pnl tracked in ledger.record_trade; keep day file lightweight
                ledger.save_day(day)

            _record_decision(cfg, plan, exec_result, sym_position, sym_account, snap)

            # Per-trade review (aggressive evolution): after a real close, review immediately.
            review = None
            trade = exec_result.get("trade") if isinstance(exec_result.get("trade"), dict) else None
            if trade and exec_result.get("kind") in ("CLOSE", "REVERSE") and exec_result.get("executed"):
                try:
                    # attach symbol for memory review context
                    trade.setdefault("symbol", config.symbol())
                    review = memory.review_trade(trade, use_ai=use_ai)
                    _log(f"trade review win_rate={((review.get('state') or {}).get('win_rate'))} src={review.get('source')}")  # noqa: E501
                except Exception as e:
                    review = {"error": str(e)}

            # Render + send mail.
            html_path = None
            sent = False
            mail_msg = ""
            try:
                html = report_html.render_trade(cfg, snap, plan, exec_result, sym_position, sym_account, day, ctx, review=review)
                outbox = config.ROOT / "outbox"
                outbox.mkdir(parents=True, exist_ok=True)
                html_path = outbox / f"trade_{now:%Y%m%d_%H%M}.html"
                html_path.write_text(html, encoding="utf-8")
                if use_mail:
                    subject = cfg["mail"]["subject_prefix"] + config.symbol() + " " + plan.get("action", "?")
                    sent, mail_msg = mailer.send_html(subject, html)
            except Exception as e:
                mail_msg = f"report/mail failed: {e}"
                _log(mail_msg)

            _log(f"decision {plan.get('action')} exec {exec_result.get('kind')}/{exec_result.get('executed')} symbol {config.symbol()} pos {sym_position.get('side')} {sym_position.get('qty')} mail {sent}")
            
            all_results.append({
                "symbol": sym,
                "action": plan.get("action"),
                "executed": bool(exec_result.get("executed")),
                "exec_kind": exec_result.get("kind"),
                "exec_note": exec_result.get("note"),
                "position": sym_position,
            })
        
        # Return combined results for all symbols
        return {
            "action": "MULTI",
            "symbols": selected_symbols,
            "results": all_results,
            "error": None,
        }
    else:
        # Single symbol mode - original logic
        # If local state has an open position or pending entry, manage that symbol first (do not orphan it).
        try:
            import json as _json
            _pp = config.ROOT / "state" / "position.json"
            if _pp.exists():
                _pl = _json.loads(_pp.read_text(encoding="utf-8"))
                _psym = config._norm_symbol(_pl.get("symbol"))
                if _psym and float(_pl.get("qty") or 0) > 0:
                    config.set_runtime_symbol(_psym)
                    cfg["symbol"] = _psym
            _pend = ledger.load_pending()
            if _pend:
                _pendsym = config._norm_symbol(_pend.get("symbol"))
                if _pendsym:
                    config.set_runtime_symbol(_pendsym)
                    cfg["symbol"] = _pendsym
        except Exception:
            pass
        ex = exchange.create()
        has_keys = ex.configured
        trading = has_keys and bool(cfg["execution"].get("live", True)) and not config.env_bool("DRY_RUN")
        account, position, local, sync_events = {}, {"side": "FLAT", "qty": 0}, None, []
        broker = None

        # Daily self-tuning of trading env params based on win rate / PnL.
        tune_result = None
        try:
            from . import tuner as _tuner
            tune_result = _tuner.tune()
            if tune_result and not tune_result.get("skipped"):
                _log(f"tuner: mode={tune_result.get('mode')} changed={len((tune_result.get('changed') or {}))}")
                # reload config so tuned env applies this run
                cfg = config.load()
                mode = config.trading_mode(cfg)
                agg = config.is_aggressive(cfg)
        except Exception as e:
            _log(f"tuner failed: {e}")

        if has_keys:
            broker = broker_mod.Broker(ex, cfg, symbol=config.symbol())
            broker.dual = ex.dual_side()
            account = ex.account()
            sync = broker.sync(read_only=not trading)
            position, local, sync_events = sync["position"], sync["local"], sync["events"]
            pending = sync.get("pending")
            _log(f"sync: pos {position['side']} {position['qty']} pending {bool(pending)} events {len(sync_events)}")
            # Dynamic symbol selection (only when flat and no pending entry order).
            snap_universe = {"symbol": config.symbol(), "reason": "not-picked", "candidates": []}
            if pending:
                snap_universe = {"symbol": config.symbol(), "reason": "keep-current-pending-order",
                                 "candidates": [], "selected": config.symbol()}
                broker = broker_mod.Broker(ex, cfg, symbol=config.symbol())
                broker.dual = ex.dual_side()
            else:
              try:
                pick = universe.pick(ex, cfg, current_symbol=config.symbol(), position_side=position.get("side", "FLAT"))
                cands = [pick.get("symbol")] + [c.get("symbol") for c in (pick.get("candidates") or [])]
                chosen = None
                for cand in cands:
                    cand = config._norm_symbol(cand)
                    if not cand:
                        continue
                    try:
                        # validate data availability before switching
                        config.set_runtime_symbol(cand)
                        datasource.quote(cand)
                        datasource.bars("15m", 60, symbol=cand)
                        datasource.bars("1h", 60, symbol=cand)
                        chosen = cand
                        break
                    except Exception as e:
                        _log(f"universe: skip {cand} ({e})")
                        continue
                cur = config._norm_symbol(pick.get("current") or config.symbol())
                # restore then apply
                # ensure we end on chosen or original
                original = (local.get("symbol") if isinstance(local, dict) else None) or cfg.get("symbol") or "BTCUSDT"
                original = config._norm_symbol(original) or "BTCUSDT"
                target = chosen or original
                if not chosen:
                    config.set_runtime_symbol(original)
                    target = original
                    pick["reason"] = (pick.get("reason") or "") + ";fallback-original-no-data"
                if target != config.symbol():
                    config.set_runtime_symbol(target)
                if target != (config._norm_symbol(cfg.get("symbol")) or original) and position.get("side", "FLAT") == "FLAT":
                    _log(f"universe: use {target} ({pick.get('reason','')})")
                    broker = broker_mod.Broker(ex, cfg, symbol=target)
                    broker.dual = ex.dual_side()
                    sync = broker.sync(read_only=not trading)
                    position, local, sync_events = sync["position"], sync["local"], sync["events"]
                    pending = sync.get("pending")
                else:
                    # keep current but ensure broker matches
                    config.set_runtime_symbol(target)
                    broker = broker_mod.Broker(ex, cfg, symbol=target)
                snap_universe = pick
                snap_universe["selected"] = target
              except Exception as e:
                config.set_runtime_symbol(cfg.get("symbol") or "BTCUSDT")
                broker = broker_mod.Broker(ex, cfg, symbol=config.symbol())
                snap_universe = {"symbol": config.symbol(), "reason": f"pick_failed:{e}", "candidates": []}
        else:
            snap_universe = {"symbol": config.symbol(), "reason": "no-keys", "candidates": []}

    equity = float(account.get("equity") or 0)
    day = ledger.load_day()
    if equity > 0:
        day = ledger.day_start_equity(equity)
    now_ms = int(now.timestamp() * 1000)

    # Daily loss hard stop: close first, then still let AI analyze.
    exec_result: dict = {"executed": False, "kind": "NOOP", "note": ""}
    if trading and broker:
        if _daily_loss_hit(cfg, day, position.get("unrealized")):
            if position["side"] != "FLAT":
                exec_result = broker.close_position("daily loss limit hit, force close")
                day = ledger.load_day()
                day["halted"] = True
                ledger.save_day(day)
                sync = broker.sync(read_only=not trading)
                position, local, sync_events = sync["position"], sync["local"], sync["events"]
            else:
                day["halted"] = True
                ledger.save_day(day)
                if ledger.load_pending():
                    exec_result = broker.cancel_pending("daily loss limit hit, cancel pending entry")
                else:
                    exec_result = {"executed": False, "kind": "HALTED", "note": "daily loss limit hit"}

    agg = config.is_aggressive(cfg)
    snap = snapshot(light=agg)
    snap["position"] = position
    snap["account"] = account
    snap["universe"] = snap_universe

    ctx = memory.load_context(cfg)
    plan = prompt.decide(snap, cfg)
    plan = prompt.sanitize(plan, snap, cfg)

    # Dynamic compounding risk based on equity growth vs day-start baseline.
    if plan.get("action") in ("LONG", "SHORT"):
        try:
            plan["risk_pct"] = risk.compound_risk(
                float(plan.get("risk_pct") or cfg["risk"]["risk_pct_per_trade"]),
                equity, float(day.get("start_equity") or equity or 0),
                factor=1.0,
                cap=max(float(cfg["risk"]["risk_pct_per_trade"]), 1.0) * 2.5,
            )
        except Exception:
            pass

    # Hard gate before opening a new position.
    if trading and broker:
        block = _open_block_reason(cfg, day, position["side"], plan["action"],
                                   plan.get("confidence") or 0, now_ms)
        if block and _would_open(position["side"], plan["action"]):
            exec_result = {"executed": False, "kind": "BLOCKED", "note": block}
        else:
            mark = float(position.get("mark") or snap["quote"]["price"])
            exec_result = broker.execute(plan, equity, mark, position["side"])

    # After execution, refresh position for report/record.
    if has_keys:
        try:
            sync2 = ex.position(config.symbol())
            if sync2:
                position = sync2
            account = ex.account() or account
        except Exception:
            pass

    # Persist day counters on successful open.
    if exec_result.get("executed") and exec_result.get("kind") in ("OPEN", "REVERSE"):
        day = ledger.load_day()
        day["opens"] = int(day.get("opens") or 0) + 1
        day["last_open_ts"] = int(time.time() * 1000)
        if equity > 0 and not day.get("start_equity"):
            day["start_equity"] = equity
        ledger.save_day(day)
    # On close, store cooldown anchor.
    if exec_result.get("executed") and exec_result.get("kind") in ("CLOSE", "REVERSE"):
        day = ledger.load_day()
        day["last_close_ts"] = int(time.time() * 1000)
        # realized pnl tracked in ledger.record_trade; keep day file lightweight
        ledger.save_day(day)

    _record_decision(cfg, plan, exec_result, position, account, snap)

    # Per-trade review (aggressive evolution): after a real close, review immediately.
    review = None
    trade = exec_result.get("trade") if isinstance(exec_result.get("trade"), dict) else None
    if trade and exec_result.get("kind") in ("CLOSE", "REVERSE") and exec_result.get("executed"):
        try:
            # attach symbol for memory review context
            trade.setdefault("symbol", config.symbol())
            review = memory.review_trade(trade, use_ai=use_ai)
            _log(f"trade review win_rate={((review.get('state') or {}).get('win_rate'))} src={review.get('source')}")
        except Exception as e:
            review = {"error": str(e)}

    # Render + send mail.
    html_path = None
    sent = False
    mail_msg = ""
    try:
        html = report_html.render_trade(cfg, snap, plan, exec_result, position, account, day, ctx, review=review)
        outbox = config.ROOT / "outbox"
        outbox.mkdir(parents=True, exist_ok=True)
        html_path = outbox / f"trade_{now:%Y%m%d_%H%M}.html"
        html_path.write_text(html, encoding="utf-8")
        if use_mail:
            subject = cfg["mail"]["subject_prefix"] + config.symbol() + " " + plan.get("action", "?")
            sent, mail_msg = mailer.send_html(subject, html)
    except Exception as e:
        mail_msg = f"report/mail failed: {e}"
        _log(mail_msg)

    _log(f"decision {plan.get('action')} exec {exec_result.get('kind')}/{exec_result.get('executed')} "
         f"symbol {config.symbol()} pos {position.get('side')} {position.get('qty')} mail {sent}")
    return {
        "action": plan.get("action"),
        "symbol": config.symbol(),
        "executed": bool(exec_result.get("executed")),
        "exec_kind": exec_result.get("kind"),
        "exec_note": exec_result.get("note"),
        "price": snap["quote"]["price"],
        "position": position,
        "account": account,
        "html": str(html_path) if html_path else None,
        "sent": sent,
        "mail_message": mail_msg,
        "subject": (cfg["mail"]["subject_prefix"] + config.symbol() + " " + plan.get("action", "?")) if 'cfg' in locals() else '',
        "plan": plan,
        "events": sync_events,
        "universe": snap_universe,
        "tuner": tune_result,
        "error": None,
    }
