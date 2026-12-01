# services/db_mysql.py
from __future__ import annotations

import json
import os
import re
from datetime import datetime, timedelta, timezone

# from typing import Optional, List, Dict, Tuple
from typing import Any, Dict, List, Optional, Set, Tuple

from config import (
    EXOTEL_CALLER_ID,
    MYSQL_DB,
    MYSQL_HOST,
    MYSQL_PASSWORD,
    MYSQL_PORT,
    MYSQL_USER,
    OFFICE_END_HOUR_IST,
    OFFICE_END_MINUTE_IST,
    OFFICE_HOURS_END_IST,
    QUEUE_MAX_ATTEMPTS,
)

"""
MySQL helpers.

This module is imported at app startup.
If mysql-connector isn't available, we degrade gracefully to DB_ENABLED=False.
"""

try:
    import mysql.connector  # type: ignore
    from mysql.connector import pooling  # type: ignore
except Exception:
    mysql = None  # type: ignore
    pooling = None  # type: ignore

# Enable DB only if we have basic connection info and mysql driver exists
DB_ENABLED = bool(MYSQL_HOST and MYSQL_USER and MYSQL_DB and pooling is not None)

pool: Optional["pooling.MySQLConnectionPool"] = None

if DB_ENABLED:
    try:
        pool = pooling.MySQLConnectionPool(
            pool_name="ai_call_pool",
            pool_size=5,
            host=MYSQL_HOST,
            port=int(MYSQL_PORT),
            user=MYSQL_USER,
            password=MYSQL_PASSWORD,
            database=MYSQL_DB,
            charset="utf8mb4",
            collation="utf8mb4_unicode_ci",
        )
        print("[DB] MySQL connection pool created")
    except Exception as e:
        print("[DB] Failed to create MySQL pool:", e)
        DB_ENABLED = False
else:
    print(
        "[DB] MySQL not fully configured or driver missing; running without DB persistence."
    )
    print(
        "[DB] MySQL not fully configured or driver missing; running without DB persistence."
    )


def _get_conn():
    """
    Get a connection from the pool, or None if DB is disabled.
    """
    if not DB_ENABLED or pool is None:
        return None
    conn = pool.get_connection()
    try:
        conn.autocommit = (
            True  # IMPORTANT: prevents "transaction already in progress" after SELECT
        )
    except Exception:
        pass
    return conn


def _parse_ts(ts_iso: str) -> datetime:
    """
    Convert ISO8601 string (like '2025-01-01T10:20:30.123456Z')
    into a Python datetime for MySQL DATETIME(6).
    """
    try:
        if ts_iso.endswith("Z"):
            ts_iso = ts_iso[:-1]
        return datetime.fromisoformat(ts_iso)
    except Exception:
        return datetime.utcnow()


def _digits_only(value: str) -> str:
    return re.sub(r"\D", "", str(value or ""))


def _is_exotel_caller_id(phone: str) -> bool:
    """
    True when the given phone is our own Exotel caller ID,
    for example 01141186909 / +911141186909.
    """
    p = _digits_only(phone)
    caller = _digits_only(EXOTEL_CALLER_ID)

    if not p or not caller:
        return False

    return p == caller or p.endswith(caller[-10:]) or caller.endswith(p[-10:])


def _clean_customer_phone_for_calls(phone: str) -> str:
    """
    Dashboard calls.phone should store customer phone only.
    Never store our Exotel caller ID as the customer phone.
    """
    phone = str(phone or "").strip()

    if not phone:
        return ""

    if _is_exotel_caller_id(phone):
        return ""

    return phone


# ------------- WRITE HELPERS (CALLS / MESSAGES) -------------

# ------------- CUSTOM CALL HELPERS -------------

_CUSTOM_CALL_TABLES_READY = False


def _ensure_custom_call_tables(conn) -> bool:
    """
    Create the isolated tables used by /api/custom-call.

    Custom API calls must not write into the normal `calls` / `messages` tables.
    """
    global _CUSTOM_CALL_TABLES_READY

    if _CUSTOM_CALL_TABLES_READY:
        return True

    try:
        with conn.cursor() as cur:
            cur.execute(
                """
                CREATE TABLE IF NOT EXISTS custom_calls (
                    id BIGINT UNSIGNED NOT NULL AUTO_INCREMENT,
                    call_sid VARCHAR(128) NOT NULL,
                    phone VARCHAR(32) NULL,
                    direction VARCHAR(32) NOT NULL DEFAULT 'outbound',
                    status VARCHAR(64) NOT NULL DEFAULT 'initiated',
                    started_at DATETIME(6) NULL,
                    ended_at DATETIME(6) NULL,
                    prompt LONGTEXT NULL,
                    intro_script TEXT NULL,
                    metadata_json LONGTEXT NULL,
                    created_at DATETIME(6) NOT NULL DEFAULT CURRENT_TIMESTAMP(6),
                    updated_at DATETIME(6) NOT NULL DEFAULT CURRENT_TIMESTAMP(6) ON UPDATE CURRENT_TIMESTAMP(6),
                    PRIMARY KEY (id),
                    UNIQUE KEY uq_custom_calls_call_sid (call_sid),
                    KEY idx_custom_calls_status_started (status, started_at),
                    KEY idx_custom_calls_phone_started (phone, started_at)
                ) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci
                """
            )

            cur.execute(
                """
                CREATE TABLE IF NOT EXISTS custom_messages (
                    id BIGINT UNSIGNED NOT NULL AUTO_INCREMENT,
                    custom_call_id BIGINT UNSIGNED NOT NULL,
                    call_sid VARCHAR(128) NOT NULL,
                    role VARCHAR(32) NOT NULL,
                    text LONGTEXT NULL,
                    ts DATETIME(6) NOT NULL,
                    created_at DATETIME(6) NOT NULL DEFAULT CURRENT_TIMESTAMP(6),
                    PRIMARY KEY (id),
                    KEY idx_custom_messages_call_sid_ts (call_sid, ts, id),
                    KEY idx_custom_messages_role (role),
                    CONSTRAINT fk_custom_messages_custom_call
                        FOREIGN KEY (custom_call_id)
                        REFERENCES custom_calls(id)
                        ON DELETE CASCADE
                ) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci
                """
            )

        conn.commit()
        _CUSTOM_CALL_TABLES_READY = True
        return True

    except Exception as e:
        print("[DB] Error ensuring custom call tables:", e)
        return False


def is_custom_call_sid(call_sid: str) -> bool:
    """
    Return True if this call_sid belongs to /api/custom-call.
    """
    if not DB_ENABLED or not call_sid:
        return False

    conn = _get_conn()
    if conn is None:
        return False

    try:
        if not _ensure_custom_call_tables(conn):
            return False

        with conn.cursor(buffered=True) as cur:
            cur.execute(
                "SELECT id FROM custom_calls WHERE call_sid=%s LIMIT 1",
                (call_sid,),
            )
            return cur.fetchone() is not None

    except Exception as e:
        print("[DB] Error in is_custom_call_sid:", e)
        return False

    finally:
        try:
            conn.close()
        except Exception:
            pass


def _custom_call_exists_with_conn(conn, call_sid: str) -> bool:
    if not call_sid:
        return False

    if not _ensure_custom_call_tables(conn):
        return False

    with conn.cursor(buffered=True) as cur:
        cur.execute(
            "SELECT id FROM custom_calls WHERE call_sid=%s LIMIT 1",
            (call_sid,),
        )
        return cur.fetchone() is not None


def save_custom_call_to_db(
    call_sid: str,
    phone: str,
    status: str,
    started_at_iso: str,
    prompt: str = "",
    intro_script: str = "",
    metadata: Optional[Dict[str, Any]] = None,
):
    """
    Insert/update a /api/custom-call row in `custom_calls`.
    This intentionally does not touch the normal `calls` table.
    """
    if not DB_ENABLED or not call_sid:
        return

    phone = _clean_customer_phone_for_calls(phone)

    conn = _get_conn()
    if conn is None:
        return

    try:
        if not _ensure_custom_call_tables(conn):
            return

        started_at = _parse_ts(started_at_iso)

        try:
            metadata_json = json.dumps(metadata or {}, ensure_ascii=False)
        except Exception:
            metadata_json = "{}"

        with conn.cursor() as cur:
            cur.execute(
                """
                INSERT INTO custom_calls
                    (call_sid, phone, direction, status, started_at, prompt, intro_script, metadata_json)
                VALUES
                    (%s, %s, 'outbound', %s, %s, %s, %s, %s)
                ON DUPLICATE KEY UPDATE
                    phone = CASE
                        WHEN VALUES(phone) IS NULL OR VALUES(phone) = '' THEN phone
                        ELSE VALUES(phone)
                    END,
                    direction = VALUES(direction),
                    status = VALUES(status),
                    started_at = COALESCE(started_at, VALUES(started_at)),
                    prompt = CASE
                        WHEN VALUES(prompt) IS NULL OR VALUES(prompt) = '' THEN prompt
                        ELSE VALUES(prompt)
                    END,
                    intro_script = CASE
                        WHEN VALUES(intro_script) IS NULL OR VALUES(intro_script) = '' THEN intro_script
                        ELSE VALUES(intro_script)
                    END,
                    metadata_json = CASE
                        WHEN VALUES(metadata_json) IS NULL OR VALUES(metadata_json) = '' THEN metadata_json
                        ELSE VALUES(metadata_json)
                    END
                """,
                (
                    call_sid,
                    phone,
                    status,
                    started_at,
                    prompt or "",
                    intro_script or "",
                    metadata_json,
                ),
            )

        conn.commit()

    except Exception as e:
        print("[DB] Error in save_custom_call_to_db:", e)

    finally:
        conn.close()


def update_custom_call_status_in_db(call_sid: str, status: str):
    """
    Update status in `custom_calls` only.
    """
    if not DB_ENABLED or not call_sid:
        return

    status = str(status or "").strip().lower().replace("_", "-").replace(" ", "-")
    status = {
        "in-progress": "answered",
        "inprogress": "answered",
        "created": "initiated",
        "queued": "initiated",
        "ringing": "initiated",
        "noanswer": "no-answer",
        "cancelled": "canceled",
    }.get(status, status or "unknown")

    conn = _get_conn()
    if conn is None:
        return

    try:
        if not _ensure_custom_call_tables(conn):
            return

        ended_statuses = {
            "completed",
            "busy",
            "failed",
            "no-answer",
            "canceled",
            "callback",
        }

        with conn.cursor() as cur:
            if status in ended_statuses:
                cur.execute(
                    """
                    UPDATE custom_calls
                    SET status = %s,
                        ended_at = COALESCE(ended_at, NOW(6))
                    WHERE call_sid = %s
                    """,
                    (status, call_sid),
                )
            else:
                cur.execute(
                    """
                    UPDATE custom_calls
                    SET status = %s
                    WHERE call_sid = %s
                    """,
                    (status, call_sid),
                )

        conn.commit()

    except Exception as e:
        print("[DB] Error in update_custom_call_status_in_db:", e)

    finally:
        conn.close()


def insert_custom_message_in_db(call_sid: str, role: str, text: str, ts_iso: str):
    """
    Insert transcript/summary message into `custom_messages` only.
    """
    if not DB_ENABLED or not call_sid:
        return

    conn = _get_conn()
    if conn is None:
        return

    try:
        if not _ensure_custom_call_tables(conn):
            return

        ts_dt = _parse_ts(ts_iso)

        with conn.cursor() as cur:
            cur.execute(
                """
                INSERT INTO custom_messages (custom_call_id, call_sid, role, text, ts)
                SELECT id, %s, %s, %s, %s
                FROM custom_calls
                WHERE call_sid = %s
                """,
                (call_sid, role, text, ts_dt, call_sid),
            )

            if cur.rowcount == 0:
                print(
                    f"[DB] insert_custom_message_in_db skipped: no custom_calls row found for call_sid={call_sid}"
                )

        conn.commit()

    except Exception as e:
        print("[DB] Error in insert_custom_message_in_db:", e)

    finally:
        conn.close()


def fetch_custom_messages_for_call_sid(call_sid: str) -> List[Dict]:
    """
    Fetch transcript/summary messages from `custom_messages`.
    """
    if not DB_ENABLED or not call_sid:
        return []

    conn = _get_conn()
    if conn is None:
        return []

    msgs: List[Dict] = []

    try:
        if not _ensure_custom_call_tables(conn):
            return []

        with conn.cursor() as cur:
            cur.execute(
                """
                SELECT role, text, ts
                FROM custom_messages
                WHERE call_sid = %s
                ORDER BY ts ASC, id ASC
                """,
                (call_sid,),
            )

            for role, text, ts_dt in cur.fetchall():
                ts_iso = (
                    ts_dt.isoformat() + "Z" if isinstance(ts_dt, datetime) else None
                )
                msgs.append({"role": role, "text": text, "ts": ts_iso})

    except Exception as e:
        print("[DB] Error in fetch_custom_messages_for_call_sid:", e)

    finally:
        conn.close()

    return msgs


def fetch_custom_call_status_by_sid(call_sid: str) -> Optional[str]:
    if not DB_ENABLED or not call_sid:
        return None

    conn = _get_conn()
    if conn is None:
        return None

    try:
        if not _ensure_custom_call_tables(conn):
            return None

        with conn.cursor() as cur:
            cur.execute(
                "SELECT status FROM custom_calls WHERE call_sid = %s ORDER BY id DESC LIMIT 1",
                (call_sid,),
            )
            row = cur.fetchone()
            return row[0] if row else None

    except Exception as e:
        print("[DB] Error in fetch_custom_call_status_by_sid:", e)
        return None

    finally:
        conn.close()


def fetch_custom_ai_summary_for_call_sid(call_sid: str) -> Optional[str]:
    if not DB_ENABLED or not call_sid:
        return None

    conn = _get_conn()
    if conn is None:
        return None

    try:
        if not _ensure_custom_call_tables(conn):
            return None

        with conn.cursor() as cur:
            cur.execute(
                """
                SELECT text
                FROM custom_messages
                WHERE call_sid = %s AND role = 'ai_summary'
                ORDER BY id DESC
                LIMIT 1
                """,
                (call_sid,),
            )
            row = cur.fetchone()
            return row[0] if row else None

    except Exception as e:
        print("[DB] Error in fetch_custom_ai_summary_for_call_sid:", e)
        return None

    finally:
        conn.close()


def fetch_custom_call_result_payload(call_sid: str) -> Dict[str, Any]:
    status = fetch_custom_call_status_by_sid(call_sid)
    messages = fetch_custom_messages_for_call_sid(call_sid)
    summary = fetch_custom_ai_summary_for_call_sid(call_sid)

    conversation = []

    for m in messages:
        role = (m.get("role") or "").strip().lower()

        if role in {"human", "ai"}:
            conversation.append(
                {
                    "role": role,
                    "text": m.get("text") or "",
                    "ts": m.get("ts"),
                }
            )

    return {
        "sid": call_sid,
        "status": status,
        "conversation": conversation,
        "summary": summary,
        "summary_ready": bool(summary),
    }


def save_call_to_db(call_sid: str, phone: str, status: str, started_at_iso: str):
    """
    Insert or update a call row in `calls` table.
    Tries to write `direction='outbound'` if the column exists.
    """
    if not DB_ENABLED or not call_sid:
        return

    phone = _clean_customer_phone_for_calls(phone)

    conn = _get_conn()
    if conn is None:
        return
    try:
        if _custom_call_exists_with_conn(conn, call_sid):
            save_custom_call_to_db(call_sid, phone or "", status, started_at_iso)
            return
        started_at = _parse_ts(started_at_iso)
        with conn.cursor() as cur:
            # Prefer schema with direction
            try:
                cur.execute(
                    """
                    INSERT INTO calls (call_sid, phone, direction, status, started_at)
                    VALUES (%s, %s, 'outbound', %s, %s)
                    ON DUPLICATE KEY UPDATE
                        phone = CASE
                            WHEN VALUES(phone) IS NULL OR VALUES(phone) = '' THEN phone
                            ELSE VALUES(phone)
                        END,
                        direction = VALUES(direction),
                        status = VALUES(status),
                        started_at = VALUES(started_at)
                    """,
                    (call_sid, phone, status, started_at),
                )
            except Exception:
                # Backward-compatible fallback if direction column isn't present
                cur.execute(
                    """
                    INSERT INTO calls (call_sid, phone, status, started_at)
                    VALUES (%s, %s, %s, %s)
                    ON DUPLICATE KEY UPDATE
                        phone = VALUES(phone),
                        status = VALUES(status),
                        started_at = VALUES(started_at)
                    """,
                    (call_sid, phone, status, started_at),
                )
        conn.commit()
    except Exception as e:
        print("[DB] Error in save_call_to_db:", e)
    finally:
        try:
            conn.close()
        except Exception:
            pass


def update_call_status_in_db(call_sid: str, status: str):
    """
    Update call status; for completed/terminal states also set ended_at.
    """
    if not DB_ENABLED or not call_sid:
        return

    status = str(status or "").strip().lower().replace("_", "-").replace(" ", "-")
    status = {
        "in-progress": "answered",
        "inprogress": "answered",
        "created": "initiated",
        "queued": "initiated",
        "ringing": "initiated",
        "noanswer": "no-answer",
        "cancelled": "canceled",
    }.get(status, status or "unknown")

    conn = _get_conn()
    if conn is None:
        return

    try:
        if _custom_call_exists_with_conn(conn, call_sid):
            update_custom_call_status_in_db(call_sid, status)
            return
        ended_statuses = {
            "completed",
            "busy",
            "failed",
            "no-answer",
            "canceled",
            "callback",
        }

        with conn.cursor() as cur:
            if status in ended_statuses:
                cur.execute(
                    """
                    UPDATE calls
                    SET status = %s,
                        ended_at = COALESCE(ended_at, NOW(6))
                    WHERE call_sid = %s
                    """,
                    (status, call_sid),
                )
            else:
                cur.execute(
                    """
                    UPDATE calls
                    SET status = %s
                    WHERE call_sid = %s
                    """,
                    (status, call_sid),
                )

        conn.commit()

    except Exception as e:
        print("[DB] Error in update_call_status_in_db:", e)

    finally:
        try:
            conn.close()
        except Exception:
            pass


def insert_message_in_db(call_sid: str, role: str, text: str, ts_iso: str):
    """
    Insert a transcript message row into `messages`.
    Uses call_sid to find the call_id FK.
    """
    if not DB_ENABLED or not call_sid:
        return
    conn = _get_conn()
    if conn is None:
        return
    try:
        if _custom_call_exists_with_conn(conn, call_sid):
            insert_custom_message_in_db(call_sid, role, text, ts_iso)
            return
        ts_dt = _parse_ts(ts_iso)
        with conn.cursor() as cur:
            cur.execute(
                """
                INSERT INTO messages (call_id, call_sid, role, text, ts)
                SELECT id, %s, %s, %s, %s
                FROM calls
                WHERE call_sid = %s
                """,
                (call_sid, role, text, ts_dt, call_sid),
            )
            if cur.rowcount == 0:
                print(
                    f"[DB] insert_message_in_db skipped: no calls row found for call_sid={call_sid}"
                )
        conn.commit()
    except Exception as e:
        print("[DB] Error in insert_message_in_db:", e)
    finally:
        try:
            conn.close()
        except Exception:
            pass


# ------------- SIMPLE READ HELPERS (CALLS / MESSAGES) -------------


def fetch_calls(limit: int = 200) -> List[Dict]:
    """
    Fetch recent calls from MySQL for dashboard/list views.
    Returns: { sid, phone, status, started_at }
    """
    if not DB_ENABLED:
        return []
    conn = _get_conn()
    if conn is None:
        return []

    rows: List[Dict] = []
    try:
        with conn.cursor() as cur:
            cur.execute(
                """
                SELECT
                    c.call_sid,
                    c.phone,
                    c.status,
                    c.started_at,
                    EXISTS (
                        SELECT 1 FROM messages m
                        WHERE m.call_sid = c.call_sid
                          AND m.role = 'human'
                        LIMIT 1
                    ) AS has_conversation
                FROM calls c
                ORDER BY c.started_at DESC
                LIMIT %s
                """,
                (limit,),
            )
            for call_sid, phone, status, started_at, has_conv in cur.fetchall():
                started_at_iso = (
                    started_at.isoformat() + "Z"
                    if isinstance(started_at, datetime)
                    else None
                )
                rows.append(
                    {
                        "sid": call_sid,
                        "phone": phone,
                        "status": status,
                        "started_at": started_at_iso,
                        "has_conversation": bool(has_conv),
                    }
                )
    except Exception as e:
        print("[DB] Error in fetch_calls:", e)
    finally:
        conn.close()

    return rows


