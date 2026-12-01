# services/email_service.py
"""
Simple SMTP email sender.
Supports plain text + HTML body + file attachments.
All config comes from config.py / .env.
"""
from __future__ import annotations

import smtplib
import ssl
from email.mime.application import MIMEApplication
from email.mime.multipart import MIMEMultipart
from email.mime.text import MIMEText
from typing import List, Optional, Tuple

from config import (
    REPORT_EMAIL_FROM,
    REPORT_EMAIL_PASSWORD,
    REPORT_EMAIL_SMTP_HOST,
    REPORT_EMAIL_SMTP_PORT,
    REPORT_EMAIL_USE_TLS,
    REPORT_EMAIL_USERNAME,
)


def send_email(
    to: List[str],
    subject: str,
    body_html: str,
    body_text: Optional[str] = None,
    attachments: Optional[List[Tuple[str, bytes, str]]] = None,
) -> dict:
    """
    Send an email via SMTP.

    Args:
        to          : list of recipient email addresses
        subject     : email subject line
        body_html   : HTML body (shown in modern email clients)
        body_text   : plain-text fallback (optional)
        attachments : list of (filename, file_bytes, mime_type) tuples

    Returns:
        {"ok": True} on success
        {"ok": False, "error": "..."} on failure
    """
    if not to:
        return {"ok": False, "error": "No recipients specified"}

    sender = REPORT_EMAIL_FROM or REPORT_EMAIL_USERNAME
    if not sender:
        return {"ok": False, "error": "REPORT_EMAIL_FROM / REPORT_EMAIL_USERNAME not configured in .env"}

    if not REPORT_EMAIL_USERNAME or not REPORT_EMAIL_PASSWORD:
        return {"ok": False, "error": "REPORT_EMAIL_USERNAME / REPORT_EMAIL_PASSWORD not configured in .env"}

    # Build message
    msg = MIMEMultipart("mixed")
    msg["From"]    = sender
    msg["To"]      = ", ".join(to)
    msg["Subject"] = subject

    # Attach body (alternative: plain + html)
    alt = MIMEMultipart("alternative")
    if body_text:
        alt.attach(MIMEText(body_text, "plain", "utf-8"))
    alt.attach(MIMEText(body_html, "html", "utf-8"))
    msg.attach(alt)

    # Attach files
    for filename, file_bytes, mime_type in (attachments or []):
        part = MIMEApplication(file_bytes, Name=filename)
        part["Content-Disposition"] = f'attachment; filename="{filename}"'
        part["Content-Type"] = f"{mime_type}; name=\"{filename}\""
        msg.attach(part)

    try:
        if REPORT_EMAIL_USE_TLS:
            context = ssl.create_default_context()
            with smtplib.SMTP(REPORT_EMAIL_SMTP_HOST, REPORT_EMAIL_SMTP_PORT, timeout=30) as server:
                server.ehlo()
                server.starttls(context=context)
                server.ehlo()
                server.login(REPORT_EMAIL_USERNAME, REPORT_EMAIL_PASSWORD)
                server.sendmail(sender, to, msg.as_bytes())
        else:
            with smtplib.SMTP_SSL(
                REPORT_EMAIL_SMTP_HOST, REPORT_EMAIL_SMTP_PORT,
                context=ssl.create_default_context(), timeout=30
            ) as server:
                server.login(REPORT_EMAIL_USERNAME, REPORT_EMAIL_PASSWORD)
                server.sendmail(sender, to, msg.as_bytes())

        print(f"[EMAIL] Sent '{subject}' to {to}")
        return {"ok": True}

    except Exception as e:
        print(f"[EMAIL] Failed to send '{subject}': {e}")
        return {"ok": False, "error": str(e)}
