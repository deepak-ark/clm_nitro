# services/followup_email_reporter.py
"""
Daily follow-up report emailer.

Runs every morning at REPORT_EMAIL_SEND_HOUR_IST (default 8:00 AM IST).
Generates an Excel report of the previous day's completed follow-up calls
(all 4 stages: 7 / 45 / 90 / 180 days) and emails it to REPORT_EMAIL_TO.

Integrated into followup_runner.py as a background asyncio task.
"""

from __future__ import annotations

import asyncio
import json
import os
import socket
from datetime import date, datetime, timedelta, timezone
from typing import Optional

from config import (
    REPORT_EMAIL_ENABLED,
    REPORT_EMAIL_SEND_HOUR_IST,
    REPORT_EMAIL_SEND_MINUTES_IST,
    REPORT_EMAIL_TO,
    REPORT_EMAIL_CC,
)
from services.email_service import send_email, send_email_aws_ses, send_email_sendgrid
from services.followup_report_service import generate_followup_report_xlsx

IST = timezone(timedelta(hours=5, minutes=30))

# ── module-level state ────────────────────────────────────────────────────────
_last_sent_date: Optional[date] = None  # tracks which date we already sent for
_task: Optional[asyncio.Task] = None


# ── helpers ───────────────────────────────────────────────────────────────────


def _now_ist() -> datetime:
    return datetime.now(IST)


def _previous_working_day(ref: date) -> date:
    """
    Return the most recent weekday before `ref`.
    If ref is Monday, returns Friday.
    """
    d = ref - timedelta(days=1)
    while d.weekday() >= 5:  # 5=Sat, 6=Sun
        d -= timedelta(days=1)
    return d


def _seconds_until_send_time(now_ist: datetime) -> float:
    """
    How many seconds until today's send time (REPORT_EMAIL_SEND_HOUR_IST:00 IST).
    If that time has already passed today, return seconds until tomorrow's send time.
    """
    target = now_ist.replace(
        hour=REPORT_EMAIL_SEND_HOUR_IST,
        minute=REPORT_EMAIL_SEND_MINUTES_IST,
        second=0,
        microsecond=0,
    )
    if now_ist >= target:
        target += timedelta(days=1)
    return (target - now_ist).total_seconds()


def _claim_daily_send(send_date: date) -> bool:
    """
    Atomically claim the scheduled send for `send_date` in MySQL.

    _last_sent_date only lives in this process's memory, so when the app runs
    as several processes (multiple uvicorn/gunicorn workers, or an old server
    instance left running after a redeploy) every process sends its own copy
    of the report. The PRIMARY KEY on send_date lets exactly one process win
    the INSERT; every other process sees rowcount 0 and skips.

    Returns True only for the process that should send.
    """
    from services.db_mysql import DB_ENABLED, _get_conn

    if not DB_ENABLED:
        # No shared store to coordinate through — fall back to per-process guard
        return True

    conn = _get_conn()
    if conn is None:
        print("[EMAIL_REPORTER] Could not get DB connection to claim send. Skipping.")
        return False

    try:
        with conn.cursor() as cur:
            cur.execute(
                """
                CREATE TABLE IF NOT EXISTS followup_report_email_sends (
                    send_date DATE NOT NULL,
                    claimed_by VARCHAR(255) NULL,
                    claimed_at DATETIME(6) NOT NULL DEFAULT CURRENT_TIMESTAMP(6),
                    PRIMARY KEY (send_date)
                ) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci
                """
            )
            cur.execute(
                "INSERT IGNORE INTO followup_report_email_sends (send_date, claimed_by) "
                "VALUES (%s, %s)",
                (send_date, f"{socket.gethostname()}:{os.getpid()}"),
            )
            claimed = (cur.rowcount or 0) == 1
        conn.commit()
        return claimed

    except Exception as e:
        print(f"[EMAIL_REPORTER] Failed to claim daily send for {send_date}: {e}")
        return False

    finally:
        conn.close()


