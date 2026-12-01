# services/queue_runner.py

import asyncio
import os
from datetime import datetime, timedelta, timezone
from typing import Optional

from config import OFFICE_END_HOUR_IST, OFFICE_END_MINUTE_IST, OFFICE_HOURS_END_IST
from services.db_mysql import is_office_hours_ist, has_any_active_call
from services.queue_service import tick_queue, reconcile_stuck_active_calls

IST = timezone(timedelta(hours=5, minutes=30))
TERMINAL = {"completed", "busy", "failed", "no-answer", "canceled"}

# Toggle from env (default ON)
AUTO_QUEUE_ENABLED = os.getenv("QUEUE_AUTORUN", "1").strip() == "1"

# Sleep settings (seconds)
IDLE_SLEEP = int(os.getenv("QUEUE_AUTORUN_IDLE_SLEEP", "20"))
ACTIVE_POLL_SLEEP = int(os.getenv("QUEUE_AUTORUN_ACTIVE_SLEEP", "3"))
OFF_HOURS_SLEEP = int(os.getenv("QUEUE_AUTORUN_OFFHOURS_SLEEP", "60"))

_call_end_event = asyncio.Event()
_task: Optional[asyncio.Task] = None


def notify_call_status(call_sid: str, status: str) -> None:
    """
    Called from Twilio status webhook.
    If a terminal status arrives -> wake the runner immediately.
    """
    s = (status or "").strip().lower()
    if s in TERMINAL:
        _call_end_event.set()


def _next_office_start_utc(now_utc: datetime) -> datetime:
    """
    Returns next office start time (09:30 IST) as naive UTC datetime.
    """
    dt_ist = now_utc.replace(tzinfo=timezone.utc).astimezone(IST)
    d = dt_ist.date()

    # Weekend → next Monday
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


async def _off_loop(fn, *args, **kwargs):
    """Run blocking DB / Exotel-HTTP work in a worker thread (see followup_calling._in_thread)."""
    return await asyncio.get_running_loop().run_in_executor(
        None, lambda: fn(*args, **kwargs)
    )


async def _runner_loop() -> None:
    """
    Sequential auto-calling loop:
    - Office hours only (09:30–18:00 IST)
    - Exactly one active call at a time
    - Webhook-driven with polling fallback
    """
    if not AUTO_QUEUE_ENABLED:
        print("[QUEUE_RUNNER] Disabled via QUEUE_AUTORUN=0")
        return

    print(f"[QUEUE_RUNNER] Started (09:30–{OFFICE_HOURS_END_IST} IST)")

    while True:
        try:
            now_utc = datetime.utcnow()

            # Off-hours handling
            if not is_office_hours_ist(now_utc):
                next_start = _next_office_start_utc(now_utc)
                sleep_secs = max(1, int((next_start - now_utc).total_seconds()))
                await asyncio.sleep(min(sleep_secs, OFF_HOURS_SLEEP))
                continue
            
            # Repair missed Exotel terminal callbacks before blocking the queue.
            await _off_loop(reconcile_stuck_active_calls)
            # Active call → wait
            if await _off_loop(has_any_active_call):
                try:
                    await asyncio.wait_for(
                        _call_end_event.wait(),
                        timeout=ACTIVE_POLL_SLEEP,
                    )
                except asyncio.TimeoutError:
                    pass
                _call_end_event.clear()
                continue

            # Start exactly one queued call
            result = await _off_loop(tick_queue, max_calls=1)

            if result.get("ok") and result.get("count", 0) > 0:
                while await _off_loop(has_any_active_call):
                    try:
                        await asyncio.wait_for(
                            _call_end_event.wait(),
                            timeout=ACTIVE_POLL_SLEEP,
                        )
                    except asyncio.TimeoutError:
                        pass
                    _call_end_event.clear()
                continue

            # Nothing to do
            await asyncio.sleep(IDLE_SLEEP)

        except asyncio.CancelledError:
            print("[QUEUE_RUNNER] Cancelled")
            return
        except Exception as exc:
            print("[QUEUE_RUNNER] Error:", exc)
            await asyncio.sleep(5)


async def start_queue_runner() -> None:
    global _task
    if _task and not _task.done():
        return
    _task = asyncio.create_task(_runner_loop())


async def stop_queue_runner() -> None:
    global _task
    if _task and not _task.done():
        _task.cancel()
        try:
            await _task
        except asyncio.CancelledError:
            pass
    _task = None
