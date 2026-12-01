# services/queue_service.py
import os
from datetime import datetime
from typing import Dict, Any, List
# from services.db_mysql import update_call_status_in_db, update_queue_from_twilio_status
# from services.twilio_service import fetch_call_status
from services.db_mysql import (
    update_call_status_in_db,
    update_queue_from_exotel_status,
    finalize_followup_from_exotel_status,
)
from services.exotel_service import fetch_call_status
from services.exotel_service import start_outbound_call
from services.call_summary_service import schedule_call_summary
from config import OFFICE_HOURS_END_IST
from services.followup_not_connected_email import maybe_send_followup_email


from services.db_mysql import (
    DB_ENABLED,
    _get_conn,
    _get_lock,
    _release_lock,
    is_office_hours_ist,
    has_any_active_call,
    queue_pick_next_contact,
    queue_record_call_started,
    save_call_to_db,
)

# this is for twilio call service
# from services.twilio_service import start_outbound_call
ACTIVE_CALL_STATUSES = {
    "initiated",
    "queued",
    "ringing",
    "answered",
    "in-progress",
    "in_progress",
}

TERMINAL_CALL_STATUSES = {
    "completed",
    "busy",
    "failed",
    "no-answer",
    "canceled",
}

EXOTEL_STUCK_INITIATED_SECONDS = int(os.getenv("EXOTEL_STUCK_INITIATED_SECONDS", "60"))
EXOTEL_STUCK_ANSWERED_SECONDS = int(os.getenv("EXOTEL_STUCK_ANSWERED_SECONDS", "300"))


def _canonical_call_status(status: str) -> str:
    s = str(status or "").strip().lower().replace("_", "-").replace(" ", "-")

    return {
        "created": "initiated",
        "queued": "initiated",
        "ringing": "initiated",
        "in-progress": "answered",
        "inprogress": "answered",
        "noanswer": "no-answer",
        "cancelled": "canceled",
    }.get(s, s or "unknown")


def reconcile_stuck_active_calls(limit: int = 20) -> int:
    """
    Repair calls that stayed initiated/answered because the Exotel terminal webhook
    did not reach this server.
    """
    conn = _get_conn()
    if conn is None:
        return 0

    try:
        with conn.cursor(dictionary=True) as cur:
            cur.execute(
                """
                SELECT call_sid, status, started_at,
                       TIMESTAMPDIFF(SECOND, started_at, NOW(6)) AS age_seconds
                FROM calls
                WHERE status IN ('initiated','queued','ringing','answered','in-progress','in_progress')
                  AND started_at IS NOT NULL
                  AND started_at >= (NOW(6) - INTERVAL 4 HOUR)
                ORDER BY started_at ASC
                LIMIT %s
                """,
                (int(limit),),
            )
            rows = cur.fetchall() or []

    except Exception as e:
        print("[QUEUE] active-call reconcile query failed:", e)
        try:
            conn.close()
        except Exception:
            pass
        return 0

    finally:
        try:
            conn.close()
        except Exception:
            pass

    repaired = 0

    for row in rows:
        sid = (row.get("call_sid") or "").strip()
        db_status = _canonical_call_status(row.get("status") or "")
        age = int(row.get("age_seconds") or 0)

        if not sid:
            continue

        final_status = None
        live_status = None

        # First try Exotel live API.
        if age >= 30:
            live_status = fetch_call_status(sid)

            if live_status == "__not_found__":
                final_status = "failed"

            elif live_status:
                live_status = _canonical_call_status(live_status)

                if live_status in TERMINAL_CALL_STATUSES:
                    final_status = live_status

        # Safety fallback: do not block queue forever.
        if final_status is None:
            if db_status in {"initiated", "queued", "ringing"} and age >= EXOTEL_STUCK_INITIATED_SECONDS:
                final_status = "no-answer"

            elif db_status in {"answered", "in-progress", "in_progress"} and age >= EXOTEL_STUCK_ANSWERED_SECONDS:
                # final_status = "completed"
                print(
                    f"[QUEUE] active answered call sid={sid} age={age}s; "
                    "not force-completing. Waiting for terminal webhook/media close."
                )
                continue

        if not final_status:
            continue

        print(
            f"[QUEUE] repairing stuck call sid={sid} "
            f"db_status={db_status} live_status={live_status} age={age}s -> {final_status}"
        )

        try:
            update_call_status_in_db(sid, final_status)
        except Exception as e:
            print(f"[QUEUE] repair calls.status failed for {sid}: {e}")

        try:
            update_queue_from_exotel_status(sid, final_status)
        except Exception as e:
            print(f"[QUEUE] repair contact queue failed for {sid}: {e}")

        try:
            followup_res = finalize_followup_from_exotel_status(sid, final_status)
            maybe_send_followup_email(followup_res, sid)
        except Exception as e:
            print(f"[QUEUE] repair follow-up queue failed for {sid}: {e}")

        try:
            schedule_call_summary(sid, outcome_hint=final_status)
        except Exception as e:
            print(f"[QUEUE] repair summary schedule failed for {sid}: {e}")

        repaired += 1

    return repaired

