# services/scheduled_calls_updater.py
"""
Daily Scheduled Calls Updater Cron.

Runs once daily at SCHEDULE_UPDATE_CRON_HOUR_IST:SCHEDULE_UPDATE_CRON_MINUTE_IST IST
(default 06:15 PM IST / 18:15 IST, configured via .env).

Updates all user_call_logs records whose schedule_call_date is scheduled for tomorrow.
"""
from __future__ import annotations

import asyncio
from datetime import date, datetime, timedelta, timezone
from typing import Optional

from config import (
    SCHEDULE_UPDATE_CRON_ENABLED,
    SCHEDULE_UPDATE_CRON_HOUR_IST,
    SCHEDULE_UPDATE_CRON_MINUTE_IST,
)
from services.db_mysql import update_tomorrow_scheduled_user_call_logs

IST = timezone(timedelta(hours=5, minutes=30))

_last_run_date: Optional[date] = None
_task: Optional[asyncio.Task] = None


def _now_ist() -> datetime:
    return datetime.now(IST)


def _seconds_until_run_time(now_ist: datetime) -> float:
    """
    Calculate seconds until today's run time (SCHEDULE_UPDATE_CRON_HOUR_IST:SCHEDULE_UPDATE_CRON_MINUTE_IST IST).
    If that time has already passed today, calculate seconds until tomorrow's run time.
    """
    target = now_ist.replace(
        hour=SCHEDULE_UPDATE_CRON_HOUR_IST,
        minute=SCHEDULE_UPDATE_CRON_MINUTE_IST,
        second=0,
        microsecond=0,
    )
    if now_ist >= target:
        target += timedelta(days=1)
    return (target - now_ist).total_seconds()


def run_tomorrow_scheduled_calls_update() -> int:
    """
    Separate function to update user_call_logs records scheduled for tomorrow.
    Can be called directly or executed via background cron loop.
    """
    print(
        f"[SCHEDULED_CALLS_UPDATER] Executing update for user_call_logs scheduled for tomorrow at {_now_ist().isoformat()}"
    )
    affected = update_tomorrow_scheduled_user_call_logs()
    print(
        f"[SCHEDULED_CALLS_UPDATER] Update completed. Affected records: {affected}"
    )
    return affected


async def _scheduled_calls_updater_loop() -> None:
    """
    Background asyncio loop.
    Sleeps until target time IST (e.g. 06:15 PM IST) each day,
    then updates user_call_logs records scheduled for tomorrow.
    """
    global _last_run_date

    if not SCHEDULE_UPDATE_CRON_ENABLED:
        print("[SCHEDULED_CALLS_UPDATER] Disabled via SCHEDULE_UPDATE_CRON_ENABLED=0")
        return

    print(
        f"[SCHEDULED_CALLS_UPDATER] Started — daily run at "
        f"{SCHEDULE_UPDATE_CRON_HOUR_IST:02d}:{SCHEDULE_UPDATE_CRON_MINUTE_IST:02d} IST"
    )

    while True:
        try:
            now_ist = _now_ist()
            secs = _seconds_until_run_time(now_ist)

            print(
                f"[SCHEDULED_CALLS_UPDATER] Next scheduled run in "
                f"{int(secs // 3600)}h {int((secs % 3600) // 60)}m {int(secs % 60)}s"
            )

            # Sleep in chunks of max 1 hour (3600s)
            while secs > 0:
                chunk = min(secs, 3600)
                await asyncio.sleep(chunk)
                secs -= chunk

            today = _now_ist().date()
            if _last_run_date == today:
                await asyncio.sleep(60)
                continue

            _last_run_date = today

            loop = asyncio.get_event_loop()
            await loop.run_in_executor(None, run_tomorrow_scheduled_calls_update)

        except asyncio.CancelledError:
            print("[SCHEDULED_CALLS_UPDATER] Cancelled")
            return
        except Exception as exc:
            print(f"[SCHEDULED_CALLS_UPDATER] Unexpected error: {exc}")
            await asyncio.sleep(300)


async def start_scheduled_calls_updater() -> None:
    global _task
    if _task and not _task.done():
        return
    _task = asyncio.create_task(_scheduled_calls_updater_loop())


async def stop_scheduled_calls_updater() -> None:
    global _task
    if _task and not _task.done():
        _task.cancel()
        try:
            await _task
        except asyncio.CancelledError:
            pass
    _task = None