SFDC_SYNC_STAT_KEYS = (
    "processed",
    "successful",
    "failed",
    "duplicate",
    "missing_contact",
    "denormalized",
)


def _fetch_sfdc_sync_stats(for_date: date) -> dict:
    """
    Sum the /api/salesforce/contacts response summaries saved in
    contact_json_logs on `for_date` (one row per API hit).
    """
    from services.db_mysql import DB_ENABLED, _get_conn

    stats = {k: 0 for k in SFDC_SYNC_STAT_KEYS}
    if not DB_ENABLED:
        return stats

    conn = _get_conn()
    if conn is None:
        print("[EMAIL_REPORTER] Could not get DB connection for SFDC sync stats.")
        return stats

    try:
        with conn.cursor() as cur:
            cur.execute(
                "SELECT response FROM contact_json_logs WHERE DATE(created_at) = %s",
                (for_date,),
            )
            rows = cur.fetchall()

        for row in rows:
            try:
                data = json.loads(row[0] or "{}")
            except Exception:
                continue
            for k in SFDC_SYNC_STAT_KEYS:
                try:
                    stats[k] += int(data.get(k) or 0)
                except Exception:
                    pass

    except Exception as e:
        print(f"[EMAIL_REPORTER] Failed to fetch SFDC sync stats for {for_date}: {e}")

    finally:
        conn.close()

    return stats


CUSTOMER_EMAIL_TABLES = {
    "connected": "followup_connected_emails",
    "not_connected": "followup_not_connected_emails",
}


def _empty_email_stats() -> dict:
    return {
        kind: {"sent": 0, "failed": 0, "no_email": 0, "not_sent": 0}
        for kind in CUSTOMER_EMAIL_TABLES
    }


def _call_bucket(r: dict) -> str:
    """
    One bucket per report row, so the email counts always add up to the
    Excel row count:
      "connected"     — call_answered == "Yes" (same flag as the Excel column)
      "not_dialed"    — row is in the date window but has no call SID yet
                        (never dialed); it was being shown as "not connected"
      "not_connected" — dialed, not answered
    """
    if r.get("call_answered") == "Yes":
        return "connected"
    if not (r.get("call_sid") or "").strip():
        return "not_dialed"
    return "not_connected"


def _fetch_customer_email_stats(rows: list) -> dict:
    """
    Delivery counts of the post-call customer emails (see
    services/followup_not_connected_email.py) for exactly the calls in the report.

    rows: report rows (need user_call_log_id + call_answered). Each call is
    looked up ONLY in the table matching its own bucket in this report:
    connected calls (call_answered == "Yes") in followup_connected_emails,
    not-connected calls in followup_not_connected_emails. Looking every call
    up in both tables double-counted rows that were emailed as not-connected
    on an earlier attempt and connected later (or vice versa), so
    sent + failed could exceed the call count.

    "sent"     = status 'sent' (accepted by AWS SES / SendGrid / SMTP)
    "failed"   = status 'failed' (every provider failed)
    "no_email" = status 'no_email' (contact has no email address)
    "not_sent" = calls in the bucket with no finished email row (not the
                 last attempt of the day, feature off, still 'sending', ...)

    So for each bucket: sent + failed + no_email + not_sent == calls in that
    bucket. Rows never dialed (bucket "not_dialed") get no email and are
    not looked up.

    Returns {"connected": {...}, "not_connected": {...}}
    """
    from services.db_mysql import DB_ENABLED, _get_conn

    stats = _empty_email_stats()
    if not rows:
        return stats

    ids_by_kind: dict = {kind: set() for kind in CUSTOMER_EMAIL_TABLES}
    for r in rows:
        if r.get("user_call_log_id") is None:
            continue
        kind = _call_bucket(r)
        if kind in ids_by_kind:
            ids_by_kind[kind].add(int(r["user_call_log_id"]))

    for kind, ids in ids_by_kind.items():
        stats[kind]["not_sent"] = len(ids)
    if not DB_ENABLED or not any(ids_by_kind.values()):
        return stats

    conn = _get_conn()
    if conn is None:
        print("[EMAIL_REPORTER] Could not get DB connection for customer email stats.")
        return stats

    try:
        for kind, table in CUSTOMER_EMAIL_TABLES.items():
            id_list = sorted(ids_by_kind[kind])
            # Chunk to keep the IN (...) list a sane size on wide date ranges
            for i in range(0, len(id_list), 1000):
                chunk = id_list[i : i + 1000]
                fmt = ",".join(["%s"] * len(chunk))
                try:
                    with conn.cursor() as cur:
                        cur.execute(
                            f"SELECT status, COUNT(*) FROM {table} "
                            f"WHERE user_call_log_id IN ({fmt}) GROUP BY status",
                            chunk,
                        )
                        for status, cnt in cur.fetchall() or []:
                            cnt = int(cnt or 0)
                            if status == "sent":
                                stats[kind]["sent"] += cnt
                            elif status == "failed":
                                stats[kind]["failed"] += cnt
                            elif status == "no_email":
                                stats[kind]["no_email"] += cnt
                            else:
                                continue
                            stats[kind]["not_sent"] -= cnt
                except Exception as e:
                    # Table not created yet (feature never ran) → counts stay 0
                    print(f"[EMAIL_REPORTER] Could not read {table}: {e}")
                    break

    finally:
        conn.close()

    return stats


