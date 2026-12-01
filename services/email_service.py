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
    cc: Optional[List[str]] = None,
) -> dict:
    """
    Send an email via SMTP.

    Args:
        to          : list of recipient email addresses
        subject     : email subject line
        body_html   : HTML body (shown in modern email clients)
        body_text   : plain-text fallback (optional)
        attachments : list of (filename, file_bytes, mime_type) tuples
        cc          : list of CC email addresses (optional)

    Returns:
        {"ok": True} on success
        {"ok": False, "error": "..."} on failure
    """
    if not to:
        return {"ok": False, "error": "No recipients specified"}

    sender = REPORT_EMAIL_FROM or REPORT_EMAIL_USERNAME
    if not sender:
        return {
            "ok": False,
            "error": "REPORT_EMAIL_FROM / REPORT_EMAIL_USERNAME not configured in .env",
        }

    if not REPORT_EMAIL_USERNAME or not REPORT_EMAIL_PASSWORD:
        return {
            "ok": False,
            "error": "REPORT_EMAIL_USERNAME / REPORT_EMAIL_PASSWORD not configured in .env",
        }

    # Build message
    msg = MIMEMultipart("mixed")
    msg["From"] = sender
    msg["To"] = ", ".join(to)
    msg["Subject"] = subject

    # Add CC header if provided
    cc_list = [e.strip() for e in (cc or []) if e.strip()]
    if cc_list:
        msg["Cc"] = ", ".join(cc_list)

    # All recipients (To + CC) for sendmail
    all_recipients = list(to) + cc_list

    # Attach body (alternative: plain + html)
    alt = MIMEMultipart("alternative")
    if body_text:
        alt.attach(MIMEText(body_text, "plain", "utf-8"))
    alt.attach(MIMEText(body_html, "html", "utf-8"))
    msg.attach(alt)

    # Attach files
    for filename, file_bytes, mime_type in attachments or []:
        part = MIMEApplication(file_bytes, Name=filename)
        part["Content-Disposition"] = f'attachment; filename="{filename}"'
        part["Content-Type"] = f'{mime_type}; name="{filename}"'
        msg.attach(part)

    try:
        if REPORT_EMAIL_USE_TLS:
            context = ssl.create_default_context()
            with smtplib.SMTP(
                REPORT_EMAIL_SMTP_HOST, REPORT_EMAIL_SMTP_PORT, timeout=30
            ) as server:
                server.ehlo()
                server.starttls(context=context)
                server.ehlo()
                server.login(REPORT_EMAIL_USERNAME, REPORT_EMAIL_PASSWORD)
                server.sendmail(sender, all_recipients, msg.as_bytes())
        else:
            with smtplib.SMTP_SSL(
                REPORT_EMAIL_SMTP_HOST,
                REPORT_EMAIL_SMTP_PORT,
                context=ssl.create_default_context(),
                timeout=30,
            ) as server:
                server.login(REPORT_EMAIL_USERNAME, REPORT_EMAIL_PASSWORD)
                server.sendmail(sender, all_recipients, msg.as_bytes())

        print(
            f"[EMAIL] Sent '{subject}' to {to}" + (f" cc={cc_list}" if cc_list else "")
        )
        return {"ok": True}

    except Exception as e:
        print(f"[EMAIL] Failed to send '{subject}': {e}")
        return {"ok": False, "error": str(e)}


