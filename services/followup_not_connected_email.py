# services/followup_not_connected_email.py
"""
Customer emails for follow-up (CLM) calls, sent to `contacts.email`:

- "not_connected": the call failed and it was the LAST attempt of the day (the
  retry was pushed to a later IST date by finalize_followup_from_exotel_status).
- "connected": the call connected successfully (customer spoke).

- Sent at most once per follow-up stage row (user_call_logs.id) per kind,
  guarded by the followup_not_connected_emails / followup_connected_emails
  tables, so duplicate finalize calls (Exotel webhook + WS close + queue
  reconcile) never send twice.
- Stages without a template are skipped.

Env:
    FOLLOWUP_NOT_CONNECTED_EMAIL_ENABLED   1 to enable not-connected emails (default 0)
    FOLLOWUP_CONNECTED_EMAIL_ENABLED       1 to enable connected emails (default 0)
    FOLLOWUP_NOT_CONNECTED_EMAIL_TEST_TO   if set, every email (both kinds) goes
                                           here instead of the customer (testing)
    FOLLOWUP_NOT_CONNECTED_EMAIL_CC        optional comma-separated CC (both kinds)
    FOLLOWUP_EMAIL_DAY7_ATTACHMENT_PATH    installation guide to attach (7-day)
    FOLLOWUP_EMAIL_CONNECTED_DAY7_ATTACHMENT_PATH  attachments for the 7-day connected email
    FOLLOWUP_EMAIL_DAY45_ATTACHMENT_PATH   PIS book + FAQ guide (45-day); paths
                                           are comma-separated for several files
    FOLLOWUP_EMAIL_COMMUNITY_IMAGE_URL     public URL of the WhatsApp/Instagram
                                           community image (optional)
"""

from __future__ import annotations

import mimetypes
import os
import re
import threading
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

from services.db_mysql import DB_ENABLED, _get_conn
from services.email_service import send_email, send_email_aws_ses, send_email_sendgrid

_TEMPLATE_DIR = Path(__file__).resolve().parent.parent / "templates" / "emails"

# call_number_type -> template (7 / 45 / 90 / 180).
STAGE_TEMPLATES: Dict[int, Dict[str, str]] = {
    7: {
        "subject": "7 Days CLM Not Connected",
        "file": "followup_not_connected_day7.html",
        "attachment_env": "FOLLOWUP_EMAIL_DAY7_ATTACHMENT_PATH",
    },
    45: {
        "subject": "45 Days CLM Not Connected",
        "file": "followup_not_connected_day45.html",
        "attachment_env": "FOLLOWUP_EMAIL_DAY45_ATTACHMENT_PATH",
    },
    90: {
        "subject": "90 Days CLM Not Connected",
        "file": "followup_not_connected_day90.html",
    },
    180: {
        "subject": "We Tried Reaching You – CorelDRAW Customer Follow-up",
        "file": "followup_not_connected_day180.html",
    },
}

# Successful (connected) call templates.
CONNECTED_STAGE_TEMPLATES: Dict[int, Dict[str, str]] = {
    7: {
        "subject": "7 Days CLM Connected",
        "file": "followup_connected_day7.html",
        "attachment_env": "FOLLOWUP_EMAIL_CONNECTED_DAY7_ATTACHMENT_PATH",
    },
    45: {
        "subject": "45 Days CLM Connected",
        "file": "followup_connected_day45.html",
        "attachment_env": "FOLLOWUP_EMAIL_DAY45_ATTACHMENT_PATH",
    },
    90: {
        "subject": "90 Days CLM Connected",
        "file": "followup_connected_day90.html",
    },
    180: {
        "subject": "Follow-up on Your CorelDRAW Graphics Suite License",
        "file": "followup_connected_day180.html",
    },
}

KINDS: Dict[str, Dict[str, Any]] = {
    "not_connected": {
        "table": "followup_not_connected_emails",
        "enabled_env": "FOLLOWUP_NOT_CONNECTED_EMAIL_ENABLED",
        "templates": STAGE_TEMPLATES,
        "label": "not-connected",
    },
    "connected": {
        "table": "followup_connected_emails",
        "enabled_env": "FOLLOWUP_CONNECTED_EMAIL_ENABLED",
        "templates": CONNECTED_STAGE_TEMPLATES,
        "label": "connected",
    },
}