# ── core send logic ───────────────────────────────────────────────────────────


def _build_email_body(
    start_date: date,
    total_records: int,
    end_date: Optional[date] = None,
    sfdc_stats: Optional[dict] = None,
    connected_calls: int = 0,
    not_connected_calls: int = 0,
    email_stats: Optional[dict] = None,
    not_dialed_calls: int = 0,
) -> tuple[str, str, str]:
    """Returns (subject, html_body, plain_text)."""
    email_stats = email_stats or _empty_email_stats()

    def _email_parts(kind: str) -> list:
        s = email_stats.get(kind) or {}
        return [
            ("delivered", s.get("sent", 0), "#065f46"),
            ("failed", s.get("failed", 0), "#b91c1c"),
            ("no email on contact", s.get("no_email", 0), "#b45309"),
            ("not sent", s.get("not_sent", 0), "#6b7280"),
        ]

    def _email_cell(kind: str) -> str:
        # Always show every part so the numbers visibly add up to the calls.
        return " &nbsp;·&nbsp; ".join(
            f'<strong style="color: {color if n > 0 else "#6b7280"};">{n} {label}</strong>'
            for label, n, color in _email_parts(kind)
        )

    def _email_text(kind: str) -> str:
        return ", ".join(f"{n} {label}" for label, n, _ in _email_parts(kind))

    # Only shown when it happens: rows in the window that were never dialed.
    not_dialed_row_html = (
        f"""
        <tr>
          <td style="padding: 10px 14px; font-weight: 600; border: 1px solid #e5e7eb;">Not Dialed Yet</td>
          <td style="padding: 10px 14px; border: 1px solid #e5e7eb;">
            <strong style="color: #b45309;">{not_dialed_calls} record(s)</strong>
          </td>
        </tr>"""
        if not_dialed_calls
        else ""
    )
    if end_date is None or start_date == end_date:
        date_str = start_date.strftime("%d %b %Y")
        weekday = start_date.strftime("%A")
        date_display = f"{date_str} ({weekday})"
    else:
        s_str = start_date.strftime("%d %b %Y")
        e_str = end_date.strftime("%d %b %Y")
        date_display = f"{s_str} to {e_str}"

    subject = f"Follow-Up Call Report — {date_display}"

    sfdc_stats = sfdc_stats or {k: 0 for k in SFDC_SYNC_STAT_KEYS}
    sfdc_rows_html = (
        '<tr style="background: #dbeafe;">'
        '<td colspan="2" style="padding: 10px 14px; font-weight: 700; '
        'border: 1px solid #e5e7eb; color: #1e3a8a;">Data Stats Synced From SFDC</td>'
        "</tr>"
    )
    for i, k in enumerate(SFDC_SYNC_STAT_KEYS):
        row_bg = ' style="background: #f3f4f6;"' if i % 2 else ""
        sfdc_rows_html += (
            f"<tr{row_bg}>"
            f'<td style="padding: 10px 14px; font-weight: 600; border: 1px solid #e5e7eb;">{k}</td>'
            f'<td style="padding: 10px 14px; border: 1px solid #e5e7eb;">{sfdc_stats.get(k, 0)}</td>'
            "</tr>"
        )

    html = f"""
<html>
<body style="font-family: system-ui, Arial, sans-serif; color: #111827; margin: 0; padding: 0;">
  <div style="max-width: 600px; margin: 32px auto; background: #fff;
              border-radius: 12px; border: 1px solid #e5e7eb;
              box-shadow: 0 4px 16px rgba(0,0,0,.08); overflow: hidden;">

    <!-- Header -->
    <div style="background: linear-gradient(135deg, #1d4ed8, #3b82f6);
                padding: 24px 28px; color: #fff;">
      <div style="font-size: 20px; font-weight: 700; margin-bottom: 4px;">
        📊 Daily Follow-Up Report
      </div>
      <div style="font-size: 13px; opacity: .85;">
        Corel Technical Support — AI Calling System
      </div>
    </div>

    <!-- Body -->
    <div style="padding: 24px 28px;">
      <p style="margin: 0 0 16px; font-size: 14px; color: #374151;">
        Please find attached the follow-up call report for
        <strong>{date_display}</strong>.
      </p>

      <table style="width: 100%; border-collapse: collapse; font-size: 13px; margin-bottom: 20px;">
        <tr style="background: #f3f4f6;">
          <td style="padding: 10px 14px; font-weight: 600; border: 1px solid #e5e7eb;">Report Date</td>
          <td style="padding: 10px 14px; border: 1px solid #e5e7eb;">{date_display}</td>
        </tr>
        <tr>
          <td style="padding: 10px 14px; font-weight: 600; border: 1px solid #e5e7eb;">Stages Covered</td>
          <td style="padding: 10px 14px; border: 1px solid #e5e7eb;">7 Days · 45 Days · 90 Days · 180 Days</td>
        </tr>
        <tr style="background: #f3f4f6;">
          <td style="padding: 10px 14px; font-weight: 600; border: 1px solid #e5e7eb;">Total Records</td>
          <td style="padding: 10px 14px; border: 1px solid #e5e7eb;">
            <strong style="color: {"#065f46" if total_records > 0 else "#6b7280"};">
              {total_records} record(s)
            </strong>
          </td>
        </tr>{not_dialed_row_html}
        <tr>
          <td style="padding: 10px 14px; font-weight: 600; border: 1px solid #e5e7eb;">Successfully Connected Calls</td>
          <td style="padding: 10px 14px; border: 1px solid #e5e7eb;">
            <strong style="color: {"#065f46" if connected_calls > 0 else "#6b7280"};">
              {connected_calls} call(s)
            </strong>
          </td>
        </tr>
        <tr style="background: #f3f4f6;">
          <td style="padding: 10px 14px; font-weight: 600; border: 1px solid #e5e7eb;">Not Connected Calls</td>
          <td style="padding: 10px 14px; border: 1px solid #e5e7eb;">
            <strong style="color: {"#b91c1c" if not_connected_calls > 0 else "#6b7280"};">
              {not_connected_calls} call(s)
            </strong>
          </td>
        </tr>
        <tr>
          <td style="padding: 10px 14px; font-weight: 600; border: 1px solid #e5e7eb;">Emails Sent — Connected Calls</td>
          <td style="padding: 10px 14px; border: 1px solid #e5e7eb;">{_email_cell("connected")}</td>
        </tr>
        <tr style="background: #f3f4f6;">
          <td style="padding: 10px 14px; font-weight: 600; border: 1px solid #e5e7eb;">Emails Sent — Not Connected Calls</td>
          <td style="padding: 10px 14px; border: 1px solid #e5e7eb;">{_email_cell("not_connected")}</td>
        </tr>
        {sfdc_rows_html}
        <tr>
          <td style="padding: 10px 14px; font-weight: 600; border: 1px solid #e5e7eb;">Generated At</td>
          <td style="padding: 10px 14px; border: 1px solid #e5e7eb;">
            {_now_ist().strftime("%d %b %Y %I:%M %p")} IST
          </td>
        </tr>
      </table>

      {'<p style="background:#fef3c7; border:1px solid #fcd34d; border-radius:8px; padding:12px 14px; font-size:13px; color:#92400e; margin:0 0 16px;">⚠️ No completed follow-up calls were recorded for this date range.</p>' if total_records == 0 else ""}

      <p style="font-size: 12px; color: #6b7280; margin: 0;">
        This is an automated report from the Corel AI Calling System.
        The attached Excel file contains one sheet per follow-up stage with
        customer responses to each scripted question.
      </p>
    </div>

    <!-- Footer -->
    <div style="background: #f9fafb; border-top: 1px solid #e5e7eb;
                padding: 14px 28px; font-size: 11px; color: #9ca3af; text-align: center;">
      © ICT360 2025 · Corel AI Calling System · Auto-generated report
    </div>
  </div>
</body>
</html>
""".strip()

    plain = (
        f"Daily Follow-Up Report — {date_display}\n"
        f"Stages: 7 / 45 / 90 / 180 Days\n"
        f"Total records: {total_records}\n"
        f"Successfully connected calls: {connected_calls}\n"
        f"Not connected calls: {not_connected_calls}\n"
        f"Not dialed yet: {not_dialed_calls}\n"
        f"Emails for connected calls: {_email_text('connected')}\n"
        f"Emails for not connected calls: {_email_text('not_connected')}\n"
        "Data Stats Synced From SFDC:\n"
        + "".join(f"  {k}: {sfdc_stats.get(k, 0)}\n" for k in SFDC_SYNC_STAT_KEYS)
        + f"Generated: {_now_ist().strftime('%d %b %Y %I:%M %p')} IST\n\n"
        "Please open the attached Excel file for full details.\n"
        "This is an automated report from the Corel AI Calling System."
    )

    return subject, html, plain