def fetch_messages_for_call_sid(call_sid: str) -> List[Dict]:
    """
    Fetch all messages for a given call SID from MySQL.
    Returns list[{role, text, ts}] ordered by ts.
    """
    if not DB_ENABLED or not call_sid:
        return []
    conn = _get_conn()
    if conn is None:
        return []

    msgs: List[Dict] = []
    try:
        if _custom_call_exists_with_conn(conn, call_sid):
            return fetch_custom_messages_for_call_sid(call_sid)
        with conn.cursor() as cur:
            cur.execute(
                """
                SELECT role, text, ts
                FROM messages
                WHERE call_sid = %s
                ORDER BY ts ASC, id ASC
                """,
                (call_sid,),
            )
            for role, text, ts_dt in cur.fetchall():
                ts_iso = (
                    ts_dt.isoformat() + "Z" if isinstance(ts_dt, datetime) else None
                )
                msgs.append({"role": role, "text": text, "ts": ts_iso})
    except Exception as e:
        print("[DB] Error in fetch_messages_for_call_sid:", e)
    finally:
        try:
            conn.close()
        except Exception:
            pass

    return msgs


# ------------- SEARCH + PAGINATION FOR HISTORY (CALLS) -------------


def search_calls_for_history(
    phone: Optional[str],
    start_date_str: Optional[str],
    end_date_str: Optional[str],
    page: int,
    page_size: int,
) -> Tuple[List[Dict], int]:
    """
    Search calls with optional filters and pagination.
    Returns (rows, total_count)
    rows -> { sid, phone, status, started_at, ended_at, has_conversation }
    has_conversation = True when at least one human transcript message exists.
    """
    if not DB_ENABLED:
        return [], 0
    conn = _get_conn()
    if conn is None:
        return [], 0

    rows: List[Dict] = []
    total = 0

    try:
        where = []
        params: List = []

        if phone:
            where.append("phone LIKE %s")
            params.append(f"%{phone}%")

        if start_date_str:
            try:
                start_dt = datetime.strptime(start_date_str, "%Y-%m-%d")
                where.append("started_at >= %s")
                params.append(start_dt)
            except Exception:
                pass

        if end_date_str:
            try:
                end_dt = datetime.strptime(end_date_str, "%Y-%m-%d") + timedelta(days=1)
                where.append("started_at < %s")
                params.append(end_dt)
            except Exception:
                pass

        where_sql = " AND ".join(where) if where else "1=1"

        with conn.cursor() as cur:
            cur.execute(f"SELECT COUNT(*) FROM calls WHERE {where_sql}", params)
            total = cur.fetchone()[0] or 0

        if total == 0:
            return [], 0

        if page < 1:
            page = 1
        offset = (page - 1) * page_size

        with conn.cursor() as cur:
            cur.execute(
                f"""
                SELECT
                    c.call_sid,
                    c.phone,
                    c.status,
                    c.started_at,
                    c.ended_at,
                    EXISTS (
                        SELECT 1 FROM messages m
                        WHERE m.call_sid = c.call_sid
                          AND m.role = 'human'
                        LIMIT 1
                    ) AS has_conversation
                FROM calls c
                WHERE {where_sql}
                ORDER BY c.started_at DESC
                LIMIT %s OFFSET %s
                """,
                params + [page_size, offset],
            )

            for (
                call_sid,
                phone,
                status,
                started_at,
                ended_at,
                has_conv,
            ) in cur.fetchall():
                rows.append(
                    {
                        "sid": call_sid,
                        "phone": phone,
                        "status": status,
                        "started_at": (
                            started_at.isoformat() + "Z"
                            if isinstance(started_at, datetime)
                            else None
                        ),
                        "ended_at": (
                            ended_at.isoformat() + "Z"
                            if isinstance(ended_at, datetime)
                            else None
                        ),
                        "has_conversation": bool(has_conv),
                    }
                )

    except Exception as e:
        print("[DB] Error in search_calls_for_history:", e)
    finally:
        conn.close()

    return rows, total


# ------------- CONTACTS (PHONEBOOK) HELPERS -------------

# Backward-compat: older DBs may not yet have contacts.state / contacts.city.
# We detect once and cache, so the app can run during rollout/migration.
_CONTACTS_HAS_STATE_CITY = None  # type: Optional[bool]


def _contacts_has_state_city(conn) -> bool:
    """Detect (and cache) whether the contacts table has `state` and `city` columns."""
    global _CONTACTS_HAS_STATE_CITY
    if _CONTACTS_HAS_STATE_CITY is not None:
        return bool(_CONTACTS_HAS_STATE_CITY)

    try:
        with conn.cursor() as cur:
            cur.execute("SHOW COLUMNS FROM contacts LIKE 'state'")
            has_state = cur.fetchone() is not None
            cur.execute("SHOW COLUMNS FROM contacts LIKE 'city'")
            has_city = cur.fetchone() is not None
        _CONTACTS_HAS_STATE_CITY = bool(has_state and has_city)
    except Exception:
        _CONTACTS_HAS_STATE_CITY = False

    return bool(_CONTACTS_HAS_STATE_CITY)


def insert_contact_in_db(
    phone: str,
    reference: str,
    company_name: str,
    state: str = "",
    city: str = "",
    email: str = "",
) -> int:
    """
    Insert a contact row; returns its ID.
    New contacts:
      is_delete = 0 (not deleted)
      is_active = 0 (active)
      legacy_queue_enabled = 1 (follow-up only by default)
    """
    if not DB_ENABLED or not phone:
        return 0

    conn = _get_conn()
    if conn is None:
        return 0

    new_id = 0
    try:
        now = datetime.utcnow()
        has_sc = _contacts_has_state_city(conn)

        with conn.cursor() as cur:
            if has_sc:
                cur.execute(
                    """
                    INSERT INTO contacts
                    (phone, reference, company_name, state, city, email,
                     legacy_queue_enabled, is_delete, is_active, created_at, updated_at)
                    VALUES
                    (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s)
                    """,
                    (
                        phone,
                        reference,
                        company_name,
                        state,
                        city,
                        email,
                        1,
                        0,
                        0,
                        now,
                        now,
                    ),
                )
            else:
                cur.execute(
                    """
                    INSERT INTO contacts
                    (phone, reference, company_name, email,
                     legacy_queue_enabled, is_delete, is_active, created_at, updated_at)
                    VALUES
                    (%s, %s, %s, %s, %s, %s, %s, %s, %s)
                    """,
                    (phone, reference, company_name, email, 1, 0, 0, now, now),
                )

            new_id = cur.lastrowid or 0

        conn.commit()

    except Exception as e:
        print("[DB] Error in insert_contact_in_db:", e)

    finally:
        conn.close()

    if new_id:
        try:
            create_followup_lifecycle_for_contact(int(new_id))
        except Exception as e:
            print("[DB] create_followup_lifecycle_for_contact failed:", e)

    return new_id


def delete_contact_in_db(contact_id: int):
    """
    Soft delete: mark contact as deleted (is_delete = 1).
    """
    if not DB_ENABLED or not contact_id:
        return
    conn = _get_conn()
    if conn is None:
        return
    try:
        now = datetime.utcnow()
        with conn.cursor() as cur:
            cur.execute(
                """
                UPDATE contacts
                SET is_delete = 1,
                    updated_at = %s
                WHERE id = %s
                """,
                (now, contact_id),
            )
        conn.commit()
    except Exception as e:
        print("[DB] Error in delete_contact_in_db (soft delete):", e)
    finally:
        conn.close()


def update_contact_in_db(
    contact_id: int,
    phone: str,
    reference: str,
    company_name: str,
    state: str = "",
    city: str = "",
    email: str = "",
):
    """
    Update phone, reference, company_name, state, city, email for a contact row by ID.
    """
    if not DB_ENABLED or not contact_id:
        return
    conn = _get_conn()
    if conn is None:
        return
    try:
        now = datetime.utcnow()
        has_sc = _contacts_has_state_city(conn)
        with conn.cursor() as cur:
            if has_sc:
                cur.execute(
                    """
                    UPDATE contacts
                    SET phone = %s,
                        reference = %s,
                        company_name = %s,
                        state = %s,
                        city = %s,
                        email = %s,
                        updated_at = %s
                    WHERE id = %s
                    """,
                    (
                        phone,
                        reference,
                        company_name,
                        state,
                        city,
                        email,
                        now,
                        contact_id,
                    ),
                )
            else:
                cur.execute(
                    """
                    UPDATE contacts
                    SET phone = %s,
                        reference = %s,
                        company_name = %s,
                        email = %s,
                        updated_at = %s
                    WHERE id = %s
                    """,
                    (phone, reference, company_name, email, now, contact_id),
                )
        conn.commit()
    except Exception as e:
        print("[DB] Error in update_contact_in_db:", e)
    finally:
        conn.close()


def set_contact_active_in_db(contact_id: int, is_active: int):
    """
    Set is_active flag:
      0 = active (call allowed)
      1 = inactive (call blocked)
    """
    if not DB_ENABLED or not contact_id:
        return
    conn = _get_conn()
    if conn is None:
        return
    try:
        now = datetime.utcnow()
        with conn.cursor() as cur:
            cur.execute(
                """
                UPDATE contacts
                SET is_active = %s,
                    updated_at = %s
                WHERE id = %s
                """,
                (0 if str(is_active) == "0" else 1, now, contact_id),
            )
        conn.commit()
    except Exception as e:
        print("[DB] Error in set_contact_active_in_db:", e)
    finally:
        conn.close()


def contact_exists_with_phone(phone: str, exclude_id: Optional[int] = None) -> bool:
    """
    Returns True if a non-deleted contact with the given phone already exists.
    """
    if not DB_ENABLED or not phone:
        return False
    conn = _get_conn()
    if conn is None:
        return False

    try:
        with conn.cursor() as cur:
            if exclude_id is None:
                cur.execute(
                    """
                    SELECT id FROM contacts
                    WHERE phone = %s AND is_delete = 0
                    LIMIT 1
                    """,
                    (phone,),
                )
            else:
                cur.execute(
                    """
                    SELECT id FROM contacts
                    WHERE phone = %s AND is_delete = 0 AND id <> %s
                    LIMIT 1
                    """,
                    (phone, exclude_id),
                )
            return cur.fetchone() is not None
    except Exception as e:
        print("[DB] Error in contact_exists_with_phone:", e)
        return False
    finally:
        conn.close()


def contact_exists_any_with_phone(phone: str) -> bool:
    """
    Returns True if ANY contact row exists with the given phone (including soft-deleted).
    Used for bulk upload: "skip if exists in DB".
    """
    if not DB_ENABLED or not phone:
        return False
    conn = _get_conn()
    if conn is None:
        return False

    try:
        with conn.cursor() as cur:
            cur.execute(
                "SELECT id FROM contacts WHERE phone = %s LIMIT 1",
                (phone,),
            )
            return cur.fetchone() is not None
    except Exception as e:
        print("[DB] Error in contact_exists_any_with_phone:", e)
        return False
    finally:
        try:
            conn.close()
        except Exception:
            pass


def fetch_contacts_from_db(
    search: Optional[str],
    page: int,
    page_size: int,
    state: Optional[str] = None,
    city: Optional[str] = None,
) -> Tuple[List[Dict], int]:
    """
    Fetch contacts (non-deleted only) with optional search and pagination.

    Returns (rows, total_count)
    rows include queue fields:
      call_state, attempt_count, last_outcome, next_attempt_at
    """
    if not DB_ENABLED:
        return [], 0
    conn = _get_conn()
    if conn is None:
        return [], 0

    rows: List[Dict] = []
    total = 0

    try:
        has_sc = _contacts_has_state_city(conn)

        where = ["c.is_delete = 0"]
        params: List = []

        if search:
            like = f"%{search}%"
            if has_sc:
                where.append(
                    "(c.phone LIKE %s OR c.reference LIKE %s OR c.company_name LIKE %s OR c.state LIKE %s OR c.city LIKE %s)"
                )
                params.extend([like, like, like, like, like])
            else:
                where.append(
                    "(c.phone LIKE %s OR c.reference LIKE %s OR c.company_name LIKE %s)"
                )
                params.extend([like, like, like])

        if has_sc:
            if state:
                where.append("c.state LIKE %s")
                params.append(f"%{state}%")
            if city:
                where.append("c.city LIKE %s")
                params.append(f"%{city}%")

        where_sql = " AND ".join(where)

        with conn.cursor() as cur:
            cur.execute(f"SELECT COUNT(*) FROM contacts c WHERE {where_sql}", params)
            total = cur.fetchone()[0] or 0

        if total == 0:
            return [], 0

        if page < 1:
            page = 1
        offset = (page - 1) * page_size

        with conn.cursor() as cur:
            if has_sc:
                cur.execute(
                    f"""
                    SELECT
                        c.id, c.phone, c.reference, c.company_name, c.state, c.city,
                        COALESCE(c.email, '') AS email,
                        c.is_active, c.created_at,
                        COALESCE(s.state,'pending') AS call_state,
                        COALESCE(s.attempt_count,0) AS attempt_count,
                        s.last_outcome,
                        s.next_attempt_at
                    FROM contacts c
                    LEFT JOIN contact_call_state s ON s.contact_id = c.id
                    WHERE {where_sql}
                    ORDER BY c.created_at DESC, c.id DESC
                    LIMIT %s OFFSET %s
                    """,
                    params + [page_size, offset],
                )
                for (
                    cid,
                    phone,
                    reference,
                    company_name,
                    c_state,
                    c_city,
                    email,
                    is_active,
                    created_at,
                    call_state,
                    attempt_count,
                    last_outcome,
                    next_attempt_at,
                ) in cur.fetchall():
                    rows.append(
                        {
                            "id": cid,
                            "phone": phone,
                            "reference": reference,
                            "company_name": company_name,
                            "state": c_state or "",
                            "city": c_city or "",
                            "email": email or "",
                            "is_active": 0 if str(is_active) == "0" else 1,
                            "created_at": (
                                created_at.isoformat() + "Z"
                                if isinstance(created_at, datetime)
                                else None
                            ),
                            "call_state": call_state,
                            "attempt_count": int(attempt_count or 0),
                            "last_outcome": last_outcome,
                            "next_attempt_at": (
                                next_attempt_at.isoformat() + "Z"
                                if isinstance(next_attempt_at, datetime)
                                else None
                            ),
                        }
                    )
            else:
                cur.execute(
                    f"""
                    SELECT
                        c.id, c.phone, c.reference, c.company_name,
                        COALESCE(c.email, '') AS email,
                        c.is_active, c.created_at,
                        COALESCE(s.state,'pending') AS call_state,
                        COALESCE(s.attempt_count,0) AS attempt_count,
                        s.last_outcome,
                        s.next_attempt_at
                    FROM contacts c
                    LEFT JOIN contact_call_state s ON s.contact_id = c.id
                    WHERE {where_sql}
                    ORDER BY c.created_at DESC, c.id DESC
                    LIMIT %s OFFSET %s
                    """,
                    params + [page_size, offset],
                )
                for (
                    cid,
                    phone,
                    reference,
                    company_name,
                    email,
                    is_active,
                    created_at,
                    call_state,
                    attempt_count,
                    last_outcome,
                    next_attempt_at,
                ) in cur.fetchall():
                    rows.append(
                        {
                            "id": cid,
                            "phone": phone,
                            "reference": reference,
                            "company_name": company_name,
                            "state": "",
                            "city": "",
                            "email": email or "",
                            "is_active": 0 if str(is_active) == "0" else 1,
                            "created_at": (
                                created_at.isoformat() + "Z"
                                if isinstance(created_at, datetime)
                                else None
                            ),
                            "call_state": call_state,
                            "attempt_count": int(attempt_count or 0),
                            "last_outcome": last_outcome,
                            "next_attempt_at": (
                                next_attempt_at.isoformat() + "Z"
                                if isinstance(next_attempt_at, datetime)
                                else None
                            ),
                        }
                    )

    except Exception as e:
        print("[DB] Error in fetch_contacts_from_db:", e)
    finally:
        conn.close()

    return rows, total


# ------------- USERS HELPERS -------------


def fetch_user_by_username(username: str):
    if not DB_ENABLED or not username:
        return None
    conn = _get_conn()
    if conn is None:
        return None
    try:
        with conn.cursor() as cur:
            cur.execute(
                "SELECT id, username, password_hash, role, is_active FROM users WHERE username=%s LIMIT 1",
                (username,),
            )
            row = cur.fetchone()
            if not row:
                return None
            uid, uname, phash, role, is_active = row
            return {
                "id": uid,
                "username": uname,
                "password_hash": phash,
                "role": role,
                "is_active": is_active,
            }
    except Exception as e:
        print("[DB] Error in fetch_user_by_username:", e)
        return None
    finally:
        conn.close()


def username_exists(username: str, exclude_id: Optional[int] = None) -> bool:
    if not DB_ENABLED or not username:
        return False
    conn = _get_conn()
    if conn is None:
        return False
    try:
        with conn.cursor() as cur:
            if exclude_id is None:
                cur.execute(
                    "SELECT id FROM users WHERE username=%s LIMIT 1",
                    (username,),
                )
            else:
                cur.execute(
                    "SELECT id FROM users WHERE username=%s AND id<>%s LIMIT 1",
                    (username, exclude_id),
                )
            return cur.fetchone() is not None
    except Exception as e:
        print("[DB] Error in username_exists:", e)
        return False
    finally:
        conn.close()


def insert_user(
    username: str, password_hash: str, role: str = "user", is_active: int = 1
) -> int:
    if not DB_ENABLED or not username or not password_hash:
        return 0
    conn = _get_conn()
    if conn is None:
        return 0
    try:
        now = datetime.utcnow()
        with conn.cursor() as cur:
            cur.execute(
                """
                INSERT INTO users (username, password_hash, role, is_active, created_at, updated_at)
                VALUES (%s, %s, %s, %s, %s, %s)
                """,
                (username, password_hash, role, int(is_active), now, now),
            )
            uid = cur.lastrowid or 0
        conn.commit()
        return uid
    except Exception as e:
        print("[DB] Error in insert_user:", e)
        return 0
    finally:
        conn.close()


def update_user_password_hash(user_id: int, password_hash: str) -> bool:
    if not DB_ENABLED or not user_id or not password_hash:
        return False
    conn = _get_conn()
    if conn is None:
        return False
    try:
        now = datetime.utcnow()
        with conn.cursor() as cur:
            cur.execute(
                "UPDATE users SET password_hash=%s, updated_at=%s WHERE id=%s",
                (password_hash, now, int(user_id)),
            )
        try:
            conn.commit()
        except Exception:
            pass
        return True
    except Exception as e:
        print("[DB] Error in update_user_password_hash:", e)
        return False
    finally:
        conn.close()


def list_users(
    search: Optional[str], page: int, page_size: int
) -> Tuple[List[Dict], int]:
    if not DB_ENABLED:
        return [], 0
    conn = _get_conn()
    if conn is None:
        return [], 0

    rows: List[Dict] = []
    total = 0
    try:
        where = ["1=1"]
        params: List = []

        if search:
            where.append("username LIKE %s")
            params.append(f"%{search}%")

        where_sql = " AND ".join(where)

        with conn.cursor() as cur:
            cur.execute(f"SELECT COUNT(*) FROM users WHERE {where_sql}", params)
            total = cur.fetchone()[0] or 0

        if total == 0:
            return [], 0

        if page < 1:
            page = 1
        offset = (page - 1) * page_size

        with conn.cursor() as cur:
            cur.execute(
                f"""
                SELECT id, username, role, is_active, created_at
                FROM users
                WHERE {where_sql}
                ORDER BY created_at DESC, id DESC
                LIMIT %s OFFSET %s
                """,
                params + [page_size, offset],
            )
            for uid, uname, role, is_active, created_at in cur.fetchall():
                rows.append(
                    {
                        "id": uid,
                        "username": uname,
                        "role": role,
                        "is_active": int(is_active),
                        "created_at": (
                            created_at.isoformat() + "Z"
                            if isinstance(created_at, datetime)
                            else None
                        ),
                    }
                )
    except Exception as e:
        print("[DB] Error in list_users:", e)
    finally:
        conn.close()

    return rows, total


# ---------------- QUEUE / ATTEMPTS HELPERS ----------------