# A claim in one of these states may be retried on a later last attempt.
_RETRYABLE_STATES = ("failed", "no_email")

_TABLES_READY: set = set()


def _enabled(kind: str = "not_connected") -> bool:
    return os.getenv(KINDS[kind]["enabled_env"], "0").strip() == "1"


def _split_emails(raw: str) -> List[str]:
    return [e.strip() for e in re.split(r"[,;\s]+", raw or "") if "@" in e]


def _ensure_table(conn, kind: str = "not_connected") -> None:
    table = KINDS[kind]["table"]
    if table in _TABLES_READY:
        return
    with conn.cursor() as cur:
        cur.execute(
            f"""
            CREATE TABLE IF NOT EXISTS {table} (
                id BIGINT UNSIGNED NOT NULL AUTO_INCREMENT,
                user_call_log_id BIGINT NOT NULL,
                call_number_type INT NOT NULL,
                call_sid VARCHAR(128) NULL,
                phone VARCHAR(32) NULL,
                to_email VARCHAR(512) NULL,
                status VARCHAR(32) NOT NULL DEFAULT 'sending',
                provider VARCHAR(32) NULL,
                error TEXT NULL,
                created_at DATETIME(6) NOT NULL DEFAULT CURRENT_TIMESTAMP(6),
                updated_at DATETIME(6) NOT NULL DEFAULT CURRENT_TIMESTAMP(6) ON UPDATE CURRENT_TIMESTAMP(6),
                PRIMARY KEY (id),
                UNIQUE KEY uq_{table}_user_call_log (user_call_log_id)
            ) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci
            """
        )
    conn.commit()
    _TABLES_READY.add(table)


def _claim(conn, kind: str, user_call_log_id: int, stage: int, call_sid: str) -> bool:
    """Atomically reserve the send for this stage row. True = we own it."""
    table = KINDS[kind]["table"]
    with conn.cursor() as cur:
        cur.execute(
            f"""
            INSERT IGNORE INTO {table}
                (user_call_log_id, call_number_type, call_sid, status)
            VALUES (%s, %s, %s, 'sending')
            """,
            (user_call_log_id, stage, call_sid),
        )
        claimed = cur.rowcount == 1
        if not claimed:
            # Re-claim after a failed/no-email attempt, or when the row has
            # since moved to another stage (that stage has not been emailed).
            cur.execute(
                f"""
                UPDATE {table}
                SET status='sending', call_sid=%s, call_number_type=%s, error=NULL
                WHERE user_call_log_id=%s
                  AND (status IN ({", ".join(["%s"] * len(_RETRYABLE_STATES))})
                       OR call_number_type <> %s)
                """,
                (call_sid, stage, user_call_log_id, *_RETRYABLE_STATES, stage),
            )
            claimed = cur.rowcount == 1
    conn.commit()
    return claimed


def _finish(
    conn,
    kind: str,
    user_call_log_id: int,
    status: str,
    phone: str = "",
    to_email: str = "",
    provider: str = "",
    error: str = "",
) -> None:
    with conn.cursor() as cur:
        cur.execute(
            f"""
            UPDATE {KINDS[kind]["table"]}
            SET status=%s, phone=%s, to_email=%s, provider=%s, error=%s
            WHERE user_call_log_id=%s
            """,
            (status, phone or None, to_email or None, provider or None, error or None, user_call_log_id),
        )
    conn.commit()


def _fetch_recipient(conn, user_call_log_id: int) -> Tuple[str, str]:
    """(phone, contacts.email) for the follow-up row; prefers the contact with the same opportunityId."""
    with conn.cursor(dictionary=True) as cur:
        cur.execute(
            """
            SELECT u.phone, COALESCE(c.email, '') AS email
            FROM user_call_logs u
            LEFT JOIN contacts c
                ON c.phone = u.phone
               AND c.is_delete = 0
            WHERE u.id = %s
            ORDER BY (COALESCE(c.opportunityId, '') = COALESCE(u.opt_id, '')) DESC,
                     (COALESCE(c.email, '') <> '') DESC,
                     c.id DESC
            LIMIT 1
            """,
            (user_call_log_id,),
        )
        row = cur.fetchone() or {}
    return (row.get("phone") or "", row.get("email") or "")


