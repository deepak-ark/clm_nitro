from __future__ import annotations

import asyncio
import os
from datetime import datetime, timedelta, timezone
from typing import Optional
from config import OFFICE_END_HOUR_IST, OFFICE_END_MINUTE_IST, OFFICE_HOURS_END_IST
from services.queue_service import reconcile_stuck_active_calls

from services.db_mysql import (
    _get_conn,
    _get_lock,
    _release_lock,
    has_any_active_call,
    is_office_hours_ist,
)
from services.followup_calling import fetch_due_followup_log, start_followup_call

IST = timezone(timedelta(hours=5, minutes=30))
TERMINAL = {"completed", "busy", "failed", "no-answer", "canceled"}

AUTO_FOLLOWUP_ENABLED = os.getenv("FOLLOWUP_AUTORUN", "1").strip() == "1"
IDLE_SLEEP = int(os.getenv("FOLLOWUP_AUTORUN_IDLE_SLEEP", "20"))
ACTIVE_POLL_SLEEP = int(os.getenv("FOLLOWUP_AUTORUN_ACTIVE_SLEEP", "3"))
OFF_HOURS_SLEEP = int(os.getenv("FOLLOWUP_AUTORUN_OFFHOURS_SLEEP", "60"))

_call_end_event = asyncio.Event()
_task: Optional[asyncio.Task] = None


def notify_followup_call_status(call_sid: str, status: str) -> None:
    s = (status or "").strip().lower()
    if s in TERMINAL:
        _call_end_event.set()


def _next_office_start_utc(now_utc: datetime) -> datetime:
    dt_ist = now_utc.replace(tzinfo=timezone.utc).astimezone(IST)
    d = dt_ist.date()

    if d.weekday() >= 5:
        while d.weekday() >= 5:
            d += timedelta(days=1)
        target_ist = datetime(d.year, d.month, d.day, 9, 30, tzinfo=IST)
        return target_ist.astimezone(timezone.utc).replace(tzinfo=None)

    start_ist = datetime(d.year, d.month, d.day, 9, 30, tzinfo=IST)
    end_ist = datetime(
        d.year, d.month, d.day, OFFICE_END_HOUR_IST, OFFICE_END_MINUTE_IST, tzinfo=IST
    )

    if dt_ist < start_ist:
        return start_ist.astimezone(timezone.utc).replace(tzinfo=None)

    if dt_ist >= end_ist:
        d += timedelta(days=1)
        while d.weekday() >= 5:
            d += timedelta(days=1)
        target_ist = datetime(d.year, d.month, d.day, 9, 30, tzinfo=IST)
        return target_ist.astimezone(timezone.utc).replace(tzinfo=None)

    return now_utc


def _tick_followup_once() -> dict:
    now_utc = datetime.utcnow()
    if not is_office_hours_ist(now_utc):
        return {"ok": True, "started": None, "note": "Outside office hours"}

    conn = _get_conn()
    if conn is None:
        return {"ok": False, "error": "DB connection failed"}

    lock_name = "queue_tick_lock"
    try:
        if not _get_lock(conn, lock_name, timeout_sec=1):
            return {"ok": True, "started": None, "note": "Dialer locked"}

        reconcile_stuck_active_calls()
        if has_any_active_call():
            return {"ok": True, "started": None, "note": "Active call in progress"}

        row = fetch_due_followup_log(now_utc)
        if not row:
            return {"ok": True, "started": None, "note": "No due follow-up call"}

        started = start_followup_call(row)
        return {"ok": bool(started.get("ok")), "started": started}
    finally:
        try:
            _release_lock(conn, lock_name)
        except Exception:
            pass
        try:
            conn.close()
        except Exception:
            pass


async def _off_loop(fn, *args, **kwargs):
    """Run blocking DB / Exotel-HTTP work in a worker thread (see followup_calling._in_thread)."""
    return await asyncio.get_running_loop().run_in_executor(
        None, lambda: fn(*args, **kwargs)
    )


async def _runner_loop() -> None:
    if not AUTO_FOLLOWUP_ENABLED:
        print("[FOLLOWUP_RUNNER] Disabled via FOLLOWUP_AUTORUN=0")
        return

    print(f"[FOLLOWUP_RUNNER] Started (09:30–{OFFICE_HOURS_END_IST} IST)")

    while True:
        try:
            now_utc = datetime.utcnow()

            if not is_office_hours_ist(now_utc):
                next_start = _next_office_start_utc(now_utc)
                sleep_secs = max(1, int((next_start - now_utc).total_seconds()))
                await asyncio.sleep(min(sleep_secs, OFF_HOURS_SLEEP))
                continue

            await _off_loop(reconcile_stuck_active_calls)
            if await _off_loop(has_any_active_call):
                try:
                    await asyncio.wait_for(_call_end_event.wait(), timeout=ACTIVE_POLL_SLEEP)
                except asyncio.TimeoutError:
                    pass
                _call_end_event.clear()
                continue

            result = await _off_loop(_tick_followup_once)
            if result.get("ok") and result.get("started") and result["started"].get("ok"):
                while await _off_loop(has_any_active_call):
                    try:
                        await asyncio.wait_for(_call_end_event.wait(), timeout=ACTIVE_POLL_SLEEP)
                    except asyncio.TimeoutError:
                        pass
                    _call_end_event.clear()
                continue

            await asyncio.sleep(IDLE_SLEEP)
        except asyncio.CancelledError:
            print("[FOLLOWUP_RUNNER] Cancelled")
            return
        except Exception as exc:
            print("[FOLLOWUP_RUNNER] Error:", exc)
            await asyncio.sleep(5)


async def start_followup_runner() -> None:
    global _task
    if _task and not _task.done():
        return
    _task = asyncio.create_task(_runner_loop())


async def stop_followup_runner() -> None:
    global _task
    if _task and not _task.done():
        _task.cancel()
        try:
            await _task
        except asyncio.CancelledError:
            pass
    _task = None