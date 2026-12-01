"""
Simulate N "not connected" follow-up attempts in one day and check the
not-connected customer email is sent only after the LAST attempt.

No real call is placed. For each attempt it marks the follow-up row as
started with a fake call SID, then runs the real status handler
(handle_followup_exotel_status) with a failed status, using a simulated IST
clock of 10:00, 13:00, 16:00 ... on the next weekday. With the default
SALESFORCE_FOLLOWUP_RETRY_MINUTES=180, the 16:00 retry lands after 18:00, so
the 3rd attempt is the last of the day and should trigger the email.

Usage (from the project folder):
    python tools/simulate_followup_not_connected.py --preview out.html
    python tools/simulate_followup_not_connected.py --phone +919999999999
    python tools/simulate_followup_not_connected.py --phone +919999999999 --reset

The follow-up row IS modified (attempt_count, schedule_call_date,
last_call_status), so use a test contact with your own phone/email.
By default it refuses to run unless FOLLOWUP_NOT_CONNECTED_EMAIL_TEST_TO is
set, so no real customer gets the email.
"""
import argparse
import os
import sys
import threading
from datetime import datetime, timedelta, timezone
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import services.db_mysql as db  # noqa: E402
from services.followup_calling import handle_followup_exotel_status  # noqa: E402
from services.followup_not_connected_email import (  # noqa: E402
    _ensure_table,
    render_stage_email,
)

IST = timezone(timedelta(hours=5, minutes=30))


def _next_weekday_ist(hour: int) -> datetime:
    d = datetime.now(IST).date() + timedelta(days=1)
    while d.weekday() >= 5:
        d += timedelta(days=1)
    return datetime(d.year, d.month, d.day, hour, 0, tzinfo=IST)


def _to_utc_naive(dt: datetime) -> datetime:
    return dt.astimezone(timezone.utc).replace(tzinfo=None)


def _fetch_row(phone: str, stage: int):
    conn = db._get_conn()
    try:
        with conn.cursor(dictionary=True) as cur:
            cur.execute(
                """
                SELECT id, log_id, phone, call_number_type, call_status,
                       attempt_count, schedule_call_date, last_call_status
                FROM user_call_logs
                WHERE phone=%s AND call_number_type=%s
                ORDER BY id DESC LIMIT 1
                """,
                (phone, stage),
            )
            return cur.fetchone()
    finally:
        conn.close()


def _email_log(row_id: int, reset: bool = False):
    conn = db._get_conn()
    try:
        _ensure_table(conn)
        with conn.cursor(dictionary=True) as cur:
            if reset:
                cur.execute("DELETE FROM followup_not_connected_emails WHERE user_call_log_id=%s", (row_id,))
                conn.commit()
                return None
            cur.execute(
                "SELECT status, to_email, provider, error, created_at FROM followup_not_connected_emails WHERE user_call_log_id=%s",
                (row_id,),
            )
            return cur.fetchone()
    finally:
        conn.close()


def _wait_for_email_threads():
    for t in threading.enumerate():
        if t.name.startswith("nc-email-"):
            t.join(timeout=60)


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--phone", help="phone of the test contact (as stored in user_call_logs)")
    ap.add_argument("--stage", type=int, default=7)
    ap.add_argument("--attempts", type=int, default=3)
    ap.add_argument("--status", default="no-answer", help="no-answer / busy / failed / completed")
    ap.add_argument("--reset", action="store_true", help="forget a previous send for this row first")
    ap.add_argument("--preview", help="only write the rendered email HTML to this file")
    ap.add_argument("--allow-real-recipient", action="store_true")
    args = ap.parse_args()

    if args.preview:
        subject, html, attachments = render_stage_email(args.stage)
        Path(args.preview).write_text(html, encoding="utf-8")
        print(f"Subject: {subject}\nAttachments: {[a[0] for a in attachments] or 'none'}\nHTML -> {args.preview}")
        return

    if not args.phone:
        ap.error("--phone is required unless --preview is used")
    if not os.getenv("FOLLOWUP_NOT_CONNECTED_EMAIL_TEST_TO") and not args.allow_real_recipient:
        sys.exit("Set FOLLOWUP_NOT_CONNECTED_EMAIL_TEST_TO (or pass --allow-real-recipient).")
    os.environ["FOLLOWUP_NOT_CONNECTED_EMAIL_ENABLED"] = "1"

    row = _fetch_row(args.phone, args.stage)
    if not row:
        sys.exit(f"No user_call_logs row for phone={args.phone} stage={args.stage}")
    if int(row["call_status"] or 0) == 1:
        sys.exit(f"Row {row['id']} is already completed (call_status=1); use another test contact.")
    print(f"Row before: {row}")

    if args.reset:
        _email_log(row["id"], reset=True)

    real_now = db._now_utc
    try:
        for i in range(1, args.attempts + 1):
            sim_ist = _next_weekday_ist(10 + 3 * (i - 1))
            db._now_utc = lambda t=_to_utc_naive(sim_ist): t
            sid = f"SIMTEST-{row['id']}-{i}-{int(datetime.now().timestamp())}"

            db.mark_followup_call_started(row["id"], sid)
            res = handle_followup_exotel_status(sid, args.status)
            _wait_for_email_threads()

            print(
                f"Attempt {i} at {sim_ist:%a %d %b %H:%M} IST -> status={res.get('retry_status')} "
                f"next={res.get('next_schedule_call_date')} last_of_day={res.get('last_attempt_of_day')} "
                f"| email log: {_email_log(row['id'])}"
            )
    finally:
        db._now_utc = real_now

    print(f"Row after:  {_fetch_row(args.phone, args.stage)}")


if __name__ == "__main__":
    main()