def _reconcile_stuck_in_progress(conn, older_than_seconds: int = 60):
    """
    Fix contacts stuck in in_progress by fetching status from Twilio.
    Runs fast and prevents perma-stuck state if webhook was missed.
    """
    try:
        with conn.cursor(buffered=True) as cur:
            cur.execute(
                """
                SELECT last_call_sid
                FROM contact_call_state
                WHERE state='in_progress'
                  AND last_call_sid IS NOT NULL
                  AND last_attempt_at IS NOT NULL
                  AND last_attempt_at < DATE_SUB(NOW(6), INTERVAL %s SECOND)
                LIMIT 20
                """,
                (int(older_than_seconds),),
            )
            sids = [r[0] for r in cur.fetchall() if r and r[0]]
    except Exception as e:
        print("[QUEUE] reconcile query error:", e)
        return

    status_map = {"in-progress": "answered", "queued": "initiated"}

    for sid in sids:
        raw = fetch_call_status(sid)
        if not raw:
            continue

        if raw == "__not_found__":
            mapped = "failed"
        else:
            mapped = status_map.get(raw, raw)

        # If Twilio says it's ended, update DB + queue state
        if mapped in ("completed", "busy", "failed", "no-answer", "canceled"):
            update_call_status_in_db(sid, mapped)
            # update_queue_from_twilio_status(sid, mapped)
            update_queue_from_exotel_status(sid, mapped)


def tick_queue(max_calls: int = 1) -> Dict[str, Any]:
    """
    One tick:
    - only runs during office hours (IST)
    - starts up to max_calls calls
    - enforces ONLY ONE active call at a time globally (manual or queued)
    - uses MySQL GET_LOCK to avoid concurrent ticks starting multiple calls
    """
    if not DB_ENABLED:
        return {"ok": False, "error": "DB not enabled"}

    if max_calls < 1:
        max_calls = 1

    now_utc = datetime.utcnow()

    # Office hours gate
    if not is_office_hours_ist(now_utc):
        return {
            "ok": True,
            "started": [],
            "count": 0,
            "note": f"Outside office hours (09:30–{OFFICE_HOURS_END_IST} IST).",
        }

    conn = _get_conn()
    if conn is None:
        return {"ok": False, "error": "DB connection failed"}

    lock_name = "queue_tick_lock"
    started: List[Dict[str, Any]] = []

    try:
        # Prevent multiple tick calls running at the same time
        if not _get_lock(conn, lock_name, timeout_sec=1):
            return {"ok": True, "started": [], "count": 0, "note": "Queue locked (another tick running)."}
        
        # Heal stale in_progress rows before deciding whether queue can move on.
        _reconcile_stuck_in_progress(conn, older_than_seconds=20)

        for _ in range(max_calls):
            now_utc = datetime.utcnow()

            # Enforce one-call-at-a-time
            if has_any_active_call():
                return {
                    "ok": True,
                    "started": started,
                    "count": len(started),
                    "note": "Active call detected; not starting another.",
                }

            contact = queue_pick_next_contact(now_utc)
            if not contact:
                break

            contact_id = int(contact["contact_id"])
            phone = contact["phone"]

            try:
                # Start Twilio call
                call_sid = start_outbound_call(phone)
            except Exception as e:
                # Don't crash cron; just return error (so you see it in logs/response)
                return {
                    "ok": False,
                    "error": f"Twilio call create failed for {phone}: {e}",
                    "started": started,
                    "count": len(started),
                }

            # Insert into calls table so has_any_active_call() works immediately
            save_call_to_db(call_sid, phone, "initiated", now_utc.isoformat() + "Z")

            # Record attempt + set contact_call_state = in_progress and schedule next day 09:30 IST
            queue_record_call_started(contact_id, call_sid, now_utc)

            started.append({"contact_id": contact_id, "phone": phone, "sid": call_sid})

        return {"ok": True, "started": started, "count": len(started)}

    finally:
        try:
            _release_lock(conn, lock_name)
        except Exception:
            pass
        try:
            conn.close()
        except Exception as e:
            print("[QUEUE] conn.close() warning:", e)


# Backward-compatible alias
def run_queue_tick(max_calls: int = 1) -> Dict[str, Any]:
    return tick_queue(max_calls=max_calls)