def render_stage_email(stage: int, kind: str = "not_connected") -> Tuple[str, str, List[Tuple[str, bytes, str]]]:
    """(subject, html, attachments) for a stage. Raises KeyError for unknown stages."""
    tpl = KINDS[kind]["templates"][int(stage)]
    html = (_TEMPLATE_DIR / tpl["file"]).read_text(encoding="utf-8")

    image_url = os.getenv("FOLLOWUP_EMAIL_COMMUNITY_IMAGE_URL", "").strip()
    image_html = (
        f'<img src="{image_url}" alt="CorelDRAW WhatsApp and Instagram Community" width="222" style="display:block;border:0;">'
        if image_url
        else ""
    )
    html = html.replace("{{COMMUNITY_IMAGE}}", image_html)

    # Comma-separated list of file paths, e.g. "guide.pdf,faq.pdf"
    attachments: List[Tuple[str, bytes, str]] = []
    for attachment_path in os.getenv(tpl.get("attachment_env", ""), "").split(","):
        attachment_path = attachment_path.strip()
        if not attachment_path:
            continue
        p = Path(attachment_path)
        if p.is_file():
            mime = mimetypes.guess_type(p.name)[0] or "application/octet-stream"
            attachments.append((p.name, p.read_bytes(), mime))
        else:
            print(f"[NC_EMAIL] Attachment not found: {attachment_path}")

    return tpl["subject"], html, attachments


def _send_with_fallback(to: List[str], subject: str, html: str, attachments, cc) -> Dict[str, Any]:
    """Same provider order as the daily report: AWS SES -> SendGrid -> SMTP."""
    last: Dict[str, Any] = {"ok": False, "error": "No provider tried"}
    for provider, fn in (("aws_ses", send_email_aws_ses), ("sendgrid", send_email_sendgrid), ("smtp", send_email)):
        last = fn(to=to, subject=subject, body_html=html, attachments=attachments, cc=cc)
        if last.get("ok"):
            return {**last, "provider": provider}
        print(f"[NC_EMAIL] {provider} failed: {last.get('error')}")
    return last


def send_followup_email(kind: str, user_call_log_id: int, stage: int, call_sid: str = "") -> Dict[str, Any]:
    """Claim + send for one follow-up stage row. Safe to call repeatedly."""
    label = KINDS[kind]["label"]
    if not DB_ENABLED:
        return {"ok": False, "error": "DB disabled"}
    if int(stage) not in KINDS[kind]["templates"]:
        return {"ok": True, "skipped": f"No template for stage {stage}"}

    conn = _get_conn()
    if conn is None:
        return {"ok": False, "error": "DB connection failed"}
    try:
        _ensure_table(conn, kind)
        if not _claim(conn, kind, user_call_log_id, int(stage), call_sid):
            print(f"[NC_EMAIL] Stage {stage} {label} email already sent for log_row={user_call_log_id}, skipped")
            return {"ok": True, "skipped": "Already sent for this stage"}

        phone, contact_email = _fetch_recipient(conn, user_call_log_id)
        recipients = _split_emails(contact_email)
        if not recipients:
            _finish(conn, kind, user_call_log_id, "no_email", phone=phone, error="contacts.email is empty")
            print(f"[NC_EMAIL] No email on contact for phone={phone} log_row={user_call_log_id}")
            return {"ok": False, "error": "Contact has no email"}

        test_to = _split_emails(os.getenv("FOLLOWUP_NOT_CONNECTED_EMAIL_TEST_TO", ""))
        to = test_to or recipients
        cc = _split_emails(os.getenv("FOLLOWUP_NOT_CONNECTED_EMAIL_CC", ""))

        subject, html, attachments = render_stage_email(int(stage), kind)
        if test_to:
            subject = f"[TEST for {', '.join(recipients)}] {subject}"

        result = _send_with_fallback(to, subject, html, attachments, cc)
        if result.get("ok"):
            _finish(conn, kind, user_call_log_id, "sent", phone=phone, to_email=", ".join(to), provider=result.get("provider", ""))
            print(f"[NC_EMAIL] Stage {stage} {label} email sent to {to} (log_row={user_call_log_id})")
        else:
            _finish(conn, kind, user_call_log_id, "failed", phone=phone, to_email=", ".join(to), error=str(result.get("error")))
        return result
    except Exception as e:
        print(f"[NC_EMAIL] {label} error for log_row={user_call_log_id}: {e}")
        try:
            _finish(conn, kind, user_call_log_id, "failed", error=str(e))
        except Exception:
            pass
        return {"ok": False, "error": str(e)}
    finally:
        try:
            conn.close()
        except Exception:
            pass