IST = timezone(timedelta(hours=5, minutes=30))

TERMINAL_STATUSES = {
    "completed",
    "busy",
    "failed",
    "no-answer",
    "canceled",
    "cancelled",
    "no_answer",
}


def _now_utc() -> datetime:
    return datetime.utcnow()


def next_business_day_930_ist_utc(from_utc: Optional[datetime] = None) -> datetime:
    """
    Returns next business day's 09:30 IST converted to UTC (naive datetime).
    Skips Sat/Sun.
    """
    if from_utc is None:
        from_utc = _now_utc()

    dt_ist = from_utc.replace(tzinfo=timezone.utc).astimezone(IST)
    d = dt_ist.date()

    d = d + timedelta(days=1)
    while d.weekday() >= 5:  # 5=Sat, 6=Sun
        d = d + timedelta(days=1)

    target_ist = datetime(d.year, d.month, d.day, 9, 30, 0, 0, tzinfo=IST)
    target_utc = target_ist.astimezone(timezone.utc).replace(tzinfo=None)
    return target_utc


def is_office_hours_ist(from_utc: Optional[datetime] = None) -> bool:
    """
    Office hours: 09:30 <= time < OFFICE_HOURS_END_IST (default 18:00)
    """
    if from_utc is None:
        from_utc = _now_utc()
    dt_ist = from_utc.replace(tzinfo=timezone.utc).astimezone(IST)
    t = dt_ist.time()
    start = dt_ist.replace(hour=9, minute=30, second=0, microsecond=0).time()
    end = dt_ist.replace(
        hour=OFFICE_END_HOUR_IST, minute=OFFICE_END_MINUTE_IST, second=0, microsecond=0
    ).time()
    # end = dt_ist.replace(hour=23, minute=59, second=0, microsecond=0).time()
    return (t >= start) and (t < end)


def _get_lock(conn, name: str, timeout_sec: int = 1) -> bool:
    # Use buffered cursor and fetch result to avoid "Unread result found"
    with conn.cursor(buffered=True) as cur:
        cur.execute("SELECT GET_LOCK(%s, %s)", (name, int(timeout_sec)))
        row = cur.fetchone()
        return bool(row and row[0] == 1)


def _release_lock(conn, name: str):
    # RELEASE_LOCK returns a row -> MUST fetch it to avoid unread result errors
    try:
        with conn.cursor(buffered=True) as cur:
            cur.execute("SELECT RELEASE_LOCK(%s)", (name,))
            cur.fetchone()
        # commit not required for SELECT, but harmless
        try:
            conn.commit()
        except Exception:
            pass
    except Exception:
        pass


def has_any_active_call() -> bool:
    """
    Pause queue if ANY call is active.
    """
    if not DB_ENABLED:
        return False
    conn = _get_conn()
    if conn is None:
        return False
    try:
        active_count = 0

        with conn.cursor() as cur:
            cur.execute(
                """
                SELECT COUNT(*)
                FROM calls
                WHERE status IN ('initiated','queued','ringing','answered','in-progress','in_progress')
                AND started_at >= (NOW(6) - INTERVAL 4 HOUR)
                """
            )
            active_count += int((cur.fetchone()[0] or 0))

        if _ensure_custom_call_tables(conn):
            with conn.cursor() as cur:
                cur.execute(
                    """
                    SELECT COUNT(*)
                    FROM custom_calls
                    WHERE status IN ('initiated','queued','ringing','answered','in-progress','in_progress')
                    AND started_at >= (NOW(6) - INTERVAL 4 HOUR)
                    """
                )
                active_count += int((cur.fetchone()[0] or 0))

        return active_count > 0
    except Exception as e:
        print("[DB] Error in has_any_active_call:", e)
        return False
    finally:
        conn.close()


def queue_pick_next_contact(now_utc: datetime) -> Optional[Dict]:
    """
    Pick next eligible contact for queue:
    - contacts.is_delete=0
    - contacts.is_active=0 (active)
    - state in (pending,retry) OR missing state treated as pending
    - attempt_count < QUEUE_MAX_ATTEMPTS (missing treated as 0)
    - next_attempt_at is NULL or <= now

    Important:
    - joins only the latest contact_call_state row per contact
      so duplicate legacy rows do not cause repeated dialing.
    """
    if not DB_ENABLED:
        return None
    conn = _get_conn()
    if conn is None:
        return None

    try:
        with conn.cursor() as cur:
            cur.execute(
                """
                SELECT c.id, c.phone,
                       COALESCE(s.state,'pending') AS state,
                       COALESCE(s.attempt_count,0) AS attempt_count,
                       s.next_attempt_at
                FROM contacts c
                LEFT JOIN (
                    SELECT s1.contact_id, s1.state, s1.attempt_count, s1.next_attempt_at, s1.updated_at
                    FROM contact_call_state s1
                    INNER JOIN (
                        SELECT contact_id, MAX(updated_at) AS max_updated_at
                        FROM contact_call_state
                        GROUP BY contact_id
                    ) latest
                      ON latest.contact_id = s1.contact_id
                     AND latest.max_updated_at = s1.updated_at
                ) s ON s.contact_id = c.id
                WHERE c.is_delete = 0
                  AND c.is_active = 0
                  AND COALESCE(s.state,'pending') IN ('pending','retry')
                  AND COALESCE(s.attempt_count,0) < %s
                  AND (s.next_attempt_at IS NULL OR s.next_attempt_at <= %s)
                  AND COALESCE(c.legacy_queue_enabled, 1) = 1
                ORDER BY
                  COALESCE(s.next_attempt_at, '1970-01-01') ASC,
                  c.created_at ASC,
                  c.id ASC
                LIMIT 1
                """,
                (QUEUE_MAX_ATTEMPTS, now_utc),
            )
            row = cur.fetchone()
            if not row:
                return None
            cid, phone, state, attempt_count, next_attempt_at = row
            return {
                "contact_id": int(cid),
                "phone": phone,
                "state": state,
                "attempt_count": int(attempt_count or 0),
                "next_attempt_at": next_attempt_at,
            }
    except Exception as e:
        print("[DB] Error in queue_pick_next_contact:", e)
        return None
    finally:
        conn.close()


def upsert_contact_call_state(
    conn,
    contact_id: int,
    state: str,
    last_outcome: Optional[str] = None,
    attempt_count: Optional[int] = None,
    last_attempt_at: Optional[datetime] = None,
    next_attempt_at: Optional[datetime] = None,
    last_call_sid: Optional[str] = None,
    responded: Optional[int] = None,
):
    """
    Safe upsert that does NOT rely only on ON DUPLICATE KEY.
    Works even if the DB schema was previously broken.
    """
    with conn.cursor() as cur:
        cur.execute(
            """
            UPDATE contact_call_state
            SET state=%s,
                last_outcome=%s,
                attempt_count=COALESCE(%s, attempt_count),
                last_attempt_at=%s,
                next_attempt_at=%s,
                last_call_sid=%s,
                responded=COALESCE(%s, responded),
                updated_at=NOW(6)
            WHERE contact_id=%s
            """,
            (
                state,
                last_outcome,
                attempt_count,
                last_attempt_at,
                next_attempt_at,
                last_call_sid,
                responded,
                contact_id,
            ),
        )

        if cur.rowcount == 0:
            cur.execute(
                """
                INSERT INTO contact_call_state
                    (contact_id, state, last_outcome, attempt_count, last_attempt_at,
                     next_attempt_at, last_call_sid, responded, updated_at)
                VALUES
                    (%s, %s, %s, %s, %s,
                     %s, %s, %s, NOW(6))
                """,
                (
                    contact_id,
                    state,
                    last_outcome,
                    int(attempt_count or 0),
                    last_attempt_at,
                    next_attempt_at,
                    last_call_sid,
                    int(responded or 0),
                ),
            )


def queue_record_call_started(contact_id: int, call_sid: str, now_utc: datetime):
    """
    When a queued (or contact-manual) call is started:
    - insert call_attempts row
    - upsert contact_call_state row -> in_progress, attempt_count++, last_attempt_at,
      next_attempt_at = next business day 09:30 IST (guarantees: no same-day repeat)
    """
    if not DB_ENABLED or not contact_id or not call_sid:
        return

    conn = _get_conn()
    if conn is None:
        return

    next_utc = next_business_day_930_ist_utc(now_utc)

    try:
        conn.start_transaction()

        with conn.cursor() as cur:
            cur.execute(
                """
                INSERT INTO call_attempts (contact_id, call_sid, outcome, responded, answered, started_at)
                VALUES (%s, %s, NULL, 0, 0, %s)
                """,
                (contact_id, call_sid, now_utc),
            )

        with conn.cursor() as cur:
            # Read current attempt_count safely
            cur.execute(
                "SELECT COALESCE(MAX(attempt_count), 0) FROM contact_call_state WHERE contact_id=%s",
                (contact_id,),
            )
            current_attempt_count = int((cur.fetchone() or [0])[0] or 0)

        upsert_contact_call_state(
            conn=conn,
            contact_id=int(contact_id),
            state="in_progress",
            last_outcome=None,
            attempt_count=current_attempt_count + 1,
            last_attempt_at=now_utc,
            next_attempt_at=next_utc,
            last_call_sid=call_sid,
            responded=0,
        )

        conn.commit()
    except Exception as e:
        conn.rollback()
        print("[DB] Error in queue_record_call_started:", e)
    finally:
        conn.close()


def mark_attempt_responded(call_sid: str):
    """
    Mark responded=1 for attempts that exist (queue/contact-manual calls).
    Called when we receive a real human transcript.

    IMPORTANT: also updates contact_call_state by last_call_sid to avoid queue stuck
    if call_attempts row is missing due to timing/race.
    """
    if not DB_ENABLED or not call_sid:
        return
    conn = _get_conn()
    if conn is None:
        return
    try:
        conn.start_transaction()

        with conn.cursor() as cur:
            cur.execute(
                "UPDATE call_attempts SET responded=1 WHERE call_sid=%s",
                (call_sid,),
            )

        with conn.cursor() as cur:
            cur.execute(
                """
                UPDATE contact_call_state s
                JOIN call_attempts a ON a.contact_id = s.contact_id
                SET s.responded = 1
                WHERE a.call_sid = %s
                """,
                (call_sid,),
            )

        # Recovery path: if attempt row doesn't exist, still mark the state row
        with conn.cursor() as cur:
            cur.execute(
                "UPDATE contact_call_state SET responded=1 WHERE last_call_sid=%s",
                (call_sid,),
            )

        conn.commit()
    except Exception as e:
        try:
            conn.rollback()
        except Exception:
            pass
        print("[DB] Error in mark_attempt_responded:", e)
    finally:
        try:
            conn.close()
        except Exception:
            pass


def upsert_remote_access_request(
    call_sid: str, phone: str, matched_phrase: str, transcript: str
) -> bool:
    if not DB_ENABLED or not call_sid:
        return False

    conn = _get_conn()
    if conn is None:
        return False

    now = datetime.utcnow()
    phone = (phone or "").strip()
    matched_phrase = (matched_phrase or "").strip()[:64]
    snippet = (transcript or "").strip()[:2000]

    try:
        with conn.cursor() as cur:
            cur.execute(
                """
                INSERT INTO remote_access_requests
                  (call_sid, phone, matched_phrase, transcript_snippet,
                   first_detected_at, last_detected_at, mention_count)
                VALUES
                  (%s, %s, %s, %s, %s, %s, 1)
                ON DUPLICATE KEY UPDATE
                  phone = VALUES(phone),
                  matched_phrase = VALUES(matched_phrase),
                  transcript_snippet = VALUES(transcript_snippet),
                  last_detected_at = VALUES(last_detected_at),
                  mention_count = mention_count + 1,
                  status = IF(status='resolved', status, 'open')
                """,
                (call_sid, phone, matched_phrase, snippet, now, now),
            )

        # ✅ Ensure changes persist even if autocommit is OFF
        try:
            conn.commit()
        except Exception:
            pass

        return True

    except Exception as e:
        print("[DB] upsert_remote_access_request failed:", e)
        try:
            conn.rollback()
        except Exception:
            pass
        return False
    finally:
        try:
            conn.close()
        except Exception:
            pass


def upsert_connect_request(
    call_sid: str,
    phone: str,
    target_type: str,
    target_value: str,
    matched_phrase: str,
    transcript: str,
) -> bool:
    if not DB_ENABLED or not call_sid:
        return False

    conn = _get_conn()
    if conn is None:
        return False

    now = datetime.utcnow()
    phone = (phone or "").strip()
    target_type = (target_type or "department").strip()[:16]
    target_value = (target_value or "").strip()[:128]
    matched_phrase = (matched_phrase or "").strip()[:64]
    snippet = (transcript or "").strip()[:2000]

    try:
        with conn.cursor() as cur:
            cur.execute(
                """
                INSERT INTO connect_requests
                  (call_sid, phone, target_type, target_value, matched_phrase, transcript_snippet,
                   first_detected_at, last_detected_at, mention_count, status)
                VALUES
                  (%s, %s, %s, %s, %s, %s, %s, %s, 1, 'open')
                ON DUPLICATE KEY UPDATE
                  phone = VALUES(phone),
                  target_type = VALUES(target_type),
                  target_value = VALUES(target_value),
                  matched_phrase = VALUES(matched_phrase),
                  transcript_snippet = VALUES(transcript_snippet),
                  last_detected_at = VALUES(last_detected_at),
                  mention_count = mention_count + 1,
                  status = IF(status='resolved', status, 'open')
                """,
                (
                    call_sid,
                    phone,
                    target_type,
                    target_value,
                    matched_phrase,
                    snippet,
                    now,
                    now,
                ),
            )
        try:
            conn.commit()
        except Exception:
            pass
        return True

    except Exception as e:
        print("[DB] upsert_connect_request failed:", e)
        try:
            conn.rollback()
        except Exception:
            pass
        return False
    finally:
        try:
            conn.close()
        except Exception:
            pass


# ------------- SFDC TASK CREATE LOG + PAYLOAD FROM CONTACTS / RAR / CONNECT -------------


def fetch_contact_sfdc_by_phone(phone: str) -> Optional[Dict]:
    """
    Fetch contact fields needed for Salesforce task payload by phone.
    Returns dict with contact fields (name, company_id, company_name, tech_team_id, opportunityId,
    contactId, alternate_contact, state, city, is_delete, is_active) or None if not found.
    Uses company_id, tech_team_id if columns exist; otherwise falls back to reference / config defaults.
    """
    if not DB_ENABLED or not (phone or "").strip():
        return None
    conn = _get_conn()
    if conn is None:
        return None
    phone = (phone or "").strip()
    try:
        with conn.cursor() as cur:
            # Try full schema (company_id, tech_team_id)
            try:
                cur.execute(
                    """
                    SELECT company_id, company_name, tech_team_id,opportunityId,contactId
                    FROM contacts
                    WHERE phone = %s AND (is_delete = 0 OR is_delete IS NULL) AND is_active = 1
                    LIMIT 1
                    """,
                    (phone,),
                )
            except Exception as e:
                if "unknown column" in str(e).lower():
                    cur.execute(
                        """
                        SELECT reference AS company_id, company_name, NULL AS tech_team_id
                        FROM contacts
                        WHERE phone = %s AND (is_delete = 0 OR is_delete IS NULL)
                        LIMIT 1
                        """,
                        (phone,),
                    )
                else:
                    raise
            row = cur.fetchone()
            if not row:
                return None
            return {
                "company_id": (row[0] or "").strip(),
                "company_name": (row[1] or "").strip(),
                "tech_team_id": (row[2] or "").strip() if row[2] is not None else "",
                "opportunityId": (row[3] or "").strip() if row[3] is not None else "",
                "contactId": (row[4] or "").strip() if row[4] is not None else "",
            }
    except Exception as e:
        print("[DB] Error in fetch_contact_sfdc_by_phone:", e)
        return None
    finally:
        conn.close()


def fetch_remote_access_connect_by_call_sid(call_sid: str) -> Dict:
    """
    Fetch type, target_type, snippet from remote_access_requests and connect_requests for a call_sid.
    LEFT JOIN connect_requests so we get one row even when only remote_access exists.
    Returns dict with keys: type, target_type, snippet (may be empty).
    """
    out = {
        "type": "Remote-access / Connect-Requests",
        "target_type": "department / person",
        "snippet": "",
    }
    if not DB_ENABLED or not (call_sid or "").strip():
        return out
    conn = _get_conn()
    if conn is None:
        return out
    call_sid = (call_sid or "").strip()
    try:
        with conn.cursor() as cur:
            cur.execute(
                """
                SELECT
                  rar.transcript_snippet AS rar_snippet,
                  cr.target_type AS cr_target_type,
                  cr.transcript_snippet AS cr_snippet
                FROM (SELECT %s AS call_sid) p
                LEFT JOIN remote_access_requests rar ON rar.call_sid = p.call_sid
                LEFT JOIN connect_requests cr ON cr.call_sid = p.call_sid
                LIMIT 1
                """,
                (call_sid,),
            )
            row = cur.fetchone()
            if not row:
                return out
            rar_snippet = (row[0] or "").strip()
            cr_target_type = (row[1] or "").strip()
            cr_snippet = (row[2] or "").strip()
            if cr_target_type:
                out["target_type"] = cr_target_type
            parts = [s for s in [rar_snippet, cr_snippet] if s]
            out["snippet"] = " / ".join(parts) if parts else ""
            if rar_snippet and cr_snippet:
                out["type"] = "Remote-access / Connect-Requests"
            elif rar_snippet:
                out["type"] = "Remote-access"
            elif cr_snippet:
                out["type"] = "Connect-Requests"
    except Exception as e:
        print("[DB] Error in fetch_remote_access_connect_by_call_sid:", e)
    finally:
        conn.close()
    return out


def insert_sfdc_task_create_log(
    call_sid: str,
    phone: str,
    request_payload_json: str,
    success: bool,
    response_status_code: Optional[int] = None,
    response_body: Optional[str] = None,
    error_message: Optional[str] = None,
) -> None:
    """
    Log every Salesforce create-task API hit (success or failure) to sfdc_task_create.
    Creates the table if it does not exist.
    """
    if not DB_ENABLED:
        return
    conn = _get_conn()
    if conn is None:
        return
    try:
        with conn.cursor() as cur:
            cur.execute(
                """
                CREATE TABLE IF NOT EXISTS sfdc_task_create (
                  id BIGINT UNSIGNED AUTO_INCREMENT PRIMARY KEY,
                  call_sid VARCHAR(64) NOT NULL,
                  phone VARCHAR(64) NOT NULL DEFAULT '',
                  request_payload TEXT NOT NULL,
                  success TINYINT(1) NOT NULL DEFAULT 0,
                  response_status_code INT NULL,
                  response_body TEXT NULL,
                  error_message TEXT NULL,
                  created_at DATETIME(6) NOT NULL DEFAULT CURRENT_TIMESTAMP(6),
                  INDEX idx_call_sid (call_sid),
                  INDEX idx_created_at (created_at)
                )
                """
            )
            cur.execute(
                """
                INSERT INTO sfdc_task_create
                  (call_sid, phone, request_payload, success, response_status_code, response_body, error_message)
                VALUES (%s, %s, %s, %s, %s, %s, %s)
                """,
                (
                    call_sid or "",
                    phone or "",
                    request_payload_json or "{}",
                    1 if success else 0,
                    response_status_code,
                    (response_body or "")[:65535] if response_body else None,
                    (error_message or "")[:65535] if error_message else None,
                ),
            )
        try:
            conn.commit()
        except Exception:
            pass
    except Exception as e:
        print("[DB] Error in insert_sfdc_task_create_log:", e)
    finally:
        conn.close()


