# -*- coding: utf-8 -*-
"""常驻定时进程：每周一至周五 09:00 / 12:45 生成并发送报告。

启动：
  python -m ashare daemon
只跑一次（用于验证）：
  python -m ashare daemon --once
"""

from __future__ import annotations

import datetime as dt
import os
import subprocess
import time
import traceback

from . import config, daily

LOG_DIR = config.ROOT / "logs"
PID_FILE = LOG_DIR / "daemon.pid"


def log(msg: str) -> None:
    LOG_DIR.mkdir(parents=True, exist_ok=True)
    line = f"[{dt.datetime.now():%Y-%m-%d %H:%M:%S}] {msg}"
    print(line, flush=True)
    with open(LOG_DIR / "daemon.log", "a", encoding="utf-8") as f:
        f.write(line + "\n")


def _hm(t: str) -> dt.time:
    h, m = t.split(":")
    return dt.time(int(h), int(m))


def next_run(cfg: dict, now: dt.datetime | None = None) -> dt.datetime:
    now = now or dt.datetime.now()
    times = sorted(_hm(t) for t in cfg["schedule"]["times"])
    weekdays = set(cfg["schedule"]["weekdays"])
    for d in range(0, 9):
        day = (now + dt.timedelta(days=d)).date()
        if day.weekday() + 1 not in weekdays:
            continue
        for t in times:
            cand = dt.datetime.combine(day, t)
            if cand > now + dt.timedelta(seconds=20):
                return cand
    return now + dt.timedelta(days=1)


def run_once(use_mail: bool = True, use_ai: bool = True) -> dict:
    res = daily.run(use_mail=use_mail, use_ai=use_ai)
    log(
        "指令已生成 {html} | 动作 {action} | 来源 {src} | 邮件 {sent} {msg}".format(
            html=res["html"], action=res.get("action"), src=res["source"],
            sent=res["sent"], msg=res.get("mail_message", "")
        )
    )
    return res


def stop() -> bool:
    """按 pid 文件停掉常驻进程。"""
    if not PID_FILE.exists():
        return False
    try:
        pid = int(PID_FILE.read_text(encoding="utf-8").strip())
    except Exception:
        return False
    try:
        if os.name == "nt":
            subprocess.run(["taskkill", "/PID", str(pid), "/F"], capture_output=True)
        else:
            os.kill(pid, 15)
    except Exception:
        return False
    try:
        PID_FILE.unlink()
    except Exception:
        pass
    return True


def loop(use_mail: bool = True, use_ai: bool = True) -> None:
    LOG_DIR.mkdir(parents=True, exist_ok=True)
    PID_FILE.write_text(str(os.getpid()), encoding="utf-8")
    log("daemon 启动，定时: " + ", ".join(config.load()["schedule"]["times"]))
    try:
        while True:
            cfg = config.load()
            nxt = next_run(cfg)
            log(f"下一次运行: {nxt:%Y-%m-%d %H:%M}")
            while True:
                remain = (nxt - dt.datetime.now()).total_seconds()
                if remain <= 0:
                    break
                time.sleep(min(60, max(1, remain)))
            try:
                run_once(use_mail, use_ai)
            except Exception:
                log("运行失败:\n" + traceback.format_exc())
            # 同一分钟内不重复触发
            time.sleep(90)
    finally:
        try:
            PID_FILE.unlink()
        except Exception:
            pass