def send_daily_report(
    report_date: Optional[date] = None,
    end_date: Optional[date] = None,
) -> dict:
    """
    Generate and email the follow-up report for `report_date` (or range `report_date` to `end_date`).
    Defaults to the previous working day.

    Returns {"ok": True/False, ...}
    """
    if not REPORT_EMAIL_ENABLED:
        return {"ok": False, "skipped": True, "reason": "REPORT_EMAIL_ENABLED=0"}

    if not REPORT_EMAIL_TO:
        return {"ok": False, "error": "REPORT_EMAIL_TO not configured in .env"}

    if report_date is None and end_date is None:
        # start_date = _previous_working_day(_now_ist().date())
        start_date = _now_ist().date()
        end_date = start_date
    elif report_date is not None and end_date is None:
        start_date = report_date
        end_date = report_date
    elif report_date is None and end_date is not None:
        start_date = end_date
        end_date = end_date
    else:
        start_date = min(report_date, end_date)
        end_date = max(report_date, end_date)

    start_date_str = start_date.strftime("%Y-%m-%d")
    end_date_str = end_date.strftime("%Y-%m-%d")
    date_label = (
        start_date_str
        if start_date == end_date
        else f"{start_date_str} to {end_date_str}"
    )

    print(
        f"[EMAIL_REPORTER] Generating report for {date_label} → sending to {REPORT_EMAIL_TO}"
    )

    try:
        res = generate_followup_report_xlsx(
            stages=None,  # all 4 stages
            start_date_str=start_date_str,
            end_date_str=end_date_str,
            include_all_statuses=True,
        )
        if isinstance(res, tuple):
            xlsx_bytes, sheet_count = res
        else:
            xlsx_bytes, sheet_count = res, (1 if res else 0)

        if not xlsx_bytes or sheet_count == 0:
            print(
                f"[EMAIL_REPORTER] No data generated for {date_label}. Email skipped."
            )
            return {
                "ok": False,
                "skipped": True,
                "reason": "No follow-up data found for the selected date(s).",
            }
    except Exception as e:
        print(f"[EMAIL_REPORTER] Excel generation failed: {e}")
        return {"ok": False, "error": f"Excel generation failed: {e}"}

    # Count total / connected / not-connected records across all stages.
    # "Connected" uses the same call_answered flag as the Excel's
    # "Call Answered" column, so the email and the attachment always agree.
    all_rows: list = []
    try:
        from services.db_mysql import fetch_followup_report_rows

        for s in [7, 45, 90, 180]:
            all_rows.extend(
                fetch_followup_report_rows(
                    stage=s,
                    start_date_str=start_date_str,
                    end_date_str=end_date_str,
                    include_all_statuses=True,
                )
            )
    except Exception:
        all_rows = []
    total = len(all_rows)
    buckets = [_call_bucket(r) for r in all_rows]
    connected = buckets.count("connected")
    not_connected = buckets.count("not_connected")
    not_dialed = buckets.count("not_dialed")

    # Delivery status of the customer emails sent for those same calls
    email_stats = _fetch_customer_email_stats(all_rows)

    # Self-check: every number in the email must add up. Log loudly if not,
    # so a mismatch is caught in the server logs before QA reports it.
    problems = []
    if connected + not_connected + not_dialed != total:
        problems.append(f"buckets {connected}+{not_connected}+{not_dialed} != total {total}")
    for kind, expected in (("connected", connected), ("not_connected", not_connected)):
        got = sum(email_stats[kind].values())
        if got != expected:
            problems.append(f"{kind} emails {email_stats[kind]} sum {got} != calls {expected}")
    if problems:
        print(f"[EMAIL_REPORTER] COUNT MISMATCH for {date_label}: " + "; ".join(problems))

    # SFDC sync stats are always for the previous calendar day
    sfdc_stats = _fetch_sfdc_sync_stats(_now_ist().date() - timedelta(days=1))

    subject, html_body, plain_body = _build_email_body(
        start_date,
        total,
        end_date,
        sfdc_stats,
        connected,
        not_connected,
        email_stats,
        not_dialed_calls=not_dialed,
    )

    if start_date == end_date:
        filename = f"followup_report_{start_date_str}.xlsx"
    else:
        filename = f"followup_report_{start_date_str}_to_{end_date_str}.xlsx"

    mime_type = "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"

    # Priority 1: Try AWS SES
    print(f"[EMAIL_REPORTER] Attempting to send report via AWS SES first...")
    result = send_email_aws_ses(
        to=REPORT_EMAIL_TO,
        subject=subject,
        body_html=html_body,
        body_text=plain_body,
        attachments=[(filename, xlsx_bytes, mime_type)],
        cc=REPORT_EMAIL_CC,
    )

    if result.get("ok"):
        print(
            f"[EMAIL_REPORTER] Report for {date_label} sent successfully via AWS SES ({total} records)"
        )
    else:
        # Priority 2: Try SendGrid
        print(
            f"[EMAIL_REPORTER] AWS SES failed (error: {result.get('error')}). Trying SendGrid..."
        )
        result = send_email_sendgrid(
            to=REPORT_EMAIL_TO,
            subject=subject,
            body_html=html_body,
            body_text=plain_body,
            attachments=[(filename, xlsx_bytes, mime_type)],
            cc=REPORT_EMAIL_CC,
        )
        if result.get("ok"):
            print(
                f"[EMAIL_REPORTER] Report for {date_label} sent successfully via SendGrid ({total} records)"
            )
        else:
            # Priority 3: Fallback to SMTP
            print(
                f"[EMAIL_REPORTER] SendGrid failed (error: {result.get('error')}). Falling back to SMTP..."
            )
            result = send_email(
                to=REPORT_EMAIL_TO,
                subject=subject,
                body_html=html_body,
                body_text=plain_body,
                attachments=[(filename, xlsx_bytes, mime_type)],
                cc=REPORT_EMAIL_CC,
            )
            if result.get("ok"):
                print(
                    f"[EMAIL_REPORTER] Report for {date_label} sent successfully via SMTP fallback ({total} records)"
                )
            else:
                print(
                    f"[EMAIL_REPORTER] SMTP fallback also failed: {result.get('error')}"
                )

    return {
        **result,
        "report_date": date_label,
        "total_records": total,
        "connected_calls": connected,
        "not_connected_calls": not_connected,
        "not_dialed_calls": not_dialed,
        "customer_email_stats": email_stats,
    }


