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
from datetime import date, datetime, timedelta, timezone
from typing import Optional

from config import (
    REPORT_EMAIL_ENABLED,
    REPORT_EMAIL_SEND_HOUR_IST,
    REPORT_EMAIL_TO,
    REPORT_EMAIL_CC,
)
from services.email_service import send_email
from services.followup_report_service import generate_followup_report_xlsx

IST = timezone(timedelta(hours=5, minutes=30))

# ── module-level state ────────────────────────────────────────────────────────
_last_sent_date: Optional[date] = None   # tracks which date we already sent for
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
    while d.weekday() >= 5:          # 5=Sat, 6=Sun
        d -= timedelta(days=1)
    return d


def _seconds_until_send_time(now_ist: datetime) -> float:
    """
    How many seconds until today's send time (REPORT_EMAIL_SEND_HOUR_IST:00 IST).
    If that time has already passed today, return seconds until tomorrow's send time.
    """
    target = now_ist.replace(
        hour=REPORT_EMAIL_SEND_HOUR_IST,
        minute=0,
        second=0,
        microsecond=0,
    )
    if now_ist >= target:
        target += timedelta(days=1)
    return (target - now_ist).total_seconds()


# ── core send logic ───────────────────────────────────────────────────────────

def _build_email_body(report_date: date, total_records: int) -> tuple[str, str]:
    """Returns (subject, html_body)."""
    date_str = report_date.strftime("%d %b %Y")
    weekday  = report_date.strftime("%A")

    subject = f"Follow-Up Call Report — {date_str} ({weekday})"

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
        <strong>{date_str} ({weekday})</strong>.
      </p>

      <table style="width: 100%; border-collapse: collapse; font-size: 13px; margin-bottom: 20px;">
        <tr style="background: #f3f4f6;">
          <td style="padding: 10px 14px; font-weight: 600; border: 1px solid #e5e7eb;">Report Date</td>
          <td style="padding: 10px 14px; border: 1px solid #e5e7eb;">{date_str} ({weekday})</td>
        </tr>
        <tr>
          <td style="padding: 10px 14px; font-weight: 600; border: 1px solid #e5e7eb;">Stages Covered</td>
          <td style="padding: 10px 14px; border: 1px solid #e5e7eb;">7 Days · 45 Days · 90 Days · 180 Days</td>
        </tr>
        <tr style="background: #f3f4f6;">
          <td style="padding: 10px 14px; font-weight: 600; border: 1px solid #e5e7eb;">Total Records</td>
          <td style="padding: 10px 14px; border: 1px solid #e5e7eb;">
            <strong style="color: {'#065f46' if total_records > 0 else '#6b7280'};">
              {total_records} completed call(s)
            </strong>
          </td>
        </tr>
        <tr>
          <td style="padding: 10px 14px; font-weight: 600; border: 1px solid #e5e7eb;">Generated At</td>
          <td style="padding: 10px 14px; border: 1px solid #e5e7eb;">
            {_now_ist().strftime('%d %b %Y %I:%M %p')} IST
          </td>
        </tr>
      </table>

      {'<p style="background:#fef3c7; border:1px solid #fcd34d; border-radius:8px; padding:12px 14px; font-size:13px; color:#92400e; margin:0 0 16px;">⚠️ No completed follow-up calls were recorded for this date.</p>' if total_records == 0 else ''}

      <p style="font-size: 12px; color: #6b7280; margin: 0;">
        This is an automated report from the Corel AI Calling System.
        The attached Excel file contains one sheet per follow-up stage with
        customer responses to each scripted question.
      </p>
    </div>

    <!-- Footer -->
    <div style="background: #f9fafb; border-top: 1px solid #e5e7eb;
                padding: 14px 28px; font-size: 11px; color: #9ca3af; text-align: center;">
      © ICT360 2025 · Corel AI Calling System · Auto-generated daily report
    </div>
  </div>
</body>
</html>
""".strip()

    plain = (
        f"Daily Follow-Up Report — {date_str} ({weekday})\n"
        f"Stages: 7 / 45 / 90 / 180 Days\n"
        f"Total completed calls: {total_records}\n"
        f"Generated: {_now_ist().strftime('%d %b %Y %I:%M %p')} IST\n\n"
        "Please open the attached Excel file for full details.\n"
        "This is an automated report from the Corel AI Calling System."
    )

    return subject, html, plain


def send_daily_report(report_date: Optional[date] = None) -> dict:
    """
    Generate and email the follow-up report for `report_date`.
    Defaults to the previous working day.

    Returns {"ok": True/False, ...}
    """
    if not REPORT_EMAIL_ENABLED:
        return {"ok": False, "skipped": True, "reason": "REPORT_EMAIL_ENABLED=0"}

    if not REPORT_EMAIL_TO:
        return {"ok": False, "error": "REPORT_EMAIL_TO not configured in .env"}

    if report_date is None:
        report_date = _previous_working_day(_now_ist().date())

    date_str      = report_date.strftime("%Y-%m-%d")
    next_date_str = (report_date + timedelta(days=1)).strftime("%Y-%m-%d")

    print(f"[EMAIL_REPORTER] Generating report for {date_str} → sending to {REPORT_EMAIL_TO}")

    try:
        xlsx_bytes = generate_followup_report_xlsx(
            stages=None,                  # all 4 stages
            start_date_str=date_str,
            end_date_str=next_date_str,   # exclusive upper bound
        )
    except Exception as e:
        print(f"[EMAIL_REPORTER] Excel generation failed: {e}")
        return {"ok": False, "error": f"Excel generation failed: {e}"}

    # Count total records across all stages to show in email body
    try:
        from services.db_mysql import fetch_followup_report_rows
        total = sum(
            len(fetch_followup_report_rows(
                stage=s,
                start_date_str=date_str,
                end_date_str=next_date_str,
            ))
            for s in [7, 45, 90, 180]
        )
    except Exception:
        total = 0

    subject, html_body, plain_body = _build_email_body(report_date, total)

    filename = f"followup_report_{date_str}.xlsx"
    mime_type = "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"

    result = send_email(
        to=REPORT_EMAIL_TO,
        subject=subject,
        body_html=html_body,
        body_text=plain_body,
        attachments=[(filename, xlsx_bytes, mime_type)],
        cc=REPORT_EMAIL_CC,
    )

    if result.get("ok"):
        print(f"[EMAIL_REPORTER] Report for {date_str} sent successfully ({total} records)")
    else:
        print(f"[EMAIL_REPORTER] Failed to send report for {date_str}: {result.get('error')}")

    return {**result, "report_date": date_str, "total_records": total}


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
        print("[EMAIL_REPORTER] No recipients configured (REPORT_EMAIL_TO). Runner will not start.")
        return

    print(
        f"[EMAIL_REPORTER] Started — daily report at "
        f"{REPORT_EMAIL_SEND_HOUR_IST:02d}:00 IST → {REPORT_EMAIL_TO}"
    )

    while True:
        try:
            now_ist = _now_ist()
            secs    = _seconds_until_send_time(now_ist)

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

            # Run the blocking send in a thread so we don't block the event loop
            loop = asyncio.get_event_loop()
            await loop.run_in_executor(None, send_daily_report)

        except asyncio.CancelledError:
            print("[EMAIL_REPORTER] Cancelled")
            return
        except Exception as exc:
            print(f"[EMAIL_REPORTER] Unexpected error: {exc}")
            await asyncio.sleep(300)   # retry in 5 minutes on unexpected error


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
