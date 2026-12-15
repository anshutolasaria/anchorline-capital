"""Sending mail over Gmail SMTP.

One function, one job. The app password is read from the environment and never
logged; a failure here is recorded and reported, but never allowed to stop a
trading cycle — the committee would rather the system keep trading and miss a
report than stop trading because a mail server was slow.
"""
from __future__ import annotations

import smtplib
import ssl
from email.message import EmailMessage
from email.utils import formataddr, formatdate, make_msgid

from .config import redact, settings

SMTP_HOST = "smtp.gmail.com"
SMTP_PORT = 587


def send(subject: str, body_text: str, body_html: str | None = None,
         to: str | None = None, in_reply_to: str | None = None) -> tuple[bool, str]:
    """Send one message. Returns (ok, detail); never raises."""
    s = settings()
    try:
        s.require("gmail_address", "gmail_app_password")
    except RuntimeError as exc:
        return False, str(exc)

    recipient = to or s.report_to
    msg = EmailMessage()
    msg["Subject"] = subject
    msg["From"] = formataddr(("Anchorline Pilot", s.gmail_address))
    msg["To"] = recipient
    msg["Date"] = formatdate(localtime=True)
    msg["Message-ID"] = make_msgid(domain="anchorline.pilot")
    if in_reply_to:
        msg["In-Reply-To"] = in_reply_to
        msg["References"] = in_reply_to
    msg.set_content(body_text)
    if body_html:
        msg.add_alternative(body_html, subtype="html")

    try:
        ctx = ssl.create_default_context()
        with smtplib.SMTP(SMTP_HOST, SMTP_PORT, timeout=45) as server:
            server.starttls(context=ctx)
            server.login(s.gmail_address, s.gmail_app_password)
            server.send_message(msg)
        return True, f"sent to {recipient}"
    except Exception as exc:
        return False, redact(f"{type(exc).__name__}: {exc}")[:500]