def send_not_connected_email(user_call_log_id: int, stage: int, call_sid: str = "") -> Dict[str, Any]:
    return send_followup_email("not_connected", user_call_log_id, stage, call_sid)


def send_connected_email(user_call_log_id: int, stage: int, call_sid: str = "") -> Dict[str, Any]:
    return send_followup_email("connected", user_call_log_id, stage, call_sid)


def _dispatch(kind: str, r: Dict[str, Any], call_sid: str) -> bool:
    """Send in a background thread (SMTP/SES must never block live calls)."""
    threading.Thread(
        target=send_followup_email,
        args=(kind, int(r["user_call_log_id"]), int(r["call_number_type"]), call_sid),
        daemon=True,
        name=f"{kind}-email-{r['user_call_log_id']}",
    ).start()
    return True


def maybe_send_not_connected_email(finalize_result: Dict[str, Any], call_sid: str = "") -> bool:
    """Not-connected email after the last failed attempt of the day. True when dispatched."""
    r = finalize_result or {}
    if r.get("last_attempt_of_day") and r.get("business_success") is False:
        stage = int(r.get("call_number_type") or 0)
        if not _enabled("not_connected"):
            print(f"[NC_EMAIL] Last attempt of day for log_row={r.get('user_call_log_id')} but FOLLOWUP_NOT_CONNECTED_EMAIL_ENABLED is off")
        elif stage not in STAGE_TEMPLATES:
            print(f"[NC_EMAIL] Last attempt of day for log_row={r.get('user_call_log_id')} stage={stage}: no template, skipped")
    if not (
        _enabled("not_connected")
        and r.get("ok")
        and r.get("terminal")
        and r.get("business_success") is False
        and r.get("last_attempt_of_day")
        and r.get("user_call_log_id")
        and int(r.get("call_number_type") or 0) in STAGE_TEMPLATES
    ):
        return False
    return _dispatch("not_connected", r, call_sid)


def _is_connected(r: Dict[str, Any]) -> bool:
    """Customer spoke (business_success) OR call picked up and only the bot spoke."""
    return r.get("business_success") is True or bool(r.get("bot_only_answered"))


def maybe_send_connected_email(finalize_result: Dict[str, Any], call_sid: str = "") -> bool:
    """Connected email after a picked-up follow-up call (customer spoke, or
    bot-only). True when dispatched."""
    r = finalize_result or {}
    if _is_connected(r):
        stage = int(r.get("call_number_type") or 0)
        if not _enabled("connected"):
            print(f"[NC_EMAIL] Call connected for log_row={r.get('user_call_log_id')} but FOLLOWUP_CONNECTED_EMAIL_ENABLED is off")
        elif stage not in CONNECTED_STAGE_TEMPLATES:
            print(f"[NC_EMAIL] Call connected for log_row={r.get('user_call_log_id')} stage={stage}: no connected template, skipped")
    if not (
        _enabled("connected")
        and r.get("ok")
        and r.get("terminal")
        and _is_connected(r)
        and r.get("user_call_log_id")
        and int(r.get("call_number_type") or 0) in CONNECTED_STAGE_TEMPLATES
    ):
        return False
    return _dispatch("connected", r, call_sid)


def maybe_send_followup_email(finalize_result: Dict[str, Any], call_sid: str = "") -> bool:
    """Hook for the result of finalize_followup_from_exotel_status (either kind)."""
    if _is_connected(finalize_result or {}):
        return maybe_send_connected_email(finalize_result, call_sid)
    return maybe_send_not_connected_email(finalize_result, call_sid)
