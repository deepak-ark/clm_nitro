from __future__ import annotations

import asyncio
import os
from datetime import date, datetime
from datetime import date, datetime, timezone, timedelta

from services.db_mysql import DB_ENABLED, _get_conn


IST = timezone(timedelta(hours=5, minutes=30), name="IST")

CONTACT_AUTO_INACTIVATE_ENABLED = (
    os.getenv("CONTACT_AUTO_INACTIVATE_ENABLED", "1").strip().lower()
    not in {"0", "false", "no", "off"}
)

CONTACT_AUTO_INACTIVATE_HOUR = int(os.getenv("CONTACT_AUTO_INACTIVATE_HOUR", "19"))
CONTACT_AUTO_INACTIVATE_MINUTE = int(os.getenv("CONTACT_AUTO_INACTIVATE_MINUTE", "30"))

_last_run_date: date | None = None


def inactivate_all_active_contacts() -> int:
    """
    Make all active contacts inactive.

    In this project:
    is_active = 0 means active
    is_active = 1 means inactive
    """

    if not DB_ENABLED:
        print("[CONTACT_AUTO_INACTIVATOR] DB is disabled, skipping.")
        return 0

    conn = _get_conn()
    if conn is None:
        print("[CONTACT_AUTO_INACTIVATOR] Could not get DB connection.")
        return 0

    try:
        with conn.cursor() as cur:
            cur.execute(
                """
                UPDATE contacts
                SET is_active = 1,
                    updated_at = NOW(6)
                WHERE is_active = 0
                """
            )
            affected = cur.rowcount or 0

        conn.commit()
        print(
            f"[CONTACT_AUTO_INACTIVATOR] Marked {affected} active contacts as inactive."
        )
        return affected

    except Exception as e:
        try:
            conn.rollback()
        except Exception:
            pass

        print("[CONTACT_AUTO_INACTIVATOR] Failed to inactivate contacts:", e)
        return 0

    finally:
        conn.close()


async def contact_auto_inactivator_runner():
    """
    Runs forever in background.

    Every day after 7:30 PM IST, it sets contacts.is_active = 1
    so next day those contacts will not be dialed by queue/follow-up.
    """

    global _last_run_date

    if not CONTACT_AUTO_INACTIVATE_ENABLED:
        print("[CONTACT_AUTO_INACTIVATOR] Disabled by env.")
        return

    print(
        "[CONTACT_AUTO_INACTIVATOR] Started. "
        f"Daily run time: {CONTACT_AUTO_INACTIVATE_HOUR:02d}:"
        f"{CONTACT_AUTO_INACTIVATE_MINUTE:02d} IST"
    )

    while True:
        try:
            now = datetime.now(IST)
            today = now.date()

            should_run_now = (
                now.hour > CONTACT_AUTO_INACTIVATE_HOUR
                or (
                    now.hour == CONTACT_AUTO_INACTIVATE_HOUR
                    and now.minute >= CONTACT_AUTO_INACTIVATE_MINUTE
                )
            )

            if should_run_now and _last_run_date != today:
                print(
                    "[CONTACT_AUTO_INACTIVATOR] Daily inactivation started at",
                    now.isoformat(),
                )

                await asyncio.get_event_loop().run_in_executor(
                    None, inactivate_all_active_contacts
                )

                _last_run_date = today

                print(
                    "[CONTACT_AUTO_INACTIVATOR] Daily inactivation completed for",
                    today.isoformat(),
                )

            # Check every 60 seconds
            await asyncio.sleep(60)

        except asyncio.CancelledError:
            print("[CONTACT_AUTO_INACTIVATOR] Cancelled.")
            raise

        except Exception as e:
            print("[CONTACT_AUTO_INACTIVATOR] Runner error:", e)
            await asyncio.sleep(60)