def update_queue_from_twilio_status(call_sid: str, call_status: str):
    """
    Update call_attempts + contact_call_state from Twilio webhook status.

    This version fixes the queue getting stuck in `in_progress` by:
    - accepting webhook timing races
    - falling back to contact_call_state.last_call_sid when call_attempts row is not found
    - repairing/upserting contact_call_state with the correct attempt count
    - treating completed answered calls with no transcript as answered_no_response
    """
    if not DB_ENABLED or not call_sid or not call_status:
        return

    call_sid = (call_sid or "").strip()
    call_status = (call_status or "").strip().lower()
    now_utc = _now_utc()

    conn = _get_conn()
    if conn is None:
        return

    def _begin_tx():
        try:
            if getattr(conn, "in_transaction", False):
                conn.commit()
        except Exception:
            pass
        try:
            conn.start_transaction()
        except Exception:
            try:
                conn.rollback()
            except Exception:
                pass
            try:
                conn.start_transaction()
            except Exception:
                pass

    try:
        # First: see if this is a tracked queue/contact call.
        with conn.cursor(buffered=True) as cur:
            cur.execute(
                """
                SELECT contact_id, COALESCE(responded,0), COALESCE(answered,0)
                FROM call_attempts
                WHERE call_sid=%s
                LIMIT 1
                """,
                (call_sid,),
            )
            row = cur.fetchone()

        if not row:
            # Recovery path: use state row by last_call_sid
            with conn.cursor(buffered=True) as cur:
                cur.execute(
                    """
                    SELECT contact_id, COALESCE(responded,0), COALESCE(attempt_count,0)
                    FROM contact_call_state
                    WHERE last_call_sid=%s
                    LIMIT 1
                    """,
                    (call_sid,),
                )
                srow = cur.fetchone()

            if not srow:
                return  # not a tracked queue/contact call

            contact_id, responded, attempt_count = srow
            responded = int(responded or 0)
            attempt_count = int(attempt_count or 0)
            answered = (
                1 if call_status in ("answered", "in-progress", "completed") else 0
            )
        else:
            contact_id, responded, answered = row
            responded = int(responded or 0)
            answered = int(answered or 0)
            attempt_count = 0

        # Live answered states
        if call_status in ("answered", "in-progress"):
            _begin_tx()

            with conn.cursor(buffered=True) as cur:
                cur.execute(
                    """
                    UPDATE call_attempts
                    SET answered=1,
                        answered_at = COALESCE(answered_at, %s),
                        outcome = COALESCE(outcome, 'answered')
                    WHERE call_sid=%s
                    """,
                    (now_utc, call_sid),
                )

            # Keep queue state aligned even if attempt row timing is odd
            with conn.cursor(buffered=True) as cur:
                cur.execute(
                    """
                    UPDATE contact_call_state
                    SET state='in_progress',
                        last_call_sid=%s
                    WHERE last_call_sid=%s OR contact_id=%s
                    """,
                    (call_sid, call_sid, contact_id),
                )

            conn.commit()
            return

        # Ignore non-terminal statuses
        if call_status not in TERMINAL_STATUSES:
            return

        _begin_tx()

        # Re-read with attempt_count
        with conn.cursor(buffered=True) as cur:
            cur.execute(
                """
                SELECT a.contact_id,
                       COALESCE(a.responded,0),
                       COALESCE(a.answered,0),
                       COALESCE(s.attempt_count,0) AS attempt_count
                FROM call_attempts a
                LEFT JOIN contact_call_state s ON s.contact_id = a.contact_id
                WHERE a.call_sid=%s
                LIMIT 1
                """,
                (call_sid,),
            )
            arow = cur.fetchone()

        if not arow:
            # Recovery path: state row only
            with conn.cursor(buffered=True) as cur:
                cur.execute(
                    """
                    SELECT contact_id, COALESCE(responded,0), COALESCE(attempt_count,0)
                    FROM contact_call_state
                    WHERE last_call_sid=%s
                    LIMIT 1
                    """,
                    (call_sid,),
                )
                srow = cur.fetchone()

            if not srow:
                conn.rollback()
                return

            contact_id, responded, attempt_count = srow
            responded = int(responded or 0)
            attempt_count = int(attempt_count or 0)
            answered = 1 if call_status == "completed" else 0
        else:
            contact_id, responded, answered, attempt_count = arow
            responded = int(responded or 0)
            answered = int(answered or 0)
            attempt_count = int(attempt_count or 0)

        # Repair attempt_count if missing/zero
        if int(attempt_count or 0) <= 0 and contact_id:
            with conn.cursor(buffered=True) as cur:
                cur.execute(
                    """
                    SELECT COUNT(*)
                    FROM call_attempts
                    WHERE contact_id=%s
                    """,
                    (contact_id,),
                )
                crow = cur.fetchone()
                attempt_count = int((crow[0] if crow else 0) or 0)

        # Final outcome
        outcome = call_status
        if call_status == "completed" and responded == 0 and answered == 1:
            outcome = "answered_no_response"
        if responded == 1:
            outcome = "responded"

        # Update attempt row if present
        with conn.cursor(buffered=True) as cur:
            cur.execute(
                """
                UPDATE call_attempts
                SET outcome=%s,
                    ended_at=COALESCE(ended_at, %s)
                WHERE call_sid=%s
                """,
                (outcome, now_utc, call_sid),
            )

        # Compute next state
        if outcome == "responded":
            new_state = "responded"
            next_attempt_at = None
            responded_flag = 1
        else:
            responded_flag = 0
            if attempt_count >= QUEUE_MAX_ATTEMPTS:
                new_state = "non_responded"
                next_attempt_at = None
            else:
                new_state = "retry"
                next_attempt_at = next_business_day_930_ist_utc(now_utc)

        # Upsert queue state
        # with conn.cursor(buffered=True) as cur:
        #     cur.execute(
        #         """
        #         INSERT INTO contact_call_state
        #             (contact_id, state, last_outcome, attempt_count, last_attempt_at, last_call_sid, next_attempt_at, responded)
        #         VALUES
        #             (%s, %s, %s, %s, %s, %s, %s, %s)
        #         ON DUPLICATE KEY UPDATE
        #             state = VALUES(state),
        #             last_outcome = VALUES(last_outcome),
        #             attempt_count = GREATEST(COALESCE(attempt_count,0), VALUES(attempt_count)),
        #             last_attempt_at = VALUES(last_attempt_at),
        #             last_call_sid = VALUES(last_call_sid),
        #             next_attempt_at = VALUES(next_attempt_at),
        #             responded = VALUES(responded)
        #         """,
        #         (
        #             contact_id,
        #             new_state,
        #             outcome,
        #             int(attempt_count or 0),
        #             now_utc,
        #             call_sid,
        #             next_attempt_at,
        #             responded_flag,
        #         ),
        #     )
        upsert_contact_call_state(
            conn=conn,
            contact_id=int(contact_id),
            state=new_state,
            last_outcome=outcome,
            attempt_count=int(attempt_count or 0),
            last_attempt_at=now_utc,
            next_attempt_at=next_attempt_at,
            last_call_sid=call_sid,
            responded=responded_flag,
        )

        conn.commit()

    except Exception as e:
        try:
            conn.rollback()
        except Exception:
            pass
        print("[DB] Error in update_queue_from_twilio_status:", e)
    finally:
        try:
            conn.close()
        except Exception:
            pass


def update_queue_from_exotel_status(call_sid: str, call_status: str):
    """
    Update call_attempts + contact_call_state from Exotel webhook status.

    This version fixes the queue getting stuck in `in_progress` by:
    - accepting webhook timing races
    - falling back to contact_call_state.last_call_sid when call_attempts row is not found
    - repairing/upserting contact_call_state with the correct attempt count
    - treating completed answered calls with no transcript as answered_no_response
    """
    if not DB_ENABLED or not call_sid or not call_status:
        return

    call_sid = (call_sid or "").strip()
    call_status = (call_status or "").strip().lower()
    call_status = call_status.replace("_", "-").replace(" ", "-")
    call_status = {
        "cancelled": "canceled",
        "noanswer": "no-answer",
        "in-progress": "answered",
        "inprogress": "answered",
    }.get(call_status, call_status)
    now_utc = _now_utc()

    conn = _get_conn()
    if conn is None:
        return

    def _begin_tx():
        try:
            if getattr(conn, "in_transaction", False):
                conn.commit()
        except Exception:
            pass
        try:
            conn.start_transaction()
        except Exception:
            try:
                conn.rollback()
            except Exception:
                pass
            try:
                conn.start_transaction()
            except Exception:
                pass

    try:
        # First: see if this is a tracked queue/contact call.
        with conn.cursor(buffered=True) as cur:
            cur.execute(
                """
                SELECT contact_id, COALESCE(responded,0), COALESCE(answered,0)
                FROM call_attempts
                WHERE call_sid=%s
                LIMIT 1
                """,
                (call_sid,),
            )
            row = cur.fetchone()

        if not row:
            # Recovery path: use state row by last_call_sid
            with conn.cursor(buffered=True) as cur:
                cur.execute(
                    """
                    SELECT contact_id, COALESCE(responded,0), COALESCE(attempt_count,0)
                    FROM contact_call_state
                    WHERE last_call_sid=%s
                    LIMIT 1
                    """,
                    (call_sid,),
                )
                srow = cur.fetchone()

            if not srow:
                return  # not a tracked queue/contact call

            contact_id, responded, attempt_count = srow
            responded = int(responded or 0)
            attempt_count = int(attempt_count or 0)
            answered = (
                1 if call_status in ("answered", "in-progress", "completed") else 0
            )
        else:
            contact_id, responded, answered = row
            responded = int(responded or 0)
            answered = int(answered or 0)
            attempt_count = 0

        # Live answered states
        if call_status in ("answered", "in-progress"):
            _begin_tx()

            with conn.cursor(buffered=True) as cur:
                cur.execute(
                    """
                    UPDATE call_attempts
                    SET answered=1,
                        answered_at = COALESCE(answered_at, %s),
                        outcome = COALESCE(outcome, 'answered')
                    WHERE call_sid=%s
                    """,
                    (now_utc, call_sid),
                )

            # Keep queue state aligned even if attempt row timing is odd
            with conn.cursor(buffered=True) as cur:
                cur.execute(
                    """
                    UPDATE contact_call_state
                    SET state='in_progress',
                        last_call_sid=%s
                    WHERE last_call_sid=%s OR contact_id=%s
                    """,
                    (call_sid, call_sid, contact_id),
                )

            conn.commit()
            return

        # Ignore non-terminal statuses
        if call_status not in TERMINAL_STATUSES:
            return

        _begin_tx()

        # Re-read with attempt_count
        with conn.cursor(buffered=True) as cur:
            cur.execute(
                """
                SELECT a.contact_id,
                       COALESCE(a.responded,0),
                       COALESCE(a.answered,0),
                       COALESCE(s.attempt_count,0) AS attempt_count
                FROM call_attempts a
                LEFT JOIN contact_call_state s ON s.contact_id = a.contact_id
                WHERE a.call_sid=%s
                LIMIT 1
                """,
                (call_sid,),
            )
            arow = cur.fetchone()

        if not arow:
            # Recovery path: state row only
            with conn.cursor(buffered=True) as cur:
                cur.execute(
                    """
                    SELECT contact_id, COALESCE(responded,0), COALESCE(attempt_count,0)
                    FROM contact_call_state
                    WHERE last_call_sid=%s
                    LIMIT 1
                    """,
                    (call_sid,),
                )
                srow = cur.fetchone()

            if not srow:
                conn.rollback()
                return

            contact_id, responded, attempt_count = srow
            responded = int(responded or 0)
            attempt_count = int(attempt_count or 0)
            answered = 1 if call_status == "completed" else 0
        else:
            contact_id, responded, answered, attempt_count = arow
            responded = int(responded or 0)
            answered = int(answered or 0)
            attempt_count = int(attempt_count or 0)

        # Repair attempt_count if missing/zero
        if int(attempt_count or 0) <= 0 and contact_id:
            with conn.cursor(buffered=True) as cur:
                cur.execute(
                    """
                    SELECT COUNT(*)
                    FROM call_attempts
                    WHERE contact_id=%s
                    """,
                    (contact_id,),
                )
                crow = cur.fetchone()
                attempt_count = int((crow[0] if crow else 0) or 0)

        # Final outcome
        outcome = call_status
        if call_status == "completed" and responded == 0 and answered == 1:
            outcome = "answered_no_response"
        if responded == 1:
            outcome = "responded"

        # Update attempt row if present
        with conn.cursor(buffered=True) as cur:
            cur.execute(
                """
                UPDATE call_attempts
                SET outcome=%s,
                    ended_at=COALESCE(ended_at, %s)
                WHERE call_sid=%s
                """,
                (outcome, now_utc, call_sid),
            )

        # Compute next state
        if outcome == "responded":
            new_state = "responded"
            next_attempt_at = None
            responded_flag = 1
        else:
            responded_flag = 0
            if attempt_count >= QUEUE_MAX_ATTEMPTS:
                new_state = "non_responded"
                next_attempt_at = None
            else:
                new_state = "retry"
                next_attempt_at = next_business_day_930_ist_utc(now_utc)

        # Upsert queue state
        # with conn.cursor(buffered=True) as cur:
        #     cur.execute(
        #         """
        #         INSERT INTO contact_call_state
        #             (contact_id, state, last_outcome, attempt_count, last_attempt_at, last_call_sid, next_attempt_at, responded)
        #         VALUES
        #             (%s, %s, %s, %s, %s, %s, %s, %s)
        #         ON DUPLICATE KEY UPDATE
        #             state = VALUES(state),
        #             last_outcome = VALUES(last_outcome),
        #             attempt_count = GREATEST(COALESCE(attempt_count,0), VALUES(attempt_count)),
        #             last_attempt_at = VALUES(last_attempt_at),
        #             last_call_sid = VALUES(last_call_sid),
        #             next_attempt_at = VALUES(next_attempt_at),
        #             responded = VALUES(responded)
        #         """,
        #         (
        #             contact_id,
        #             new_state,
        #             outcome,
        #             int(attempt_count or 0),
        #             now_utc,
        #             call_sid,
        #             next_attempt_at,
        #             responded_flag,
        #         ),
        #     )
        upsert_contact_call_state(
            conn=conn,
            contact_id=int(contact_id),
            state=new_state,
            last_outcome=outcome,
            attempt_count=int(attempt_count or 0),
            last_attempt_at=now_utc,
            next_attempt_at=next_attempt_at,
            last_call_sid=call_sid,
            responded=responded_flag,
        )

        conn.commit()

    except Exception as e:
        try:
            conn.rollback()
        except Exception:
            pass
        print("[DB] Error in update_queue_from_exotel_status:", e)
    finally:
        try:
            conn.close()
        except Exception:
            pass


def finalize_followup_from_exotel_status(call_sid: str, raw_status: str) -> Dict:
    """
    Follow-up terminal status handling.

    Business success:
    - completed + at least one meaningful human response => mark follow-up completed.

    Retry behavior:
    - Salesforce /api/salesforce/contacts creates a standalone one-row user_call_logs log_id.
      For those standalone follow-up rows, failed/no-answer/busy/canceled/completed-without-human
      retries after 1 hour, normalized to office hours.
    - Old multi-stage lifecycle rows keep the existing next-business-day retry behavior and
      continue shifting future pending stages.
    """
    if not DB_ENABLED or not call_sid or not raw_status:
        return {"ok": False, "error": "Missing inputs"}

    status = str(raw_status or "").strip().lower().replace("_", "-").replace(" ", "-")
    status = {
        "in-progress": "answered",
        "inprogress": "answered",
        "noanswer": "no-answer",
        "cancelled": "canceled",
    }.get(status, status)

    terminal = {"completed", "busy", "failed", "no-answer", "canceled"}
    if status not in terminal:
        conn = _get_conn()
        if conn is None:
            return {"ok": False, "error": "DB connection failed"}
        try:
            with conn.cursor() as cur:
                cur.execute(
                    "UPDATE user_call_logs SET last_call_status=%s, updated_at=NOW(6) WHERE current_call_sid=%s OR last_call_sid=%s",
                    (status, call_sid, call_sid),
                )
            conn.commit()
            return {"ok": True, "terminal": False}
        except Exception as e:
            print("[DB] Error updating non-terminal followup status:", e)
            return {"ok": False, "error": str(e)}
        finally:
            try:
                conn.close()
            except Exception:
                pass

    conn = _get_conn()
    if conn is None:
        return {"ok": False, "error": "DB connection failed"}

    try:
        conn.start_transaction()
        with conn.cursor(dictionary=True) as cur:
            cur.execute(
                """
                SELECT
                    u.id,
                    u.log_id,
                    u.schedule_call_date,
                    u.call_number_type,
                    u.call_status,
                    u.attempt_count,
                    (
                        SELECT COUNT(*)
                        FROM user_call_logs x
                        WHERE x.log_id = u.log_id
                    ) AS total_rows_in_log
                FROM user_call_logs u
                WHERE u.current_call_sid=%s OR u.last_call_sid=%s
                ORDER BY u.id ASC
                LIMIT 1
                FOR UPDATE
                """,
                (call_sid, call_sid),
            )
            row = cur.fetchone()

        if not row:
            conn.rollback()
            return {"ok": False, "error": "Follow-up row not found"}

        # Guard: if this follow-up was already successfully completed
        # (call_status=1), do not overwrite it. This prevents the
        # media-stream close path from downgrading a completed row
        # that was already finalized by the Exotel status webhook.
        if int(row.get("call_status") or 0) == 1:
            conn.rollback()
            print(
                f"[DB] finalize_followup: {call_sid} already completed, skipping overwrite"
            )
            return {
                "ok": True,
                "terminal": True,
                "already_completed": True,
                "skipped": True,
                "user_call_log_id": int(row["id"]),
                "call_number_type": int(row["call_number_type"]),
            }

        human_count = _count_meaningful_human_messages(conn, call_sid)
        # Business success = customer spoke (human_count > 0).
        # Do NOT require status=="completed" - Exotel sometimes reports no-answer
        # for the voicebot leg even when the customer answered and conversed.
        business_success = human_count > 0
        # Call picked up, bot spoke, customer silent. Still a failed call for
        # retry purposes, but it gets the CONNECTED customer email and counts
        # as "connected" in the daily report.
        bot_only_answered = (not business_success) and _count_ai_messages(conn, call_sid) > 0
        now_utc = _now_utc()

        if business_success:
            with conn.cursor() as cur:
                cur.execute(
                    """
                    UPDATE user_call_logs
                    SET call_status=1,
                        current_call_sid=NULL,
                        last_call_sid=%s,
                        last_call_status='completed',
                        completed_at=NOW(6),
                        updated_at=NOW(6)
                    WHERE id=%s
                    """,
                    (call_sid, int(row["id"])),
                )
            conn.commit()
            return {
                "ok": True,
                "terminal": True,
                "business_success": True,
                "user_call_log_id": int(row["id"]),
                "call_number_type": int(row["call_number_type"]),
            }

        old_schedule = row.get("schedule_call_date") or now_utc
        failure_status = (
            "answered_no_response"
            if status == "completed" and human_count <= 0
            else status
        )

        total_rows_in_log = int(row.get("total_rows_in_log") or 0)
        is_salesforce_single_stage = total_rows_in_log == 1

        if is_salesforce_single_stage:
            # Only /api/salesforce/contacts standalone follow-up calls use 1-hour recall.
            # new_schedule = _business_slot_on_or_after_utc(now_utc + timedelta(hours=1))
            salesforce_retry_minutes = int(
                os.getenv("SALESFORCE_FOLLOWUP_RETRY_MINUTES", "60")
            )
            new_schedule = _business_slot_on_or_after_utc(
                now_utc + timedelta(minutes=salesforce_retry_minutes)
            )
            delta = timedelta(0)
        else:
            # Existing multi-stage lifecycle behavior remains unchanged.
            base_dt = now_utc if now_utc > old_schedule else old_schedule
            new_schedule = next_business_day_930_ist_utc(base_dt)
            delta = new_schedule - old_schedule

        with conn.cursor() as cur:
            cur.execute(
                """
                UPDATE user_call_logs
                SET schedule_call_date=%s,
                    current_call_sid=NULL,
                    last_call_sid=%s,
                    last_call_status=%s,
                    updated_at=NOW(6)
                WHERE id=%s
                """,
                (new_schedule, call_sid, failure_status, int(row["id"])),
            )

            if (not is_salesforce_single_stage) and delta.total_seconds() != 0:
                cur.execute(
                    """
                    UPDATE user_call_logs
                    SET schedule_call_date=DATE_ADD(schedule_call_date, INTERVAL %s MICROSECOND),
                        updated_at=NOW(6)
                    WHERE log_id=%s
                      AND call_status=0
                      AND call_number_type > %s
                    """,
                    (
                        int(delta.total_seconds() * 1000000),
                        int(row["log_id"]),
                        int(row["call_number_type"]),
                    ),
                )

        conn.commit()

        # This failed call was the last attempt of the day when no further
        # attempt can happen today: the retry lands on a later IST date, OR it
        # stays on today's date but at/after office end (the runner never dials
        # then, e.g. a 15:43 failure + 180 min retry = 18:43 > 18:00).
        new_schedule_ist = new_schedule.replace(tzinfo=timezone.utc).astimezone(IST)
        now_ist = now_utc.replace(tzinfo=timezone.utc).astimezone(IST)
        office_end_today_ist = now_ist.replace(
            hour=OFFICE_END_HOUR_IST,
            minute=OFFICE_END_MINUTE_IST,
            second=0,
            microsecond=0,
        )
        last_attempt_of_day = (
            new_schedule_ist.date() > now_ist.date()
            or new_schedule_ist >= office_end_today_ist
        )

        return {
            "ok": True,
            "terminal": True,
            "business_success": False,
            "bot_only_answered": bot_only_answered,
            "last_attempt_of_day": last_attempt_of_day,
            "retry_status": failure_status,
            "retry_mode": "salesforce_1_hour"
            if is_salesforce_single_stage
            else "next_business_day",
            "next_schedule_call_date": new_schedule.isoformat() + "Z",
            "user_call_log_id": int(row["id"]),
            "call_number_type": int(row["call_number_type"]),
        }
    except Exception as e:
        try:
            conn.rollback()
        except Exception:
            pass
        print("[DB] Error in finalize_followup_from_exotel_status:", e)
        return {"ok": False, "error": str(e)}
    finally:
        try:
            conn.close()
        except Exception:
            pass


