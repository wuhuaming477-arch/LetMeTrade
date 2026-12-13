# -*- coding: utf-8 -*-
"""邮件发送（QQ/163/自定义 SMTP，SSL 465 或 STARTTLS 587）。

.env 键名与 ashare 项目一致，可直接拷贝：
  SMTP_HOST / SMTP_PORT / SMTP_USER / SMTP_PASS / MAIL_FROM / MAIL_TO / MAIL_CC
"""

from __future__ import annotations

import os
import smtplib
from email.header import Header
from email.mime.multipart import MIMEMultipart
from email.mime.text import MIMEText
from email.utils import formataddr

from . import config


def _env(name: str, default: str = "") -> str:
    return (os.getenv(name) or default).strip()


def _split(raw: str) -> list[str]:
    s = raw.replace("；", ",").replace(";", ",").replace("，", ",")
    return [x.strip() for x in s.split(",") if x.strip()]


def recipients() -> list[str]:
    return _split(_env("MAIL_TO"))


def cc_recipients() -> list[str]:
    return _split(_env("MAIL_CC"))


def config_ok() -> tuple[bool, str]:
    config.load()
    missing = [k for k in ("SMTP_USER", "SMTP_PASS", "MAIL_TO") if not _env(k)]
    if missing:
        return False, "缺少环境变量: " + ", ".join(missing)
    return True, "ok"


def send_html(subject: str, html: str) -> tuple[bool, str]:
    ok, reason = config_ok()
    if not ok:
        return False, reason
    host = _env("SMTP_HOST", "smtp.qq.com")
    port = int(_env("SMTP_PORT", "465"))
    user = _env("SMTP_USER")
    password = _env("SMTP_PASS")
    sender = _env("MAIL_FROM", user)

    msg = MIMEMultipart("alternative")
    msg["Subject"] = Header(subject, "utf-8")
    msg["From"] = formataddr(((config.load().get("mail") or {}).get("display_name") or "交易指令", sender))
    msg["To"] = ", ".join(recipients())
    cc = cc_recipients()
    if cc:
        msg["Cc"] = ", ".join(cc)
    msg.attach(MIMEText("请使用支持 HTML 的邮件客户端查看本指令。", "plain", "utf-8"))
    msg.attach(MIMEText(html, "html", "utf-8"))

    try:
        if port == 465:
            server = smtplib.SMTP_SSL(host, port, timeout=25)
        else:
            server = smtplib.SMTP(host, port, timeout=25)
            server.starttls()
        with server:
            server.login(user, password)
            server.send_message(msg)
        return True, f"已发送至 {', '.join(recipients())}" + (f"，抄送 {', '.join(cc)}" if cc else "")
    except Exception as e:
        return False, f"发送失败: {e}"