def send_email_sendgrid(
    to: List[str],
    subject: str,
    body_html: str,
    body_text: Optional[str] = None,
    attachments: Optional[List[Tuple[str, bytes, str]]] = None,
    cc: Optional[List[str]] = None,
) -> dict:
    """
    Send an email via SendGrid Web API.

    Args:
        to          : list of recipient email addresses
        subject     : email subject line
        body_html   : HTML body (shown in modern email clients)
        body_text   : plain-text fallback (optional)
        attachments : list of (filename, file_bytes, mime_type) tuples
        cc          : list of CC email addresses (optional)

    Returns:
        {"ok": True} on success
        {"ok": False, "error": "..."} on failure
    """
    import base64
    import requests
    from config import (
        REPORT_EMAIL_SENDGRID_API_KEY,
        REPORT_EMAIL_SENDGRID_FROM_EMAIL,
        REPORT_EMAIL_FROM,
        REPORT_EMAIL_USERNAME,
    )

    if not to:
        return {"ok": False, "error": "No recipients specified"}

    if not REPORT_EMAIL_SENDGRID_API_KEY:
        return {"ok": False, "error": "SendGrid API key not configured"}

    sender = (
        REPORT_EMAIL_SENDGRID_FROM_EMAIL or REPORT_EMAIL_FROM or REPORT_EMAIL_USERNAME
    )
    if not sender:
        return {
            "ok": False,
            "error": "Sender email not configured (REPORT_EMAIL_SENDGRID_FROM_EMAIL/REPORT_EMAIL_FROM/REPORT_EMAIL_USERNAME)",
        }

    url = "https://api.sendgrid.com/v3/mail/send"
    headers = {
        "Authorization": f"Bearer {REPORT_EMAIL_SENDGRID_API_KEY}",
        "Content-Type": "application/json",
    }

    personalization = {
        "to": [{"email": email.strip()} for email in to if email.strip()],
        "subject": subject,
    }

    cc_list = [email.strip() for email in (cc or []) if email.strip()]
    if cc_list:
        personalization["cc"] = [{"email": email} for email in cc_list]

    content = []
    if body_text:
        content.append({"type": "text/plain", "value": body_text})
    content.append({"type": "text/html", "value": body_html})

    payload = {
        "personalizations": [personalization],
        "from": {"email": sender},
        "content": content,
    }
    print("====================>", REPORT_EMAIL_SENDGRID_API_KEY)

    if attachments:
        sg_attachments = []
        for filename, file_bytes, mime_type in attachments:
            b64_content = base64.b64encode(file_bytes).decode("utf-8")
            sg_attachments.append(
                {
                    "content": b64_content,
                    "filename": filename,
                    "type": mime_type,
                    "disposition": "attachment",
                }
            )
        payload["attachments"] = sg_attachments

    try:
        response = requests.post(url, json=payload, headers=headers, timeout=30)
        # SendGrid API returns status 202 Accepted on success
        if response.status_code in (200, 201, 202):
            print(
                f"[SENDGRID] Sent '{subject}' to {to}"
                + (f" cc={cc_list}" if cc_list else "")
            )
            return {"ok": True}
        else:
            err_msg = f"Status {response.status_code}: {response.text}"
            print(f"[SENDGRID] Failed to send '{subject}': {err_msg}")
            return {"ok": False, "error": err_msg}
    except Exception as e:
        print(f"[SENDGRID] Error sending '{subject}': {e}")
        return {"ok": False, "error": str(e)}


def send_email_aws_ses(
    to: List[str],
    subject: str,
    body_html: str,
    body_text: Optional[str] = None,
    attachments: Optional[List[Tuple[str, bytes, str]]] = None,
    cc: Optional[List[str]] = None,
) -> dict:
    """
    Send an email via AWS SES.

    Args:
        to          : list of recipient email addresses
        subject     : email subject line
        body_html   : HTML body
        body_text   : plain-text fallback (optional)
        attachments : list of (filename, file_bytes, mime_type) tuples
        cc          : list of CC email addresses (optional)

    Returns:
        {"ok": True} on success
        {"ok": False, "error": "..."} on failure
    """

    import boto3
    from email.message import EmailMessage

    from config import (
        AWS_SES_ACCESS_KEY_ID,
        AWS_SES_SECRET_ACCESS_KEY,
        AWS_SES_REGION,
        AWS_SES_FROM_EMAIL,
    )

    if not to:
        return {"ok": False, "error": "No recipients specified"}

    sender = AWS_SES_FROM_EMAIL

    if not sender:
        return {
            "ok": False,
            "error": "Sender email not configured (REPORT_EMAIL_AWS_SES_FROM_EMAIL/REPORT_EMAIL_FROM/REPORT_EMAIL_USERNAME)",
        }

    try:
        ses = boto3.client(
            "ses",
            region_name=AWS_SES_REGION,
            aws_access_key_id=AWS_SES_ACCESS_KEY_ID,
            aws_secret_access_key=AWS_SES_SECRET_ACCESS_KEY,
        )

        msg = EmailMessage()
        msg["Subject"] = subject
        msg["From"] = sender
        msg["To"] = ", ".join([email.strip() for email in to if email.strip()])

        cc_list = [email.strip() for email in (cc or []) if email.strip()]
        if cc_list:
            msg["Cc"] = ", ".join(cc_list)

        # Plain text fallback
        msg.set_content(
            body_text or "Please view this email in an HTML-compatible email client."
        )

        # HTML version
        msg.add_alternative(body_html, subtype="html")

        # Attachments
        if attachments:
            for filename, file_bytes, mime_type in attachments:
                maintype, subtype = mime_type.split("/", 1)
                msg.add_attachment(
                    file_bytes,
                    maintype=maintype,
                    subtype=subtype,
                    filename=filename,
                )

        response = ses.send_raw_email(
            Source=sender,
            Destinations=to + cc_list,
            RawMessage={"Data": msg.as_bytes()},
        )

        print(
            f"[AWS SES] Sent '{subject}' to {to}"
            + (f" cc={cc_list}" if cc_list else "")
        )
        print(f"Message ID: {response['MessageId']}")

        return {
            "ok": True,
            "message_id": response["MessageId"],
        }

    except Exception as e:
        print(f"[AWS SES] Error sending '{subject}': {e}")
        return {
            "ok": False,
            "error": str(e),
        }