def set_contact_do_not_call(contact_id: int, enabled: int):
    """
    enabled=1 -> state='do_not_call'
    enabled=0 -> remove DNC -> state back to pending (unless already responded/non_responded)
    """
    if not DB_ENABLED or not contact_id:
        return
    conn = _get_conn()
    if conn is None:
        return

    enabled = 1 if str(enabled) == "1" else 0

    try:
        conn.start_transaction()

        if enabled == 1:
            with conn.cursor() as cur:
                cur.execute(
                    """
                    INSERT INTO contact_call_state (contact_id, state, next_attempt_at)
                    VALUES (%s, 'do_not_call', NULL)
                    ON DUPLICATE KEY UPDATE
                        state='do_not_call',
                        next_attempt_at=NULL
                    """,
                    (contact_id,),
                )
        else:
            with conn.cursor() as cur:
                cur.execute(
                    "SELECT state FROM contact_call_state WHERE contact_id=%s LIMIT 1",
                    (contact_id,),
                )
                row = cur.fetchone()
                current_state = row[0] if row else None

            if current_state not in ("responded", "non_responded"):
                with conn.cursor() as cur:
                    cur.execute(
                        """
                        INSERT INTO contact_call_state (contact_id, state, next_attempt_at)
                        VALUES (%s, 'pending', NULL)
                        ON DUPLICATE KEY UPDATE
                            state='pending',
                            next_attempt_at=NULL
                        """,
                        (contact_id,),
                    )

        conn.commit()
    except Exception as e:
        try:
            conn.rollback()
        except Exception:
            pass
        print("[DB] Error in set_contact_do_not_call:", e)
    finally:
        conn.close()


def queue_pick_next_due_contact(
    now_utc: datetime, max_attempts: Optional[int] = None
) -> Optional[Tuple[int, str]]:
    """
    Wrapper used by routes/services.
    Returns (contact_id, phone) or None.
    """
    picked = queue_pick_next_contact(now_utc)
    if not picked:
        return None
    return picked["contact_id"], picked["phone"]


def call_summary_exists(call_sid: str) -> bool:
    """
    Returns True if a summary row already exists in messages for this call.
    """
    if not DB_ENABLED or not call_sid:
        return False
    conn = _get_conn()
    if conn is None:
        return False
    try:
        if _custom_call_exists_with_conn(conn, call_sid):
            with conn.cursor(buffered=True) as cur:
                cur.execute(
                    "SELECT id FROM custom_messages WHERE call_sid=%s AND role='ai_summary' LIMIT 1",
                    (call_sid,),
                )
                return cur.fetchone() is not None
        with conn.cursor(buffered=True) as cur:
            cur.execute(
                "SELECT id FROM messages WHERE call_sid=%s AND role='ai_summary' LIMIT 1",
                (call_sid,),
            )
            return cur.fetchone() is not None
    except Exception as e:
        print("[DB] Error in call_summary_exists:", e)
        return False
    finally:
        try:
            conn.close()
        except Exception:
            pass


# -------------------------------------------------------------------------------
def insert_demo_lead_if_interested(
    call_sid: str,
    summary_text: str,
    interested_in_demo: bool,
    interest_level: str = "medium",
    interest_score: int = 50,
    reason: str = "",
    next_step: str = "",
    follow_up_note: str = "",
    extra: Optional[Dict] = None,
) -> bool:
    """
    Inserts into demo_leads ONLY if interested_in_demo=True.

    IMPORTANT: Supports BOTH schemas:
    A) demo_leads has: contact_id, call_attempt_id  (older code expectation)
    B) demo_leads has ONLY: id, call_id, call_sid, phone, summary_text, interest_level, interest_score,
                            reason, next_step, follow_up_note, extra_json, created_at (your schema)
    Also works even if you DO NOT have UNIQUE(call_sid) by doing "exists -> UPDATE".
    """
    if not DB_ENABLED or not call_sid or not interested_in_demo:
        return False

    level = (interest_level or "medium").strip().lower()
    if level not in ("high", "medium", "low"):
        level = "medium"

    try:
        score = int(interest_score or 50)
    except Exception:
        score = 50
    score = max(0, min(100, score))

    extra_json = None
    try:
        if extra is not None:
            extra_json = json.dumps(extra, ensure_ascii=False)
    except Exception:
        extra_json = None

    conn = _get_conn()
    if conn is None:
        return False

    try:
        with conn.cursor(buffered=True) as cur:
            # Get call_id + phone (required for your schema)
            cur.execute(
                "SELECT id, phone FROM calls WHERE call_sid=%s LIMIT 1",
                (call_sid,),
            )
            row = cur.fetchone()
            if not row:
                return False
            call_id, phone = row[0], row[1]

            # If a row already exists (works even without UNIQUE(call_sid)), update it
            cur.execute(
                "SELECT id FROM demo_leads WHERE call_sid=%s LIMIT 1",
                (call_sid,),
            )
            existing = cur.fetchone()
            if existing:
                lead_id = existing[0]
                cur.execute(
                    """
                    UPDATE demo_leads
                    SET
                        call_id=%s,
                        phone=%s,
                        summary_text=%s,
                        interest_level=%s,
                        interest_score=%s,
                        reason=%s,
                        next_step=%s,
                        follow_up_note=%s,
                        extra_json=%s
                    WHERE id=%s
                    """,
                    (
                        call_id,
                        phone,
                        summary_text,
                        level,
                        score,
                        reason,
                        next_step,
                        (follow_up_note or "")[:255],
                        extra_json,
                        lead_id,
                    ),
                )
                conn.commit()
                return True

            # Try to link attempt/contact (optional)
            contact_id = None
            attempt_id = None
            try:
                cur.execute(
                    """
                    SELECT id, contact_id
                    FROM call_attempts
                    WHERE call_sid=%s
                    ORDER BY id DESC
                    LIMIT 1
                    """,
                    (call_sid,),
                )
                r2 = cur.fetchone()
                if r2:
                    attempt_id, contact_id = r2[0], r2[1]
            except Exception:
                contact_id = None
                attempt_id = None

            # --- Schema A insert (if columns exist) ---
            try:
                cur.execute(
                    """
                    INSERT INTO demo_leads (
                        call_id, call_sid, contact_id, call_attempt_id, phone,
                        summary_text, interest_level, interest_score,
                        reason, next_step, follow_up_note, extra_json
                    ) VALUES (
                        %s, %s, %s, %s, %s,
                        %s, %s, %s,
                        %s, %s, %s, %s
                    )
                    """,
                    (
                        call_id,
                        call_sid,
                        contact_id,
                        attempt_id,
                        phone,
                        summary_text,
                        level,
                        score,
                        reason,
                        next_step,
                        (follow_up_note or "")[:255],
                        extra_json,
                    ),
                )
                conn.commit()
                return True
            except Exception as e:
                # Fall back ONLY if error is "unknown column"
                if "unknown column" not in str(e).lower():
                    raise

            # --- Schema B insert (your schema) ---
            cur.execute(
                """
                INSERT INTO demo_leads (
                    call_id, call_sid, phone,
                    summary_text, interest_level, interest_score,
                    reason, next_step, follow_up_note, extra_json
                ) VALUES (
                    %s, %s, %s,
                    %s, %s, %s,
                    %s, %s, %s, %s
                )
                """,
                (
                    call_id,
                    call_sid,
                    phone,
                    summary_text,
                    level,
                    score,
                    reason,
                    next_step,
                    (follow_up_note or "")[:255],
                    extra_json,
                ),
            )
            conn.commit()
            return True

    except Exception as e:
        print("[DB] Error in insert_demo_lead_if_interested:", e)
        return False
    finally:
        try:
            conn.close()
        except Exception:
            pass


def demo_lead_exists(call_sid: str) -> bool:
    """
    Returns True if a demo_leads row already exists for this call_sid.
    """
    if not DB_ENABLED or not call_sid:
        return False
    conn = _get_conn()
    if conn is None:
        return False
    try:
        with conn.cursor(buffered=True) as cur:
            cur.execute(
                "SELECT id FROM demo_leads WHERE call_sid=%s LIMIT 1",
                (call_sid,),
            )
            return cur.fetchone() is not None
    except Exception as e:
        print("[DB] Error in demo_lead_exists:", e)
        return False
    finally:
        try:
            conn.close()
        except Exception:
            pass


# ---------------- Checkbox calling - “Dial a Call” ----------------


def fetch_contacts_by_ids(ids: List[int]) -> List[Dict]:
    """
    Fetch contacts by a list of IDs (non-deleted only), including queue fields.
    Returns rows with: id, phone, reference, company_name, state, city, is_active,
    call_state, attempt_count, last_outcome, next_attempt_at
    """
    if not DB_ENABLED or not ids:
        return []
    conn = _get_conn()
    if conn is None:
        return []

    clean_ids: List[int] = []
    for x in ids:
        try:
            n = int(x)
            if n > 0:
                clean_ids.append(n)
        except Exception:
            pass
    clean_ids = sorted(set(clean_ids))
    if not clean_ids:
        return []

    rows: List[Dict] = []

    try:
        has_sc = _contacts_has_state_city(conn)
        placeholders = ",".join(["%s"] * len(clean_ids))

        with conn.cursor() as cur:
            if has_sc:
                cur.execute(
                    f"""
                    SELECT
                        c.id, c.phone, c.reference, c.company_name, c.state, c.city, c.is_active,
                        COALESCE(s.state,'pending') AS call_state,
                        COALESCE(s.attempt_count,0) AS attempt_count,
                        s.last_outcome,
                        s.next_attempt_at
                    FROM contacts c
                    LEFT JOIN contact_call_state s ON s.contact_id = c.id
                    WHERE c.is_delete = 0 AND c.id IN ({placeholders})
                    """,
                    clean_ids,
                )
                for (
                    cid,
                    phone,
                    reference,
                    company_name,
                    st,
                    ct,
                    is_active,
                    call_state,
                    attempt_count,
                    last_outcome,
                    next_attempt_at,
                ) in cur.fetchall():
                    rows.append(
                        {
                            "id": cid,
                            "phone": phone,
                            "reference": reference,
                            "company_name": company_name,
                            "state": st or "",
                            "city": ct or "",
                            "is_active": 0 if str(is_active) == "0" else 1,
                            "call_state": call_state,
                            "attempt_count": int(attempt_count or 0),
                            "last_outcome": last_outcome,
                            "next_attempt_at": (
                                next_attempt_at.isoformat() + "Z"
                                if isinstance(next_attempt_at, datetime)
                                else None
                            ),
                        }
                    )
            else:
                cur.execute(
                    f"""
                    SELECT
                        c.id, c.phone, c.reference, c.company_name, c.is_active,
                        COALESCE(s.state,'pending') AS call_state,
                        COALESCE(s.attempt_count,0) AS attempt_count,
                        s.last_outcome,
                        s.next_attempt_at
                    FROM contacts c
                    LEFT JOIN contact_call_state s ON s.contact_id = c.id
                    WHERE c.is_delete = 0 AND c.id IN ({placeholders})
                    """,
                    clean_ids,
                )
                for (
                    cid,
                    phone,
                    reference,
                    company_name,
                    is_active,
                    call_state,
                    attempt_count,
                    last_outcome,
                    next_attempt_at,
                ) in cur.fetchall():
                    rows.append(
                        {
                            "id": cid,
                            "phone": phone,
                            "reference": reference,
                            "company_name": company_name,
                            "state": "",
                            "city": "",
                            "is_active": 0 if str(is_active) == "0" else 1,
                            "call_state": call_state,
                            "attempt_count": int(attempt_count or 0),
                            "last_outcome": last_outcome,
                            "next_attempt_at": (
                                next_attempt_at.isoformat() + "Z"
                                if isinstance(next_attempt_at, datetime)
                                else None
                            ),
                        }
                    )

    except Exception as e:
        print("[DB] Error in fetch_contacts_by_ids:", e)
    finally:
        conn.close()

    return rows


def fetch_contact_ids_matching(search: Optional[str]) -> List[int]:
    """
    Return all contact IDs matching the given search (non-deleted only).
    Search matches: phone, reference, company_name, and (if columns exist) state, city.
    Ordered newest-first.
    """
    if not DB_ENABLED:
        return []

    conn = _get_conn()
    if conn is None:
        return []

    ids: List[int] = []
    try:
        has_sc = _contacts_has_state_city(conn)

        where = ["c.is_delete = 0"]
        params: List = []

        if search:
            like = f"%{search}%"
            if has_sc:
                where.append(
                    "(c.phone LIKE %s OR c.reference LIKE %s OR c.company_name LIKE %s OR c.state LIKE %s OR c.city LIKE %s)"
                )
                params.extend([like, like, like, like, like])
            else:
                where.append(
                    "(c.phone LIKE %s OR c.reference LIKE %s OR c.company_name LIKE %s)"
                )
                params.extend([like, like, like])

        where_sql = " AND ".join(where)

        with conn.cursor() as cur:
            cur.execute(
                f"""
                SELECT c.id
                FROM contacts c
                WHERE {where_sql}
                ORDER BY c.created_at DESC, c.id DESC
                """,
                params,
            )
            for (cid,) in cur.fetchall():
                try:
                    ids.append(int(cid))
                except Exception:
                    pass

    except Exception as e:
        print("[DB] Error in fetch_contact_ids_matching:", e)
    finally:
        conn.close()

    return ids


def fetch_remote_access_connect_by_call_sid(call_sid: str) -> Dict:
    """
    Fetch type, target_type, snippet from remote_access_requests and connect_requests for a call_sid.
    LEFT JOIN connect_requests so we get one row even when only remote_access exists.
    Returns dict with keys: type, target_type, snippet (may be empty).
    """
    out = {
        "type": "Remote-access / Connect-Requests",
        "target_type": "department / person",
        "snippet": "",
    }
    if not DB_ENABLED or not (call_sid or "").strip():
        return out
    conn = _get_conn()
    if conn is None:
        return out
    call_sid = (call_sid or "").strip()
    try:
        with conn.cursor() as cur:
            cur.execute(
                """
                SELECT
                  rar.transcript_snippet AS rar_snippet,
                  cr.target_type AS cr_target_type,
                  cr.transcript_snippet AS cr_snippet
                FROM (SELECT %s AS call_sid) p
                LEFT JOIN remote_access_requests rar ON rar.call_sid = p.call_sid
                LEFT JOIN connect_requests cr ON cr.call_sid = p.call_sid
                LIMIT 1
                """,
                (call_sid,),
            )
            row = cur.fetchone()
            if not row:
                return out
            rar_snippet = (row[0] or "").strip()
            cr_target_type = (row[1] or "").strip()
            cr_snippet = (row[2] or "").strip()
            if cr_target_type:
                out["target_type"] = cr_target_type
            parts = [s for s in [rar_snippet, cr_snippet] if s]
            out["snippet"] = " / ".join(parts) if parts else ""
            if rar_snippet and cr_snippet:
                out["type"] = "Remote-access / Connect-Requests"
            elif rar_snippet:
                out["type"] = "Remote-access"
            elif cr_snippet:
                out["type"] = "Connect-Requests"
    except Exception as e:
        print("[DB] Error in fetch_remote_access_connect_by_call_sid:", e)
    finally:
        conn.close()
    return out


def fetch_contact_sfdc_by_phone(phone: str) -> Optional[Dict]:
    """
    Fetch contact fields needed for Salesforce task payload by phone.
    Returns dict with contact fields (name, company_id, company_name, tech_team_id, opportunityId,
    contactId, alternate_contact, state, city, is_delete, is_active) or None if not found.
    Uses company_id, tech_team_id if columns exist; otherwise falls back to reference / config defaults.
    """
    if not DB_ENABLED or not (phone or "").strip():
        return None
    conn = _get_conn()
    if conn is None:
        return None
    phone = (phone or "").strip()
    try:
        with conn.cursor() as cur:
            # Try full schema (company_id, tech_team_id)
            try:
                cur.execute(
                    """
                    SELECT company_id, company_name, tech_team_id,opportunityId,contactId
                    FROM contacts
                    WHERE phone = %s AND (is_delete = 0 OR is_delete IS NULL) AND is_active = 1
                    LIMIT 1
                    """,
                    (phone,),
                )
            except Exception as e:
                if "unknown column" in str(e).lower():
                    cur.execute(
                        """
                        SELECT reference AS company_id, company_name, NULL AS tech_team_id
                        FROM contacts
                        WHERE phone = %s AND (is_delete = 0 OR is_delete IS NULL)
                        LIMIT 1
                        """,
                        (phone,),
                    )
                else:
                    raise
            row = cur.fetchone()
            if not row:
                return None
            return {
                "company_id": (row[0] or "").strip(),
                "company_name": (row[1] or "").strip(),
                "tech_team_id": (row[2] or "").strip() if row[2] is not None else "",
                "opportunityId": (row[3] or "").strip() if row[3] is not None else "",
                "contactId": (row[4] or "").strip() if row[4] is not None else "",
            }
    except Exception as e:
        print("[DB] Error in fetch_contact_sfdc_by_phone:", e)
        return None
    finally:
        conn.close()


def fetch_remote_access_connect_by_call_sid(call_sid: str) -> Dict:
    """
    Fetch type, target_type, snippet from remote_access_requests and connect_requests for a call_sid.
    LEFT JOIN connect_requests so we get one row even when only remote_access exists.
    Returns dict with keys: type, target_type, snippet (may be empty).
    """
    out = {
        "type": "Remote-access / Connect-Requests",
        "target_type": "department / person",
        "snippet": "",
    }
    if not DB_ENABLED or not (call_sid or "").strip():
        return out
    conn = _get_conn()
    if conn is None:
        return out
    call_sid = (call_sid or "").strip()
    try:
        with conn.cursor() as cur:
            cur.execute(
                """
                SELECT
                  rar.transcript_snippet AS rar_snippet,
                  cr.target_type AS cr_target_type,
                  cr.transcript_snippet AS cr_snippet
                FROM (SELECT %s AS call_sid) p
                LEFT JOIN remote_access_requests rar ON rar.call_sid = p.call_sid
                LEFT JOIN connect_requests cr ON cr.call_sid = p.call_sid
                LIMIT 1
                """,
                (call_sid,),
            )
            row = cur.fetchone()
            if not row:
                return out
            rar_snippet = (row[0] or "").strip()
            cr_target_type = (row[1] or "").strip()
            cr_snippet = (row[2] or "").strip()
            if cr_target_type:
                out["target_type"] = cr_target_type
            parts = [s for s in [rar_snippet, cr_snippet] if s]
            out["snippet"] = " / ".join(parts) if parts else ""
            if rar_snippet and cr_snippet:
                out["type"] = "Remote-access / Connect-Requests"
            elif rar_snippet:
                out["type"] = "Remote-access"
            elif cr_snippet:
                out["type"] = "Connect-Requests"
    except Exception as e:
        print("[DB] Error in fetch_remote_access_connect_by_call_sid:", e)
    finally:
        conn.close()
    return out


