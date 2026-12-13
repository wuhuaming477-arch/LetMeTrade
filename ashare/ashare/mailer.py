# -*- coding: utf-8 -*-
"""邮件发送（QQ/163/自定义 SMTP 均适用，SSL 465 或 STARTTLS 587）。

需要的环境变量（写在项目根目录 .env）：
  SMTP_HOST  smtp.qq.com
  SMTP_PORT  465
  SMTP_USER  你的QQ邮箱
  SMTP_PASS  QQ邮箱“授权码”（不是登录密码）
  MAIL_FROM  可选，默认同 SMTP_USER
  MAIL_TO    收件人，多个用英文逗号分隔
  MAIL_CC    抄送人，多个用英文逗号分隔（可留空）
"""

from __future__ import annotations

import os
import smtplib
from email.header import Header
from email.mime.multipart import MIMEMultipart
from email.mime.text import MIMEText
from email.utils import formataddr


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
    missing = [k for k in ("SMTP_USER", "SMTP_PASS", "MAIL_TO") if not _env(k)]
    if missing:
        return False, "缺少环境变量: " + ", ".join(missing)
    return True, "ok"


def send_html(subject: str, html: str, cfg: dict | None = None) -> tuple[bool, str]:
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
    msg["From"] = formataddr(("A股观测", sender))
    msg["To"] = ", ".join(recipients())
    cc = cc_recipients()
    if cc:
        msg["Cc"] = ", ".join(cc)
    msg.attach(MIMEText("请使用支持 HTML 的邮件客户端查看本报告。", "plain", "utf-8"))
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