# ── background runner ─────────────────────────────────────────────────────────


async def _email_runner_loop() -> None:
    """
    Asyncio background task.
    Sleeps until REPORT_EMAIL_SEND_HOUR_IST:00 IST each day,
    then sends the previous day's report.
    """
    global _last_sent_date

    if not REPORT_EMAIL_ENABLED:
        print("[EMAIL_REPORTER] Disabled via REPORT_EMAIL_ENABLED=0")
        return

    if not REPORT_EMAIL_TO:
        print(
            "[EMAIL_REPORTER] No recipients configured (REPORT_EMAIL_TO). Runner will not start."
        )
        return

    print(
        f"[EMAIL_REPORTER] Started — daily report at "
        f"{REPORT_EMAIL_SEND_HOUR_IST:02d}:{REPORT_EMAIL_SEND_MINUTES_IST:02d} IST "
        f"→ {REPORT_EMAIL_TO} (pid {os.getpid()})"
    )

    while True:
        try:
            now_ist = _now_ist()
            secs = _seconds_until_send_time(now_ist)

            print(
                f"[EMAIL_REPORTER] Next send in "
                f"{int(secs // 3600)}h {int((secs % 3600) // 60)}m"
            )

            # Sleep in chunks of max 1 hour so we don't drift on DST changes
            while secs > 0:
                chunk = min(secs, 3600)
                await asyncio.sleep(chunk)
                secs -= chunk

            # Double-check we haven't already sent today
            today = _now_ist().date()
            if _last_sent_date == today:
                # Already sent — sleep 1 hour and re-check
                await asyncio.sleep(3600)
                continue

            _last_sent_date = today

            # Another process (worker / stale server instance) may share this
            # schedule — only the one that wins the DB claim sends.
            if not _claim_daily_send(today):
                print(
                    f"[EMAIL_REPORTER] Report for {today} already claimed by another "
                    f"process (pid {os.getpid()}). Skipping."
                )
                continue

            # Run the blocking send in a thread so we don't block the event loop
            loop = asyncio.get_event_loop()
            await loop.run_in_executor(None, send_daily_report)

        except asyncio.CancelledError:
            print("[EMAIL_REPORTER] Cancelled")
            return
        except Exception as exc:
            print(f"[EMAIL_REPORTER] Unexpected error: {exc}")
            await asyncio.sleep(300)  # retry in 5 minutes on unexpected error


async def start_email_reporter() -> None:
    global _task
    if _task and not _task.done():
        return
    _task = asyncio.create_task(_email_runner_loop())


async def stop_email_reporter() -> None:
    global _task
    if _task and not _task.done():
        _task.cancel()
        try:
            await _task
        except asyncio.CancelledError:
            pass
    _task = None