def insert_sfdc_task_create_log(
    call_sid: str,
    phone: str,
    request_payload_json: str,
    success: bool,
    response_status_code: Optional[int] = None,
    response_body: Optional[str] = None,
    error_message: Optional[str] = None,
) -> None:
    """
    Log every Salesforce create-task API hit (success or failure) to sfdc_task_create.
    Creates the table if it does not exist.
    """
    if not DB_ENABLED:
        return
    conn = _get_conn()
    if conn is None:
        return
    try:
        with conn.cursor() as cur:
            cur.execute(
                """
                CREATE TABLE IF NOT EXISTS sfdc_task_create (
                  id BIGINT UNSIGNED AUTO_INCREMENT PRIMARY KEY,
                  call_sid VARCHAR(64) NOT NULL,
                  phone VARCHAR(64) NOT NULL DEFAULT '',
                  request_payload TEXT NOT NULL,
                  success TINYINT(1) NOT NULL DEFAULT 0,
                  response_status_code INT NULL,
                  response_body TEXT NULL,
                  error_message TEXT NULL,
                  created_at DATETIME(6) NOT NULL DEFAULT CURRENT_TIMESTAMP(6),
                  INDEX idx_call_sid (call_sid),
                  INDEX idx_created_at (created_at)
                )
                """
            )
            cur.execute(
                """
                INSERT INTO sfdc_task_create
                  (call_sid, phone, request_payload, success, response_status_code, response_body, error_message)
                VALUES (%s, %s, %s, %s, %s, %s, %s)
                """,
                (
                    call_sid or "",
                    phone or "",
                    request_payload_json or "{}",
                    1 if success else 0,
                    response_status_code,
                    (response_body or "")[:65535] if response_body else None,
                    (error_message or "")[:65535] if error_message else None,
                ),
            )
        try:
            conn.commit()
        except Exception:
            pass
    except Exception as e:
        print("[DB] Error in insert_sfdc_task_create_log:", e)
    finally:
        conn.close()


def insert_sfdc_task_create_log(
    call_sid: str,
    phone: str,
    request_payload_json: str,
    success: bool,
    response_status_code: Optional[int] = None,
    response_body: Optional[str] = None,
    error_message: Optional[str] = None,
) -> None:
    """
    Log every Salesforce create-task API hit (success or failure) to sfdc_task_create.
    Creates the table if it does not exist.
    """
    if not DB_ENABLED:
        return
    conn = _get_conn()
    if conn is None:
        return
    try:
        with conn.cursor() as cur:
            cur.execute(
                """
                CREATE TABLE IF NOT EXISTS sfdc_task_create (
                  id BIGINT UNSIGNED AUTO_INCREMENT PRIMARY KEY,
                  call_sid VARCHAR(64) NOT NULL,
                  phone VARCHAR(64) NOT NULL DEFAULT '',
                  request_payload TEXT NOT NULL,
                  success TINYINT(1) NOT NULL DEFAULT 0,
                  response_status_code INT NULL,
                  response_body TEXT NULL,
                  error_message TEXT NULL,
                  created_at DATETIME(6) NOT NULL DEFAULT CURRENT_TIMESTAMP(6),
                  INDEX idx_call_sid (call_sid),
                  INDEX idx_created_at (created_at)
                )
                """
            )
            cur.execute(
                """
                INSERT INTO sfdc_task_create
                  (call_sid, phone, request_payload, success, response_status_code, response_body, error_message)
                VALUES (%s, %s, %s, %s, %s, %s, %s)
                """,
                (
                    call_sid or "",
                    phone or "",
                    request_payload_json or "{}",
                    1 if success else 0,
                    response_status_code,
                    (response_body or "")[:65535] if response_body else None,
                    (error_message or "")[:65535] if error_message else None,
                ),
            )
        try:
            conn.commit()
        except Exception:
            pass
    except Exception as e:
        print("[DB] Error in insert_sfdc_task_create_log:", e)
    finally:
        conn.close()


def sfdc_task_create_log_exists_for_type(call_sid: str, task_type: str) -> bool:
    """
    Return True if sfdc_task_create already has a logged payload for this call_sid
    and Salesforce task type. Used to avoid duplicate follow-up technical callback tasks.
    """
    if not DB_ENABLED or not (call_sid or "").strip() or not (task_type or "").strip():
        return False

    conn = _get_conn()
    if conn is None:
        return False

    call_sid = (call_sid or "").strip()
    task_type = (task_type or "").strip()

    try:
        with conn.cursor() as cur:
            cur.execute(
                """
                SELECT 1
                FROM sfdc_task_create
                WHERE call_sid = %s
                  AND (
                       request_payload LIKE %s
                    OR request_payload LIKE %s
                  )
                LIMIT 1
                """,
                (
                    call_sid,
                    f'%"type": "{task_type}"%',
                    f'%"type":"{task_type}"%',
                ),
            )
            return cur.fetchone() is not None

    except Exception as e:
        # Table may not exist yet, or DB user may not have SELECT permission.
        print("[DB] Error in sfdc_task_create_log_exists_for_type:", e)
        return False

    finally:
        try:
            conn.close()
        except Exception:
            pass


def fetch_sfdc_tickets(
    phone_filter: Optional[str] = None,
    call_sid_filter: Optional[str] = None,
    start_date_str: Optional[str] = None,
    end_date_str: Optional[str] = None,
    outcome_filter: Optional[str] = None,
    task_owner_filter: Optional[str] = None,
    page: int = 1,
    page_size: Optional[int] = 25,
) -> Tuple[List[Dict], int]:
    """
    Paginated list of every Salesforce task-creation attempt logged in
    sfdc_task_create, with the request/response JSON parsed into individual
    fields for display, plus the raw JSON kept for a full-details view.

    task_owner_filter: exact taskOwner name from the Salesforce response.
    page_size: None = return every matching row (used by the Excel export).

    outcome_filter: None (default) = all. "created" = response contains a
    taskId (Salesforce actually created the task). "failed" = HTTP call
    failed OR Salesforce responded without a taskId (e.g. missing/invalid
    opportunityId) — the `success` DB column only reflects whether the HTTP
    request itself succeeded, not whether Salesforce accepted the task, so
    this filters on the parsed response body instead.

    Returns (rows, total_count).
    """
    if not DB_ENABLED:
        return [], 0

    conn = _get_conn()
    if conn is None:
        return [], 0

    try:
        where = []
        params: List = []

        if phone_filter:
            where.append("phone LIKE %s")
            params.append(f"%{phone_filter}%")

        if call_sid_filter:
            where.append("call_sid LIKE %s")
            params.append(f"%{call_sid_filter}%")

        if start_date_str:
            try:
                start_dt = datetime.strptime(start_date_str, "%Y-%m-%d")
                where.append("created_at >= %s")
                params.append(start_dt)
            except Exception:
                pass

        if end_date_str:
            try:
                end_dt = datetime.strptime(end_date_str, "%Y-%m-%d") + timedelta(days=1)
                where.append("created_at < %s")
                params.append(end_dt)
            except Exception:
                pass

        outcome_filter = (outcome_filter or "").strip().lower()
        if outcome_filter == "created":
            where.append("success = 1 AND response_body LIKE %s")
            params.append('%"taskId":"%')
        elif outcome_filter == "failed":
            where.append(
                "(success = 0 OR response_body IS NULL OR response_body NOT LIKE %s)"
            )
            params.append('%"taskId":"%')

        task_owner_filter = (task_owner_filter or "").strip()
        if task_owner_filter:
            # Same compact-JSON LIKE match as the taskId check above; escape
            # LIKE wildcards so names are matched literally.
            owner_like = (
                task_owner_filter.replace("\\", "\\\\")
                .replace("%", "\\%")
                .replace("_", "\\_")
            )
            where.append("response_body LIKE %s")
            params.append(f'%"taskOwner":"{owner_like}"%')

        where_sql = " AND ".join(where) if where else "1=1"

        with conn.cursor() as cur:
            cur.execute(
                f"SELECT COUNT(*) FROM sfdc_task_create WHERE {where_sql}", params
            )
            total = cur.fetchone()[0] or 0

        if total == 0:
            return [], 0

        limit_sql = ""
        query_params = list(params)
        if page_size is not None:
            page = max(1, int(page or 1))
            page_size = max(1, int(page_size or 25))
            offset = (page - 1) * page_size
            limit_sql = "LIMIT %s OFFSET %s"
            query_params += [page_size, offset]

        with conn.cursor(dictionary=True) as cur:
            cur.execute(
                f"""
                SELECT id, call_sid, phone, request_payload, success,
                       response_status_code, response_body, error_message, created_at
                FROM sfdc_task_create
                WHERE {where_sql}
                ORDER BY id DESC
                {limit_sql}
                """,
                query_params,
            )
            raw_rows = cur.fetchall() or []

        results: List[Dict] = []
        for r in raw_rows:
            # Salesforce sometimes returns an error array instead of an object,
            # e.g. [{"errorCode": "NOT_FOUND", "message": "..."}]. One row like
            # that used to abort the whole query and leave the Excel export empty.
            try:
                req = json.loads(r.get("request_payload") or "{}")
            except Exception:
                req = {}
            if isinstance(req, list):
                req = next((item for item in req if isinstance(item, dict)), {})
            elif not isinstance(req, dict):
                req = {}

            try:
                resp = json.loads(r.get("response_body") or "{}")
            except Exception:
                resp = {}
            if isinstance(resp, list):
                resp = next((item for item in resp if isinstance(item, dict)), {})
            elif not isinstance(resp, dict):
                resp = {}

            task_id_raw = resp.get("taskId")
            task_id = task_id_raw.strip() if isinstance(task_id_raw, str) else (task_id_raw or "")
            created_at = r.get("created_at")

            results.append(
                {
                    "id": r.get("id"),
                    "call_sid": r.get("call_sid") or "",
                    "phone": r.get("phone") or "",
                    "task_type": req.get("type") or "",
                    "target_type": req.get("target_type") or "",
                    "snippet": req.get("snippet") or "",
                    "company_name": req.get("company_name") or "",
                    "opportunity_id": req.get("opportunityId")
                    or resp.get("opportunityId")
                    or "",
                    "task_id": task_id or "",
                    "task_owner": resp.get("taskOwner") or "",
                    "outcome": "Created" if task_id else "Failed",
                    "response_message": resp.get("message") or "",
                    "http_success": bool(r.get("success")),
                    "response_status_code": r.get("response_status_code"),
                    "error_message": r.get("error_message") or "",
                    "created_at": created_at.isoformat() + "Z"
                    if isinstance(created_at, datetime)
                    else None,
                    "request_payload_raw": r.get("request_payload") or "",
                    "response_body_raw": r.get("response_body") or "",
                }
            )

        return results, total

    except Exception as e:
        print("[DB] Error in fetch_sfdc_tickets:", e)
        return [], 0
    finally:
        try:
            conn.close()
        except Exception:
            pass


def fetch_sfdc_task_owners() -> List[str]:
    """
    Distinct, sorted taskOwner names found in sfdc_task_create responses —
    used to populate the Task Owner filter on the Salesforce Tickets page.
    """
    if not DB_ENABLED:
        return []

    conn = _get_conn()
    if conn is None:
        return []

    try:
        with conn.cursor() as cur:
            cur.execute(
                "SELECT response_body FROM sfdc_task_create WHERE response_body LIKE %s",
                ['%"taskOwner"%'],
            )
            raw_rows = cur.fetchall() or []

        owners: Set[str] = set()
        for (body,) in raw_rows:
            try:
                owner = json.loads(body or "{}").get("taskOwner")
            except Exception:
                continue
            if isinstance(owner, str) and owner.strip():
                owners.add(owner.strip())

        return sorted(owners, key=str.lower)

    except Exception as e:
        print("[DB] Error in fetch_sfdc_task_owners:", e)
        return []
    finally:
        try:
            conn.close()
        except Exception:
            pass


# ================= FOLLOW-UP SCHEDULER HELPERS =================
FOLLOWUP_STAGE_ORDER = (7, 45, 90, 180)


def _business_slot_on_or_after_utc(from_utc: Optional[datetime] = None) -> datetime:
    """
    Normalize a desired follow-up date into a business-call slot in UTC.
    - weekends move to next business day 09:30 IST
    - before office hours => same business day 09:30 IST
    - during office hours => keep current datetime
    - after office hours => next business day 09:30 IST
    """
    if from_utc is None:
        from_utc = _now_utc()

    dt_ist = from_utc.replace(tzinfo=timezone.utc).astimezone(IST)
    d = dt_ist.date()

    while d.weekday() >= 5:
        d = d + timedelta(days=1)
        dt_ist = datetime(d.year, d.month, d.day, 9, 30, tzinfo=IST)

    start_ist = datetime(d.year, d.month, d.day, 9, 30, tzinfo=IST)
    end_ist = datetime(
        d.year, d.month, d.day, OFFICE_END_HOUR_IST, OFFICE_END_MINUTE_IST, tzinfo=IST
    )
    # end_ist = datetime(d.year, d.month, d.day, 23, 59, tzinfo=IST)

    if dt_ist < start_ist:
        return start_ist.astimezone(timezone.utc).replace(tzinfo=None)

    if dt_ist >= end_ist:
        d = d + timedelta(days=1)
        while d.weekday() >= 5:
            d = d + timedelta(days=1)
        return (
            datetime(d.year, d.month, d.day, 9, 30, tzinfo=IST)
            .astimezone(timezone.utc)
            .replace(tzinfo=None)
        )

    return from_utc


def _count_ai_messages(conn, call_sid: str) -> int:
    """Bot (ai) messages for a call — > 0 means the call was picked up and the bot spoke."""
    with conn.cursor(buffered=True) as cur:
        cur.execute(
            """
            SELECT COUNT(*)
            FROM messages
            WHERE call_sid=%s AND role='ai' AND LENGTH(TRIM(text)) > 0
            """,
            (call_sid,),
        )
        return int((cur.fetchone() or [0])[0] or 0)


def _count_meaningful_human_messages(conn, call_sid: str) -> int:
    with conn.cursor(buffered=True) as cur:
        cur.execute(
            """
            SELECT COUNT(*)
            FROM messages
            WHERE call_sid=%s AND role='human' AND LENGTH(TRIM(text)) > 0
            """,
            (call_sid,),
        )
        return int((cur.fetchone() or [0])[0] or 0)


def create_followup_lifecycle_for_contact(contact_id: int) -> Dict:
    """
    Create the new post-contact follow-up lifecycle.
    Safe to call multiple times; existing lifecycle is reused.
    """
    if not DB_ENABLED or not contact_id:
        return {"ok": False, "error": "DB not enabled or contact_id missing"}

    conn = _get_conn()
    if conn is None:
        return {"ok": False, "error": "DB connection failed"}

    try:
        with conn.cursor(dictionary=True) as cur:
            cur.execute(
                """
                SELECT id, phone, opportunityId, created_at, is_delete, is_active
                FROM contacts
                WHERE id=%s
                LIMIT 1
                """,
                (contact_id,),
            )
            row = cur.fetchone()

        if not row:
            return {"ok": False, "error": "Contact not found"}

        phone = (row.get("phone") or "").strip()
        opt_id = (row.get("opportunityId") or "").strip()
        created_at = row.get("created_at") or _now_utc()
        if not phone:
            return {"ok": False, "error": "Contact phone missing"}

        # conn.start_transaction()
        with conn.cursor(buffered=True) as cur:
            cur.execute(
                """
                SELECT log_id
                FROM user_call_logs
                WHERE phone=%s AND COALESCE(opt_id,'')=%s
                ORDER BY id ASC
                LIMIT 1
                """,
                (phone, opt_id),
            )
            existing = cur.fetchone()
            if existing:
                conn.commit()
                return {"ok": True, "created": False, "log_id": int(existing[0])}

            cur.execute("SELECT COALESCE(MAX(log_id), 0) + 1 FROM user_call_logs")
            log_id = int((cur.fetchone() or [1])[0] or 1)

            for stage in FOLLOWUP_STAGE_ORDER:
                schedule_dt = _business_slot_on_or_after_utc(
                    created_at + timedelta(days=int(stage))
                )
                cur.execute(
                    """
                    INSERT INTO user_call_logs
                        (log_id, opt_id, phone, schedule_call_date, call_number_type,
                         call_status, created_at, updated_at, current_call_sid, last_call_sid,
                         last_call_status, attempt_count, completed_at)
                    VALUES
                        (%s, %s, %s, %s, %s,
                         0, NOW(6), NOW(6), NULL, NULL,
                         NULL, 0, NULL)
                    """,
                    (log_id, opt_id or None, phone, schedule_dt, int(stage)),
                )
        conn.commit()
        return {"ok": True, "created": True, "log_id": log_id}
    except Exception as e:
        try:
            conn.rollback()
        except Exception:
            pass
        print("[DB] Error in create_followup_lifecycle_for_contact:", e)
        return {"ok": False, "error": str(e)}
    finally:
        try:
            conn.close()
        except Exception:
            pass


def fetch_due_followup_log(now_utc: Optional[datetime] = None) -> Optional[Dict]:
    if not DB_ENABLED:
        return None
    if now_utc is None:
        now_utc = _now_utc()
    conn = _get_conn()
    if conn is None:
        return None

    try:
        with conn.cursor(dictionary=True) as cur:
            cur.execute(
                """
                SELECT u.id, u.log_id, u.opt_id, u.phone, u.schedule_call_date,
                       u.call_number_type, u.call_status, u.current_call_sid,
                       u.last_call_sid, u.last_call_status, u.attempt_count,
                       c.id AS contact_id
                FROM user_call_logs u
                INNER JOIN contacts c
                    ON c.phone = u.phone
                   AND c.is_delete = 0
                   AND c.is_active = 0
                LEFT JOIN contact_call_state s
                    ON s.contact_id = c.id
                WHERE u.call_status = 0
                  AND (u.current_call_sid IS NULL OR u.current_call_sid = '')
                  AND u.schedule_call_date <= %s
                  AND COALESCE(s.state, 'pending') <> 'do_not_call'
                  AND NOT EXISTS (
                      SELECT 1
                      FROM user_call_logs prev
                      WHERE prev.log_id = u.log_id
                        AND prev.call_number_type < u.call_number_type
                        AND prev.call_status = 0
                  )
                ORDER BY u.schedule_call_date ASC, u.id ASC
                LIMIT 1
                """,
                (now_utc,),
            )
            row = cur.fetchone()
            return row or None
    except Exception as e:
        print("[DB] Error in fetch_due_followup_log:", e)
        return None
    finally:
        try:
            conn.close()
        except Exception:
            pass


def mark_followup_call_started(user_call_log_id: int, call_sid: str) -> bool:
    if not DB_ENABLED or not user_call_log_id or not call_sid:
        return False
    conn = _get_conn()
    if conn is None:
        return False
    try:
        with conn.cursor() as cur:
            cur.execute(
                """
                UPDATE user_call_logs
                SET current_call_sid=%s,
                    last_call_sid=%s,
                    last_call_status='initiated',
                    attempt_count=attempt_count+1,
                    updated_at=NOW(6)
                WHERE id=%s
                """,
                (call_sid, call_sid, user_call_log_id),
            )
        conn.commit()
        return True
    except Exception as e:
        print("[DB] Error in mark_followup_call_started:", e)
        return False
    finally:
        try:
            conn.close()
        except Exception:
            pass


def fetch_followup_log_by_call_sid(call_sid: str) -> Optional[Dict]:
    if not DB_ENABLED or not call_sid:
        return None
    conn = _get_conn()
    if conn is None:
        return None
    try:
        with conn.cursor(dictionary=True) as cur:
            cur.execute(
                """
                SELECT id, log_id, opt_id, phone, schedule_call_date, call_number_type,
                       call_status, current_call_sid, last_call_sid, last_call_status,
                       attempt_count, completed_at, created_at, updated_at
                FROM user_call_logs
                WHERE current_call_sid=%s OR last_call_sid=%s
                ORDER BY id ASC
                LIMIT 1
                """,
                (call_sid, call_sid),
            )
            return cur.fetchone()
    except Exception as e:
        print("[DB] Error in fetch_followup_log_by_call_sid:", e)
        return None
    finally:
        try:
            conn.close()
        except Exception:
            pass


