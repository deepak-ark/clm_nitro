# services/queue_service.py
from datetime import datetime
from typing import Dict, Any, List
# from services.db_mysql import update_call_status_in_db, update_queue_from_twilio_status
# from services.twilio_service import fetch_call_status
from services.db_mysql import update_call_status_in_db, update_queue_from_exotel_status
from services.exotel_service import fetch_call_status
from services.exotel_service import start_outbound_call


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
            "note": "Outside office hours (09:30–18:00 IST).",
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