def finalize_followup_from_twilio_status(call_sid: str, raw_status: str) -> Dict:
    """
    Business-success rule for the new scheduler:
    - success only when Twilio ended as completed AND at least one meaningful human transcript exists.
    - otherwise keep the same stage pending and move it to the next business day 09:30 IST.
    - every retry shift also moves all future pending stages for the same log_id forward by the same delta.
    """
    if not DB_ENABLED or not call_sid or not raw_status:
        return {"ok": False, "error": "Missing inputs"}

    status = (raw_status or "").strip().lower()
    terminal = {"completed", "busy", "failed", "no-answer", "canceled"}
    if status not in terminal:
        conn = _get_conn()
        if conn is None:
            return {"ok": False, "error": "DB connection failed"}
        try:
            with conn.cursor() as cur:
                cur.execute(
                    "UPDATE user_call_logs SET last_call_status=%s, updated_at=NOW(6) WHERE current_call_sid=%s OR last_call_sid=%s",
                    (status, call_sid, call_sid),
                )
            conn.commit()
            return {"ok": True, "terminal": False}
        except Exception as e:
            print("[DB] Error updating non-terminal followup status:", e)
            return {"ok": False, "error": str(e)}
        finally:
            try:
                conn.close()
            except Exception:
                pass

    conn = _get_conn()
    if conn is None:
        return {"ok": False, "error": "DB connection failed"}

    try:
        conn.start_transaction()
        with conn.cursor(dictionary=True) as cur:
            cur.execute(
                """
                SELECT id, log_id, schedule_call_date, call_number_type, call_status, attempt_count
                FROM user_call_logs
                WHERE current_call_sid=%s OR last_call_sid=%s
                ORDER BY id ASC
                LIMIT 1
                FOR UPDATE
                """,
                (call_sid, call_sid),
            )
            row = cur.fetchone()

        if not row:
            conn.rollback()
            return {"ok": False, "error": "Follow-up row not found"}

        human_count = _count_meaningful_human_messages(conn, call_sid)
        # Business success = customer spoke (human_count > 0).
        # Do NOT require status=="completed" - Exotel sometimes reports no-answer
        # for the voicebot leg even when the customer answered and conversed.
        business_success = human_count > 0
        now_utc = _now_utc()

        if business_success:
            with conn.cursor() as cur:
                cur.execute(
                    """
                    UPDATE user_call_logs
                    SET call_status=1,
                        current_call_sid=NULL,
                        last_call_sid=%s,
                        last_call_status='completed',
                        completed_at=NOW(6),
                        updated_at=NOW(6)
                    WHERE id=%s
                    """,
                    (call_sid, int(row["id"])),
                )
            conn.commit()
            return {
                "ok": True,
                "terminal": True,
                "business_success": True,
                "user_call_log_id": int(row["id"]),
                "call_number_type": int(row["call_number_type"]),
            }

        old_schedule = row.get("schedule_call_date") or now_utc
        base_dt = now_utc if now_utc > old_schedule else old_schedule
        new_schedule = next_business_day_930_ist_utc(base_dt)
        delta = new_schedule - old_schedule
        failure_status = (
            "answered_no_response"
            if status == "completed" and human_count <= 0
            else status
        )

        with conn.cursor() as cur:
            cur.execute(
                """
                UPDATE user_call_logs
                SET schedule_call_date=%s,
                    current_call_sid=NULL,
                    last_call_sid=%s,
                    last_call_status=%s,
                    updated_at=NOW(6)
                WHERE id=%s
                """,
                (new_schedule, call_sid, failure_status, int(row["id"])),
            )
            if delta.total_seconds() != 0:
                cur.execute(
                    """
                    UPDATE user_call_logs
                    SET schedule_call_date=DATE_ADD(schedule_call_date, INTERVAL %s MICROSECOND),
                        updated_at=NOW(6)
                    WHERE log_id=%s
                      AND call_status=0
                      AND call_number_type > %s
                    """,
                    (
                        int(delta.total_seconds() * 1000000),
                        int(row["log_id"]),
                        int(row["call_number_type"]),
                    ),
                )
        conn.commit()
        return {
            "ok": True,
            "terminal": True,
            "business_success": False,
            "retry_status": failure_status,
            "next_schedule_call_date": new_schedule.isoformat() + "Z",
            "user_call_log_id": int(row["id"]),
            "call_number_type": int(row["call_number_type"]),
        }
    except Exception as e:
        try:
            conn.rollback()
        except Exception:
            pass
        print("[DB] Error in finalize_followup_from_twilio_status:", e)
        return {"ok": False, "error": str(e)}
    finally:
        try:
            conn.close()
        except Exception:
            pass


def insert_followup_question_responses(
    ctx: Dict, call_sid: str, rows: List[Dict]
) -> int:
    """
    Save extracted follow-up question/answer rows without using DELETE.

    Live MySQL user may not have DELETE permission. The old implementation
    deleted existing rows first, so a DELETE permission failure prevented all
    INSERTs. This version is idempotent using SELECT -> UPDATE/INSERT.
    """
    if not DB_ENABLED or not ctx or not call_sid:
        return 0

    conn = _get_conn()
    if conn is None:
        return 0

    saved = 0

    try:
        user_call_log_id = int(ctx["id"])
        log_id = int(ctx["log_id"])
        opt_id = ctx.get("opt_id")
        phone = ctx.get("phone") or ""
        call_number_type = int(ctx.get("call_number_type") or 0)

        with conn.cursor() as cur:
            for idx, row in enumerate(rows or [], start=1):
                question_key = (row.get("question_key") or f"question_{idx}").strip()[
                    :64
                ]
                question_text = (row.get("question_text") or "")[:65535]
                answer_text = (row.get("answer_text") or "")[:65535]
                answer_label = (row.get("answer_label") or "")[:64]
                asked_flag = 1 if row.get("asked_flag") else 0
                answered_flag = 1 if row.get("answered_flag") else 0
                confidence = float(row.get("confidence") or 0.0)

                cur.execute(
                    """
                    SELECT 1
                    FROM user_call_question_responses
                    WHERE user_call_log_id=%s
                      AND call_sid=%s
                      AND question_key=%s
                    LIMIT 1
                    """,
                    (user_call_log_id, call_sid, question_key),
                )
                exists = cur.fetchone() is not None

                if exists:
                    cur.execute(
                        """
                        UPDATE user_call_question_responses
                        SET log_id=%s,
                            opt_id=%s,
                            phone=%s,
                            call_number_type=%s,
                            question_text=%s,
                            answer_text=%s,
                            answer_label=%s,
                            asked_flag=%s,
                            answered_flag=%s,
                            confidence=%s
                        WHERE user_call_log_id=%s
                          AND call_sid=%s
                          AND question_key=%s
                        """,
                        (
                            log_id,
                            opt_id,
                            phone,
                            call_number_type,
                            question_text,
                            answer_text,
                            answer_label,
                            asked_flag,
                            answered_flag,
                            confidence,
                            user_call_log_id,
                            call_sid,
                            question_key,
                        ),
                    )
                else:
                    cur.execute(
                        """
                        INSERT INTO user_call_question_responses
                            (user_call_log_id, log_id, opt_id, phone, call_sid, call_number_type,
                             question_key, question_text, answer_text, answer_label,
                             asked_flag, answered_flag, confidence)
                        VALUES
                            (%s, %s, %s, %s, %s, %s,
                             %s, %s, %s, %s,
                             %s, %s, %s)
                        """,
                        (
                            user_call_log_id,
                            log_id,
                            opt_id,
                            phone,
                            call_sid,
                            call_number_type,
                            question_key,
                            question_text,
                            answer_text,
                            answer_label,
                            asked_flag,
                            answered_flag,
                            confidence,
                        ),
                    )

                saved += 1

        conn.commit()
        print(f"[DB] Saved {saved} follow-up question response row(s) for {call_sid}")

    except Exception as e:
        print("[DB] Error in insert_followup_question_responses:", e)
        try:
            conn.rollback()
        except Exception:
            pass
        saved = 0

    finally:
        try:
            conn.close()
        except Exception:
            pass

    return saved


def insert_followup_action_requests(ctx: Dict, call_sid: str, rows: List[Dict]) -> int:
    """
    Save extracted follow-up action requests without using DELETE.

    Uses SELECT -> UPDATE/INSERT so the live DB user only needs SELECT, UPDATE,
    and INSERT permissions. Empty rows simply mean no action request was detected.
    """
    if not DB_ENABLED or not ctx or not call_sid:
        return 0

    conn = _get_conn()
    if conn is None:
        return 0

    saved = 0

    try:
        user_call_log_id = int(ctx["id"])
        log_id = int(ctx["log_id"])
        opt_id = ctx.get("opt_id")
        phone = ctx.get("phone") or ""
        call_number_type = int(ctx.get("call_number_type") or 0)

        with conn.cursor() as cur:
            for idx, row in enumerate(rows or [], start=1):
                request_type = (row.get("request_type") or "")[:64]
                if not request_type:
                    continue

                request_details = (row.get("request_details") or "")[:65535]
                source_question_key = (
                    row.get("source_question_key") or f"request_{idx}"
                )[:64]
                source_answer = (row.get("source_answer") or "")[:65535]
                preferred_callback_note = (row.get("preferred_callback_note") or "")[
                    :255
                ]

                cur.execute(
                    """
                    SELECT 1
                    FROM user_call_followup_requests
                    WHERE user_call_log_id=%s
                      AND call_sid=%s
                      AND request_type=%s
                      AND source_question_key=%s
                    LIMIT 1
                    """,
                    (user_call_log_id, call_sid, request_type, source_question_key),
                )
                exists = cur.fetchone() is not None

                if exists:
                    cur.execute(
                        """
                        UPDATE user_call_followup_requests
                        SET log_id=%s,
                            opt_id=%s,
                            phone=%s,
                            call_number_type=%s,
                            request_status=COALESCE(NULLIF(request_status, ''), 'open'),
                            request_details=%s,
                            source_answer=%s,
                            preferred_callback_note=%s
                        WHERE user_call_log_id=%s
                          AND call_sid=%s
                          AND request_type=%s
                          AND source_question_key=%s
                        """,
                        (
                            log_id,
                            opt_id,
                            phone,
                            call_number_type,
                            request_details,
                            source_answer,
                            preferred_callback_note,
                            user_call_log_id,
                            call_sid,
                            request_type,
                            source_question_key,
                        ),
                    )
                else:
                    cur.execute(
                        """
                        INSERT INTO user_call_followup_requests
                            (user_call_log_id, log_id, opt_id, phone, call_sid, call_number_type,
                             request_type, request_status, request_details,
                             source_question_key, source_answer, preferred_callback_note)
                        VALUES
                            (%s, %s, %s, %s, %s, %s,
                             %s, 'open', %s,
                             %s, %s, %s)
                        """,
                        (
                            user_call_log_id,
                            log_id,
                            opt_id,
                            phone,
                            call_sid,
                            call_number_type,
                            request_type,
                            request_details,
                            source_question_key,
                            source_answer,
                            preferred_callback_note,
                        ),
                    )

                saved += 1

        conn.commit()
        print(f"[DB] Saved {saved} follow-up action request row(s) for {call_sid}")

    except Exception as e:
        print("[DB] Error in insert_followup_action_requests:", e)
        try:
            conn.rollback()
        except Exception:
            pass
        saved = 0

    finally:
        try:
            conn.close()
        except Exception:
            pass

    return saved

    # ==========================================================================================================
    # Call APIS Extrernal


def fetch_call_status_by_sid(call_sid: str) -> Optional[str]:
    """
    Fetch status from custom_calls first, otherwise from normal calls.
    """
    if not DB_ENABLED or not call_sid:
        return None

    custom_status = fetch_custom_call_status_by_sid(call_sid)
    if custom_status is not None:
        return custom_status

    conn = _get_conn()
    if conn is None:
        return None

    try:
        with conn.cursor() as cur:
            cur.execute(
                "SELECT status FROM calls WHERE call_sid = %s ORDER BY id DESC LIMIT 1",
                (call_sid,),
            )
            row = cur.fetchone()
            return row[0] if row else None

    except Exception as e:
        print("[DB] Error in fetch_call_status_by_sid:", e)
        return None

    finally:
        try:
            conn.close()
        except Exception:
            pass


def fetch_ai_summary_for_call_sid(call_sid: str) -> Optional[str]:
    """
    Fetch summary from custom_messages first, otherwise from normal messages.
    """
    if not DB_ENABLED or not call_sid:
        return None

    custom_summary = fetch_custom_ai_summary_for_call_sid(call_sid)
    if custom_summary is not None:
        return custom_summary

    conn = _get_conn()
    if conn is None:
        return None

    try:
        with conn.cursor() as cur:
            cur.execute(
                """
                SELECT text
                FROM messages
                WHERE call_sid = %s AND role = 'ai_summary'
                ORDER BY id DESC
                LIMIT 1
                """,
                (call_sid,),
            )
            row = cur.fetchone()
            return row[0] if row else None

    except Exception as e:
        print("[DB] Error in fetch_ai_summary_for_call_sid:", e)
        return None

    finally:
        try:
            conn.close()
        except Exception:
            pass


def fetch_custom_call_result_payload(call_sid: str) -> Dict[str, Any]:
    status = fetch_call_status_by_sid(call_sid)
    messages = fetch_messages_for_call_sid(call_sid)
    summary = fetch_ai_summary_for_call_sid(call_sid)

    conversation = []
    for m in messages:
        role = (m.get("role") or "").strip().lower()
        if role in {"human", "ai"}:
            conversation.append(
                {
                    "role": role,
                    "text": m.get("text") or "",
                    "ts": m.get("ts"),
                }
            )

    return {
        "sid": call_sid,
        "status": status,
        "conversation": conversation,
        "summary": summary,
        "summary_ready": bool(summary),
    }


def fetch_call_number_type_by_call_sid(call_sid: str) -> Optional[int]:
    """
    Fetch follow-up call_number_type for the current call_sid.

    /api/salesforce/contacts converts clm_days into user_call_logs.call_number_type.
    During follow-up calling, current_call_sid and last_call_sid are set to Exotel call_sid.
    """
    if not DB_ENABLED or not (call_sid or "").strip():
        return None

    conn = _get_conn()
    if conn is None:
        return None

    try:
        with conn.cursor() as cur:
            cur.execute(
                """
                SELECT call_number_type
                FROM user_call_logs
                WHERE current_call_sid = %s
                   OR last_call_sid = %s
                ORDER BY updated_at DESC, id DESC
                LIMIT 1
                """,
                (call_sid, call_sid),
            )
            row = cur.fetchone()

            if not row or row[0] is None:
                return None

            return int(row[0])

    except Exception as e:
        print("[DB] Error in fetch_call_number_type_by_call_sid:", e)
        return None

    finally:
        try:
            conn.close()
        except Exception:
            pass


def schedule_single_followup_stage_for_contact(
    contact_id: int,
    call_number_type: int,
    schedule_from_utc: Optional[datetime] = None,
) -> Dict:
    """
    Create or reschedule exactly ONE follow-up stage for a contact.

    Used by /api/salesforce/contacts when Salesforce sends clm_days.

    Behavior:
    - does NOT create the full 7/45/90/180 lifecycle
    - creates one standalone user_call_logs row for the requested stage
    - if a pending standalone row for the same stage already exists, reschedules it
    - makes the row due immediately (normalized to office hours/business slot)
    """
    if not DB_ENABLED or not contact_id:
        return {"ok": False, "error": "DB not enabled or contact_id missing"}

    try:
        stage = int(call_number_type)
    except Exception:
        return {"ok": False, "error": "Invalid call_number_type"}

    if stage not in FOLLOWUP_STAGE_ORDER:
        return {
            "ok": False,
            "error": f"Unsupported follow-up stage: {call_number_type}",
        }

    if schedule_from_utc is None:
        schedule_from_utc = _now_utc()

    schedule_dt = _business_slot_on_or_after_utc(schedule_from_utc)

    conn = _get_conn()
    if conn is None:
        return {"ok": False, "error": "DB connection failed"}

    try:
        # Start transaction BEFORE any SELECT/UPDATE
        conn.start_transaction()

        with conn.cursor(dictionary=True) as cur:
            cur.execute(
                """
                SELECT id, phone, COALESCE(opportunityId, '') AS opt_id
                FROM contacts
                WHERE id=%s
                LIMIT 1
                """,
                (contact_id,),
            )
            contact = cur.fetchone()

        if not contact:
            conn.rollback()
            return {"ok": False, "error": "Contact not found"}

        phone = (contact.get("phone") or "").strip()
        opt_id = (contact.get("opt_id") or "").strip()

        if not phone:
            conn.rollback()
            return {"ok": False, "error": "Contact phone missing"}

        # Reuse only if there is already a pending STANDALONE row for the same stage.
        # If an old multi-stage lifecycle exists, do NOT reuse it because earlier stages
        # may block this requested stage.
        existing_row = None
        with conn.cursor(dictionary=True) as cur:
            cur.execute(
                """
                SELECT
                    u.id,
                    u.log_id,
                    (
                        SELECT COUNT(*)
                        FROM user_call_logs x
                        WHERE x.log_id = u.log_id
                    ) AS total_rows_in_log,
                    (
                        SELECT COUNT(*)
                        FROM user_call_logs p
                        WHERE p.log_id = u.log_id
                          AND p.call_number_type < u.call_number_type
                          AND p.call_status = 0
                    ) AS pending_previous_rows
                FROM user_call_logs u
                WHERE u.phone=%s
                  AND COALESCE(u.opt_id, '')=%s
                  AND u.call_number_type=%s
                  AND u.call_status=0
                ORDER BY u.id DESC
                LIMIT 1
                FOR UPDATE
                """,
                (phone, opt_id, stage),
            )
            existing_row = cur.fetchone()

        if existing_row:
            total_rows_in_log = int(existing_row.get("total_rows_in_log") or 0)
            pending_previous_rows = int(existing_row.get("pending_previous_rows") or 0)

            if total_rows_in_log == 1 and pending_previous_rows == 0:
                with conn.cursor() as cur:
                    cur.execute(
                        """
                        UPDATE user_call_logs
                        SET schedule_call_date=%s,
                            call_status=0,
                            current_call_sid=NULL,
                            completed_at=NULL,
                            updated_at=NOW(6)
                        WHERE id=%s
                        """,
                        (schedule_dt, int(existing_row["id"])),
                    )

                conn.commit()
                return {
                    "ok": True,
                    "created": False,
                    "rescheduled": True,
                    "user_call_log_id": int(existing_row["id"]),
                    "log_id": int(existing_row["log_id"]),
                    "call_number_type": stage,
                    "schedule_call_date": schedule_dt.isoformat(sep=" "),
                }

        # Create a fresh standalone log_id for this one requested stage
        with conn.cursor() as cur:
            cur.execute("SELECT COALESCE(MAX(log_id), 0) + 1 FROM user_call_logs")
            row = cur.fetchone()
            log_id = int((row[0] if row else 1) or 1)

            cur.execute(
                """
                INSERT INTO user_call_logs
                    (
                        log_id, opt_id, phone, schedule_call_date, call_number_type,
                        call_status, created_at, updated_at, current_call_sid,
                        last_call_sid, last_call_status, attempt_count, completed_at
                    )
                VALUES
                    (
                        %s, %s, %s, %s, %s,
                        0, NOW(6), NOW(6), NULL,
                        NULL, NULL, 0, NULL
                    )
                """,
                (log_id, opt_id or None, phone, schedule_dt, stage),
            )
            user_call_log_id = int(cur.lastrowid or 0)

        conn.commit()
        return {
            "ok": True,
            "created": True,
            "rescheduled": False,
            "user_call_log_id": user_call_log_id,
            "log_id": log_id,
            "call_number_type": stage,
            "schedule_call_date": schedule_dt.isoformat(sep=" "),
        }

    except Exception as e:
        try:
            conn.rollback()
        except Exception:
            pass
        print("[DB] Error in schedule_single_followup_stage_for_contact:", e)
        return {"ok": False, "error": str(e)}
    finally:
        try:
            conn.close()
        except Exception:
            pass


# ------------- FOLLOW-UP REPORT QUERY -------------


def _parse_sfdc_task_response(raw) -> Dict[str, Any]:
    """
    Read a Salesforce create-task response stored in sfdc_task_create.response_body.

    Returns {"created": bool, "owner": str}:
      created - Salesforce really created a task. The HTTP call can succeed
                (success=1 in the table) while the body says {"status":"failed"}
                (for example "shared opportunity does not exist"): that is not a task.
      owner   - the assignee ("taskOwner"), or "" when there is none.

    Tolerates the shapes Apex REST can return: a JSON object, a JSON string that
    itself contains JSON (double-encoded), or a list of objects.
    """
    out: Dict[str, Any] = {"created": False, "owner": ""}
    body = raw
    for _ in range(2):  # unwrap a JSON string that holds JSON
        if isinstance(body, (str, bytes)):
            try:
                body = json.loads(body)
            except (json.JSONDecodeError, TypeError, ValueError):
                return out
        else:
            break

    items = body if isinstance(body, list) else [body]
    for item in items:
        if not isinstance(item, dict):
            continue
        status = str(item.get("status") or "").strip().lower()
        owner = str(
            item.get("taskOwner")
            or item.get("TaskOwner")
            or item.get("taskOwnerName")
            or ""
        ).strip()
        if owner.lower() in ("null", "none"):
            owner = ""
        if status == "success" or item.get("taskId") or (owner and status != "failed"):
            out["created"] = True
        if owner and not out["owner"]:
            out["owner"] = owner
    return out


def fetch_followup_report_rows(
    stage: int,
    start_date_str: Optional[str] = None,
    end_date_str: Optional[str] = None,
    phone_filter: Optional[str] = None,
    include_all_statuses: bool = False,
    call_type: Optional[str] = None,
) -> List[Dict]:
    """
    Fetch follow-up call data for Excel report generation.

    By default (include_all_statuses=False) this only returns calls where the
    follow-up survey was actually completed (call_status=1) — this is the
    behavior the daily automated email report relies on ("Total completed
    calls: N" in its copy).

    When include_all_statuses=True, every call attempt for the stage/date
    range is returned regardless of outcome (no-answer, busy, failed,
    callback, etc.) — used by the manual /export/followup-report download so
    it reflects every dialed call, not just the ones that finished the
    questionnaire. Rows for calls that never connected/completed simply have
    empty answers/conversation/summary and call_answered="No".

    call_type: None (default) = both. "fresh" = attempt_count <= 1 (first
    time this row was ever dialed). "rescheduled" = attempt_count > 1 (a
    retry after a prior no-answer/busy/failed attempt). attempt_count is
    incremented every time a call actually starts (mark_followup_call_started),
    so this directly reflects whether the row has been retried before.

    Returns one dict per call with:
    - phone, call_answered, call_duration (seconds), call_status (raw outcome)
    - answers: {question_key: answer_text, ...}
    - has_action_request: bool
    - assigned_user: str
    - call_sid, completed_at, call_number_type
    """
    if not DB_ENABLED:
        return []

    conn = _get_conn()
    if conn is None:
        return []

    try:
        where = ["ucl.call_number_type = %s"]
        params: List = [int(stage)]

        if not include_all_statuses:
            where.append("ucl.call_status = 1")

        if phone_filter:
            where.append("ucl.phone LIKE %s")
            params.append(f"%{phone_filter}%")

        call_type = (call_type or "").strip().lower()
        if call_type == "fresh":
            where.append("COALESCE(ucl.attempt_count, 0) <= 1")
        elif call_type == "rescheduled":
            where.append("COALESCE(ucl.attempt_count, 0) > 1")

        # Effective date used for filtering/sorting: completed_at when the
        # survey finished, otherwise updated_at (touched on every call-status
        # webhook, including no-answer/busy/failed) so calls that never
        # completed still fall into the right date bucket.
        # created_at is when the follow-up was scheduled (often days before the
        # dial), so a no-answer/busy/failed call must be bucketed by updated_at.
        # date_expr = "COALESCE(ucl.completed_at, ucl.created_at)"
        date_expr = "COALESCE(ucl.created_at)"
        # if not include_all_statuses:
        #     # Preserve prior behavior exactly: completed-only report always
        #     # required completed_at to be set when a date filter is applied.
        #     date_expr = "ucl.completed_at"

        if start_date_str:
            try:
                # start_dt = datetime.strptime(start_date_str, "%Y-%m-%d")
                start_dt = datetime.strptime(start_date_str, "%Y-%m-%d") - timedelta(
                    days=1
                )
                # if not include_all_statuses:
                # where.append("ucl.completed_at IS NOT NULL")
                where.append(f"{date_expr} >= %s")
                params.append(start_dt)
            except Exception:
                pass

        if end_date_str:
            try:
                # end_dt = datetime.strptime(end_date_str, "%Y-%m-%d") + timedelta(days=1)
                end_dt = (
                    datetime.strptime(end_date_str, "%Y-%m-%d")
                    - timedelta(days=1)
                    + timedelta(days=1)
                )
                where.append(f"{date_expr} < %s")
                params.append(end_dt)
            except Exception:
                pass

        where_sql = " AND ".join(where)

        # Fetch call log rows for this stage
        # NOTE: We do NOT use TIMESTAMPDIFF(started_at, ended_at) for duration because
        # ended_at is set when the terminal status webhook arrives, which can be delayed
        # by minutes or hours after the actual call ended. Instead we compute duration
        # from the messages table (first to last message timestamp) which reflects the
        # actual conversation window accurately.
        #
        # A contact can be dialed more than once in a day (busy/no-answer retries).
        # Each attempt is a distinct row in user_call_logs, so without dedup the report
        # would list the same phone multiple times for one day. Keep only the latest
        # attempt per (phone, calendar day) via ROW_NUMBER().

        #         query = f"""
        #     SELECT
        #         user_call_log_id, phone, last_call_sid, last_call_status,
        #         completed_at, updated_at, call_number_type
        #     FROM (
        #         SELECT
        #             ucl.id AS user_call_log_id,
        #             ucl.phone,
        #             ucl.last_call_sid,
        #             ucl.last_call_status,
        #             ucl.completed_at,
        #             ucl.updated_at,
        #             ucl.call_number_type,
        #             {date_expr} AS effective_dt,
        #             ROW_NUMBER() OVER (
        #                 PARTITION BY ucl.phone, DATE({date_expr})
        #                 ORDER BY {date_expr} DESC, ucl.id DESC
        #             ) AS rn
        #         FROM user_call_logs ucl
        #         WHERE {where_sql}
        #     ) t
        #     WHERE rn = 1
        #     ORDER BY effective_dt DESC
        # """

        #         # Print SQL and parameters separately
        #         print("SQL Query:")
        #         print(query)

        #         print("\nBound Parameters:")
        #         print(params)

        #         # Print query with parameters substituted (for debugging only)
        #         debug_query = query
        #         for param in params:
        #             value = (
        #                 f"'{param.strftime('%Y-%m-%d %H:%M:%S')}'"
        #                 if isinstance(param, datetime)
        #                 else f"'{param}'"
        #                 if isinstance(param, str)
        #                 else str(param)
        #             )
        #             debug_query = debug_query.replace("%s", value, 1)

        #         print("\nQuery with parameters substituted:")
        #         print(debug_query)

        with conn.cursor(dictionary=True) as cur:
            cur.execute(
                f"""
                SELECT
                    user_call_log_id, phone, last_call_sid, last_call_status,
                    completed_at, updated_at, call_number_type
                FROM (
                    SELECT
                        ucl.id AS user_call_log_id,
                        ucl.phone,
                        ucl.last_call_sid,
                        ucl.last_call_status,
                        ucl.completed_at,
                        ucl.updated_at,
                        ucl.call_number_type,
                        {date_expr} AS effective_dt,
                        ROW_NUMBER() OVER (
                            PARTITION BY ucl.phone, DATE({date_expr})
                            ORDER BY {date_expr} DESC, ucl.id DESC
                        ) AS rn
                    FROM user_call_logs ucl
                    WHERE {where_sql}
                ) t
                WHERE rn = 1
                ORDER BY effective_dt DESC
                """,
                params,
            )
            log_rows = cur.fetchall() or []

        if not log_rows:
            return []

        log_ids = [int(r["user_call_log_id"]) for r in log_rows]
        call_sids = [r["last_call_sid"] for r in log_rows if r.get("last_call_sid")]

        # Compute actual call duration from messages table:
        # TIMESTAMPDIFF between first and last message for each call_sid.
        # This is accurate because messages are written in real-time during the call.
        duration_map: Dict[str, int] = {}  # { call_sid: seconds }
        if call_sids:
            fmt = ",".join(["%s"] * len(call_sids))
            with conn.cursor(dictionary=True) as cur:
                cur.execute(
                    f"""
                    SELECT
                        call_sid,
                        TIMESTAMPDIFF(SECOND, MIN(ts), MAX(ts)) AS duration_seconds
                    FROM messages
                    WHERE call_sid IN ({fmt})
                      AND role IN ('human', 'ai')
                    GROUP BY call_sid
                    """,
                    call_sids,
                )
                for row in cur.fetchall() or []:
                    sid = (row.get("call_sid") or "").strip()
                    dur = row.get("duration_seconds")
                    if sid and dur is not None:
                        duration_map[sid] = max(0, int(dur))

        # Fetch all question responses for these log IDs
        q_responses: Dict[int, Dict[str, str]] = {}
        if log_ids:
            fmt = ",".join(["%s"] * len(log_ids))
            with conn.cursor(dictionary=True) as cur:
                cur.execute(
                    f"""
                    SELECT user_call_log_id, question_key, answer_text
                    FROM user_call_question_responses
                    WHERE user_call_log_id IN ({fmt})
                    """,
                    log_ids,
                )
                for qr in cur.fetchall() or []:
                    lid = int(qr["user_call_log_id"])
                    if lid not in q_responses:
                        q_responses[lid] = {}
                    q_responses[lid][qr["question_key"]] = (
                        qr.get("answer_text") or ""
                    ).strip()

        # Fetch all action requests for these log IDs
        has_action: Dict[int, bool] = {}
        if log_ids:
            fmt = ",".join(["%s"] * len(log_ids))
            with conn.cursor(dictionary=True) as cur:
                cur.execute(
                    f"""
                    SELECT user_call_log_id, request_type
                    FROM user_call_followup_requests
                    WHERE user_call_log_id IN ({fmt})
                    ORDER BY id ASC
                    """,
                    log_ids,
                )
                for ar in cur.fetchall() or []:
                    lid = int(ar["user_call_log_id"])
                    has_action[lid] = True

        # Fetch assigned user from sfdc_task_create table.
        # When a Salesforce task is created for this call, the response_body JSON
        # contains a "taskOwner" field. That value is the assigned user.
        # If no SFDC task was created or taskOwner is null/empty, column stays blank.
        # Maps call_sid -> taskOwner value
        assigned_user_map: Dict[str, str] = {}  # { call_sid: taskOwner }
        # Calls for which Salesforce really created a task. "success = 1" in
        # sfdc_task_create only means HTTP 200: the body can still say
        # {"status":"failed", ...}, which is NOT a ticket.
        ticket_created_sids: Set[str] = set()
        if call_sids:
            fmt = ",".join(["%s"] * len(call_sids))
            with conn.cursor(dictionary=True) as cur:
                cur.execute(
                    f"""
                    SELECT call_sid, response_body
                    FROM sfdc_task_create
                    WHERE call_sid IN ({fmt})
                      AND success = 1
                      AND response_body IS NOT NULL
                      AND response_body != ''
                    ORDER BY id DESC
                    """,
                    call_sids,
                )
                for row in cur.fetchall() or []:
                    sid_key = (row.get("call_sid") or "").strip()
                    if not sid_key:
                        continue
                    info = _parse_sfdc_task_response(row.get("response_body"))
                    if info["created"]:
                        ticket_created_sids.add(sid_key)
                    # Latest row that names an owner wins (rows come newest first).
                    if info["owner"] and sid_key not in assigned_user_map:
                        assigned_user_map[sid_key] = info["owner"]

        # Fetch customer name and company_name from contacts table
        phones = list(
            {(r.get("phone") or "").strip() for r in log_rows if r.get("phone")}
        )
        contact_name_map: Dict[str, str] = {}  # { phone: name }
        contact_company_map: Dict[str, str] = {}  # { phone: company_name }
        if phones:
            fmt = ",".join(["%s"] * len(phones))
            with conn.cursor(dictionary=True) as cur:
                cur.execute(
                    f"""
                    SELECT c.phone, c.name, c.company_name
                    FROM contacts c
                    WHERE c.phone IN ({fmt})
                      AND (c.is_delete = 0 OR c.is_delete IS NULL)
                    ORDER BY c.id ASC
                    """,
                    phones,
                )
                for row in cur.fetchall() or []:
                    ph = (row.get("phone") or "").strip()
                    cname = (row.get("name") or "").strip()
                    ccomp = (row.get("company_name") or "").strip()
                    if ph and ph not in contact_name_map:
                        contact_name_map[ph] = cname
                        contact_company_map[ph] = ccomp

        # Build sid -> log_id reverse map
        sid_to_lid: Dict[str, int] = {
            (r.get("last_call_sid") or ""): int(r["user_call_log_id"])
            for r in log_rows
            if r.get("last_call_sid")
        }

        # Fetch full conversation text + summary for each call_sid
        conversation_map: Dict[
            str, str
        ] = {}  # { call_sid: "Agent: ... \n Customer: ..." }
        summary_map: Dict[str, str] = {}  # { call_sid: "summary text" }
        if call_sids:
            fmt = ",".join(["%s"] * len(call_sids))
            with conn.cursor(dictionary=True) as cur:
                cur.execute(
                    f"""
                    SELECT call_sid, role, text
                    FROM messages
                    WHERE call_sid IN ({fmt})
                    ORDER BY call_sid, ts ASC, id ASC
                    """,
                    call_sids,
                )
                for msg in cur.fetchall() or []:
                    sid_key = (msg.get("call_sid") or "").strip()
                    role = (msg.get("role") or "").strip().lower()
                    text = (msg.get("text") or "").strip()
                    if not sid_key or not text:
                        continue
                    if role == "ai_summary":
                        # Keep the last summary for each call
                        summary_map[sid_key] = text
                    elif role == "human":
                        prev = conversation_map.get(sid_key, "")
                        conversation_map[sid_key] = (
                            prev + "\nCustomer: " + text
                        ).strip()
                    elif role == "ai":
                        prev = conversation_map.get(sid_key, "")
                        conversation_map[sid_key] = (prev + "\nAgent: " + text).strip()

        # Build final result rows
        result = []
        for r in log_rows:
            lid = int(r["user_call_log_id"])
            sid = r.get("last_call_sid") or ""
            phone = r.get("phone") or ""

            # call_answered = Yes only when the customer actually spoke (human messages exist).
            # Using last_call_status alone is unreliable because many rows are marked
            # call_status=1 via bulk-fix or retry logic with non-'completed' last_call_status.
            # call_answered = Yes when the call was picked up and any human/ai
            # message exists — including bot-only calls (customer silent).
            # Same rule as the connected-email trigger (see
            # finalize_followup_from_exotel_status: business_success OR
            # bot_only_answered), so report counts and emails line up.
            call_answered = "Yes" if duration_map.get(sid) is not None else "No"

            # Use message-based duration (accurate); None if no messages exist
            call_duration = duration_map.get(sid)

            # Assigned user = taskOwner from sfdc_task_create response_body.
            # Shown whenever Salesforce really created a task for this call. It used
            # to be hidden unless a user_call_followup_requests row also existed, but
            # a ticket can be created without one (the DeepSeek verdict builds an
            # in-memory fallback row that is never saved), so real tickets showed a
            # blank "Assigned user".
            assigned_user = assigned_user_map.get(sid, "")
            # A created ticket IS a call to action, saved action row or not.
            has_action_for_this = has_action.get(lid, False) or (
                sid in ticket_created_sids
            )

            # Recording URL — check S3/CloudFront first (primary storage),
            # then fall back to local static/recordings/{sid}/ directory.
            recording_url = ""
            try:
                import os

                from services.s3_service import S3Uploader

                uploader = S3Uploader()

                if uploader.enabled and uploader.cdn_base and sid:
                    # Exotel recordings are saved with the extension detected from
                    # the source URL (_choose_ext_from_url in exotel_service.py).
                    # Most recordings are .mp3 (Exotel default), but some may be .wav.
                    # Try .mp3 first (most common), then .wav as fallback.
                    recording_url = uploader.url_for_call_file(
                        sid, "exotel_recording.mp3"
                    )

                if not recording_url:
                    # Fallback: local static/recordings/{sid}/ directory
                    rec_base = os.getenv("RECORDINGS_DIR", "static/recordings").strip()
                    sid_dir = os.path.join(rec_base, sid)
                    if sid and os.path.isdir(sid_dir):
                        files = sorted(
                            [
                                f
                                for f in os.listdir(sid_dir)
                                if f.lower().endswith((".wav", ".mp3"))
                            ],
                            reverse=True,
                        )
                        if files:
                            recording_url = (
                                f"/{rec_base.replace(chr(92), '/')}/{sid}/{files[0]}"
                            )
            except Exception:
                pass

            result.append(
                {
                    "user_call_log_id": lid,
                    "phone": phone,
                    "customer_name": contact_name_map.get(phone, ""),
                    "company_name": contact_company_map.get(phone, ""),
                    "call_answered": call_answered,
                    "call_duration": call_duration,
                    "answers": q_responses.get(lid, {}),
                    "has_action_request": has_action_for_this,
                    "assigned_user": assigned_user,
                    "recording_url": recording_url,
                    "call_sid": sid,
                    "completed_at": r.get("completed_at"),
                    "call_status": (r.get("last_call_status") or "").strip(),
                    "call_number_type": int(r.get("call_number_type") or 0),
                    "full_conversation": conversation_map.get(sid, ""),
                    "summary": summary_map.get(sid, ""),
                }
            )

        return result

    except Exception as e:
        print("[DB] Error in fetch_followup_report_rows:", e)
        return []

    finally:
        try:
            conn.close()
        except Exception:
            pass


def update_tomorrow_scheduled_user_call_logs(
    new_schedule_dt: Optional[datetime] = None,
) -> int:
    """
    Finds all records in `user_call_logs` whose `schedule_call_date` is scheduled for tomorrow (date component)
    and updates their `schedule_call_date` to today's date regardless of the time component.

    Returns the number of affected rows.
    """
    if not DB_ENABLED:
        print("[DB] update_tomorrow_scheduled_user_call_logs skipped: DB_ENABLED=False")
        return 0

    conn = _get_conn()
    if conn is None:
        print("[DB] update_tomorrow_scheduled_user_call_logs: DB connection failed")
        return 0

    now_ist = datetime.now(IST)
    tomorrow_date_ist = (now_ist.date() + timedelta(days=1)).strftime("%Y-%m-%d")
    tomorrow_date_utc = (datetime.utcnow().date() + timedelta(days=1)).strftime(
        "%Y-%m-%d"
    )

    try:
        with conn.cursor() as cur:
            if new_schedule_dt is not None:
                cur.execute(
                    """
                    UPDATE user_call_logs
                    SET schedule_call_date = %s,
                        updated_at = NOW(6)
                    WHERE call_status=0 AND (DATE(schedule_call_date) = %s
                       OR DATE(schedule_call_date) = %s
                       OR DATE(schedule_call_date) = DATE_ADD(CURRENT_DATE(), INTERVAL 1 DAY))
                    """,
                    (new_schedule_dt, tomorrow_date_ist, tomorrow_date_utc),
                )
            else:
                cur.execute(
                    """
                    UPDATE user_call_logs
                    SET schedule_call_date = DATE_SUB(schedule_call_date, INTERVAL 1 DAY),
                        updated_at = NOW(6)
                    WHERE call_status=0 AND (DATE(schedule_call_date) = %s
                       OR DATE(schedule_call_date) = %s
                       OR DATE(schedule_call_date) = DATE_ADD(CURRENT_DATE(), INTERVAL 1 DAY))
                    """,
                    (tomorrow_date_ist, tomorrow_date_utc),
                )
            affected = cur.rowcount or 0

        conn.commit()
        print(
            f"[DB] Updated {affected} user_call_logs records scheduled for tomorrow ({tomorrow_date_ist}) to today's date."
        )
        return affected

    except Exception as e:
        try:
            conn.rollback()
        except Exception:
            pass
        print("[DB] Error in update_tomorrow_scheduled_user_call_logs:", e)
        return 0

    finally:
        try:
            conn.close()
        except Exception:
            pass


def fetch_contact_name_by_id(contact_id: int) -> str:
    """
    Return the contact's name (used by follow-up calls to confirm identity).
    Returns "" when unavailable; never raises so a lookup failure cannot
    block a follow-up call.
    """
    if not DB_ENABLED or not contact_id:
        return ""
    conn = _get_conn()
    if conn is None:
        return ""
    try:
        with conn.cursor() as cur:
            cur.execute(
                "SELECT name FROM contacts WHERE id = %s LIMIT 1",
                (int(contact_id),),
            )
            row = cur.fetchone()
            return (row[0] or "").strip() if row else ""
    except Exception as e:
        print("[DB] Error in fetch_contact_name_by_id:", e)
        return ""
    finally:
        conn.close()
