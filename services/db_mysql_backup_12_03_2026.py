# services/db_mysql.py
from __future__ import annotations
import json

from datetime import datetime, timedelta, timezone
from typing import Optional, List, Dict, Tuple

from config import (
    MYSQL_HOST,
    MYSQL_PORT,
    MYSQL_USER,
    MYSQL_PASSWORD,
    MYSQL_DB,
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


# ------------- WRITE HELPERS (CALLS / MESSAGES) -------------


def save_call_to_db(call_sid: str, phone: str, status: str, started_at_iso: str):
    """
    Insert or update a call row in `calls` table.
    Tries to write `direction='outbound'` if the column exists.
    """
    if not DB_ENABLED or not call_sid:
        return
    conn = _get_conn()
    if conn is None:
        return
    try:
        started_at = _parse_ts(started_at_iso)
        with conn.cursor() as cur:
            # Prefer schema with direction
            try:
                cur.execute(
                    """
                    INSERT INTO calls (call_sid, phone, direction, status, started_at)
                    VALUES (%s, %s, 'outbound', %s, %s)
                    ON DUPLICATE KEY UPDATE
                        phone = VALUES(phone),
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
        conn.close()


def update_call_status_in_db(call_sid: str, status: str):
    """
    Update call status; for completed/terminal states also set ended_at.
    """
    if not DB_ENABLED or not call_sid:
        return
    conn = _get_conn()
    if conn is None:
        return
    try:
        ended_statuses = {"completed", "busy", "failed", "no-answer", "canceled"}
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
                    "UPDATE calls SET status = %s WHERE call_sid = %s",
                    (status, call_sid),
                )
        conn.commit()
    except Exception as e:
        print("[DB] Error in update_call_status_in_db:", e)
    finally:
        conn.close()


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
        conn.commit()
    except Exception as e:
        print("[DB] Error in insert_message_in_db:", e)
    finally:
        conn.close()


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
                SELECT call_sid, phone, status, started_at
                FROM calls
                ORDER BY started_at DESC
                LIMIT %s
                """,
                (limit,),
            )
            for call_sid, phone, status, started_at in cur.fetchall():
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
        conn.close()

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
    rows -> { sid, phone, status, started_at, ended_at }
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
                SELECT call_sid, phone, status, started_at, ended_at
                FROM calls
                WHERE {where_sql}
                ORDER BY started_at DESC
                LIMIT %s OFFSET %s
                """,
                params + [page_size, offset],
            )

            for call_sid, phone, status, started_at, ended_at in cur.fetchall():
                rows.append(
                    {
                        "sid": call_sid,
                        "phone": phone,
                        "status": status,
                        "started_at": started_at.isoformat() + "Z"
                        if isinstance(started_at, datetime)
                        else None,
                        "ended_at": ended_at.isoformat() + "Z"
                        if isinstance(ended_at, datetime)
                        else None,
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
    phone: str, reference: str, company_name: str, state: str = "", city: str = ""
) -> int:
    """
    Insert a contact row; returns its ID.
    New contacts:
      is_delete = 0 (not deleted)
      is_active = 0 (active)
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
                    INSERT INTO contacts (phone, reference, company_name, state, city, is_delete, is_active, created_at, updated_at)
                    VALUES (%s, %s, %s, %s, %s, 0, 0, %s, %s)
                    """,
                    (phone, reference, company_name, state, city, now, now),
                )
            else:
                cur.execute(
                    """
                    INSERT INTO contacts (phone, reference, company_name, is_delete, is_active, created_at, updated_at)
                    VALUES (%s, %s, %s, 0, 0, %s, %s)
                    """,
                    (phone, reference, company_name, now, now),
                )
            new_id = cur.lastrowid or 0
        conn.commit()
    except Exception as e:
        print("[DB] Error in insert_contact_in_db:", e)
    finally:
        conn.close()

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
):
    """
    Update phone, reference and company_name for a contact row by ID.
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
                        updated_at = %s
                    WHERE id = %s
                    """,
                    (phone, reference, company_name, state, city, now, contact_id),
                )
            else:
                cur.execute(
                    """
                    UPDATE contacts
                    SET phone = %s,
                        reference = %s,
                        company_name = %s,
                        updated_at = %s
                    WHERE id = %s
                    """,
                    (phone, reference, company_name, now, contact_id),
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
            if has_sc:
                where.append(
                    "(c.phone LIKE %s OR c.reference LIKE %s OR c.company_name LIKE %s OR c.state LIKE %s OR c.city LIKE %s)"
                )
            else:
                where.append(
                    "(c.phone LIKE %s OR c.reference LIKE %s OR c.company_name LIKE %s)"
                )
            like = f"%{search}%"
            params.extend([like, like, like] + ([like, like] if has_sc else []))

        # Dedicated filters (only if columns exist)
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
                        c.id, c.phone, c.reference, c.company_name, c.state, c.city, c.is_active, c.created_at,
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
            else:
                cur.execute(
                    f"""
                    SELECT
                        c.id, c.phone, c.reference, c.company_name, c.is_active, c.created_at,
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

            if has_sc:
                for (
                    cid,
                    phone,
                    reference,
                    company_name,
                    c_state,
                    c_city,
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
                            "is_active": 0 if str(is_active) == "0" else 1,
                            "created_at": created_at.isoformat() + "Z"
                            if isinstance(created_at, datetime)
                            else None,
                            "call_state": call_state,
                            "attempt_count": int(attempt_count or 0),
                            "last_outcome": last_outcome,
                            "next_attempt_at": next_attempt_at.isoformat() + "Z"
                            if isinstance(next_attempt_at, datetime)
                            else None,
                        }
                    )
            else:
                for (
                    cid,
                    phone,
                    reference,
                    company_name,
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
                            "is_active": 0 if str(is_active) == "0" else 1,
                            "created_at": created_at.isoformat() + "Z"
                            if isinstance(created_at, datetime)
                            else None,
                            "call_state": call_state,
                            "attempt_count": int(attempt_count or 0),
                            "last_outcome": last_outcome,
                            "next_attempt_at": next_attempt_at.isoformat() + "Z"
                            if isinstance(next_attempt_at, datetime)
                            else None,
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
                    "SELECT id FROM users WHERE username=%s LIMIT 1", (username,)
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
                        "created_at": created_at.isoformat() + "Z"
                        if isinstance(created_at, datetime)
                        else None,
                    }
                )
    except Exception as e:
        print("[DB] Error in list_users:", e)
    finally:
        conn.close()

    return rows, total


# ---------------- QUEUE / ATTEMPTS HELPERS ----------------

IST = timezone(timedelta(hours=5, minutes=30))

TERMINAL_STATUSES = {"completed", "busy", "failed", "no-answer", "canceled"}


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
    Office hours: 09:30 <= time < 18:00 IST
    """
    if from_utc is None:
        from_utc = _now_utc()
    dt_ist = from_utc.replace(tzinfo=timezone.utc).astimezone(IST)
    t = dt_ist.time()
    start = dt_ist.replace(hour=9, minute=30, second=0, microsecond=0).time()
    end = dt_ist.replace(hour=18, minute=0, second=0, microsecond=0).time()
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
        with conn.cursor() as cur:
            cur.execute(
                """
                SELECT COUNT(*)
                FROM calls
                WHERE status IN ('initiated','queued','ringing','answered','in-progress')
                  AND started_at >= (NOW(6) - INTERVAL 4 HOUR)
                """
            )
            return (cur.fetchone()[0] or 0) > 0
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
                LEFT JOIN contact_call_state s ON s.contact_id = c.id
                WHERE c.is_delete = 0
                  AND c.is_active = 0
                  AND COALESCE(s.state,'pending') IN ('pending','retry')
                  AND COALESCE(s.attempt_count,0) < %s
                  AND (s.next_attempt_at IS NULL OR s.next_attempt_at <= %s)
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
                "contact_id": cid,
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
            cur.execute(
                """
                INSERT INTO contact_call_state
                  (contact_id, state, last_outcome, attempt_count, last_attempt_at, next_attempt_at, last_call_sid, responded)
                VALUES
                  (%s, 'in_progress', NULL, 1, %s, %s, %s, 0)
                ON DUPLICATE KEY UPDATE
                  state = 'in_progress',
                  last_outcome = NULL,
                  attempt_count = attempt_count + 1,
                  last_attempt_at = VALUES(last_attempt_at),
                  next_attempt_at = VALUES(next_attempt_at),
                  last_call_sid = VALUES(last_call_sid),
                  responded = 0
                """,
                (contact_id, now_utc, next_utc, call_sid),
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
                "UPDATE call_attempts SET responded=1 WHERE call_sid=%s", (call_sid,)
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
        conn.rollback()
        print("[DB] Error in mark_attempt_responded:", e)
    finally:
        conn.close()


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
    Update attempt outcome + contact_call_state based on Twilio status callback.
    Fixes mysql-connector 'Transaction already in progress' by not calling
    start_transaction while a read transaction is open.
    """
    if not DB_ENABLED or not call_sid or not call_status:
        return

    call_status = (call_status or "").strip().lower()
    now_utc = _now_utc()

    conn = _get_conn()
    if conn is None:
        return

    def _begin_tx():
        # If anything implicitly opened a transaction, close it first
        try:
            if getattr(conn, "in_transaction", False):
                conn.commit()
        except Exception:
            pass
        try:
            conn.start_transaction()
        except Exception:
            # last resort: rollback and retry
            try:
                conn.rollback()
            except Exception:
                pass
            try:
                conn.start_transaction()
            except Exception:
                pass

    try:
        # Check if tracked
        # with conn.cursor(buffered=True) as cur:
        #     cur.execute(
        #         "SELECT contact_id, responded, answered FROM call_attempts WHERE call_sid=%s LIMIT 1",
        #         (call_sid,),
        #     )
        #     row = cur.fetchone()

        # if not row:
        #     return  # not a tracked contact call

        # contact_id, responded, answered = row
        # responded = int(responded or 0)
        # answered = int(answered or 0)
        with conn.cursor(buffered=True) as cur:
                cur.execute(
                    "SELECT contact_id, responded, answered FROM call_attempts WHERE call_sid=%s LIMIT 1",
                    (call_sid,),
                )
                row = cur.fetchone()

        if not row:
                # Recovery path: if the attempt row is missing or not visible yet,
                # try the state row keyed by last_call_sid so queue state can still move.
                with conn.cursor(buffered=True) as cur:
                    cur.execute(
                        """
                        SELECT contact_id, COALESCE(responded,0)
                        FROM contact_call_state
                        WHERE last_call_sid=%s
                        LIMIT 1
                        """,
                        (call_sid,),
                    )
                    srow = cur.fetchone()
                if not srow:
                    return  # not a tracked contact call
                contact_id, responded = srow
                responded = int(responded or 0)
                answered = 1 if call_status in ("answered", "in-progress", "completed") else 0
        else:
                contact_id, responded, answered = row
                responded = int(responded or 0)
                answered = int(answered or 0)

        responded = int(responded or 0)
        answered = int(answered or 0)

        # Treat answered + in-progress as answered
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
            conn.commit()
            return

        # non-terminal statuses -> ignore
        if call_status not in TERMINAL_STATUSES:
            return

        _begin_tx()

        # Fetch attempt_count
        with conn.cursor(buffered=True) as cur:
            cur.execute(
                """
                SELECT a.contact_id, a.responded, a.answered,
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
            conn.rollback()
            return

        contact_id, responded, answered, attempt_count = arow
        responded = int(responded or 0)
        answered = int(answered or 0)
        attempt_count = int(attempt_count or 0)

        # Determine final outcome/state
        outcome = call_status
        if call_status == "completed" and responded == 0 and answered == 1:
            outcome = "answered_no_response"
        if responded == 1:
            outcome = "responded"

        # Update attempt row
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
        else:
            if attempt_count >= QUEUE_MAX_ATTEMPTS:
                new_state = "non_responded"
                next_attempt_at = None
            else:
                new_state = "retry"
                next_attempt_at = next_business_day_930_ist_utc(now_utc)

        # Update contact_call_state
        with conn.cursor(buffered=True) as cur:
            cur.execute(
                """
                INSERT INTO contact_call_state (contact_id, state, last_outcome, attempt_count, last_call_sid, next_attempt_at, responded)
                VALUES (%s, %s, %s, 0, %s, %s, %s)
                ON DUPLICATE KEY UPDATE
                    state=%s,
                    last_outcome=%s,
                    last_call_sid=%s,
                    next_attempt_at=%s,
                    responded=%s
                """,
                (
                    contact_id,
                    new_state,
                    outcome,
                    call_sid,
                    next_attempt_at,
                    1 if outcome == "responded" else 0,
                    new_state,
                    outcome,
                    call_sid,
                    next_attempt_at,
                    1 if outcome == "responded" else 0,
                ),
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

            if current_state in ("responded", "non_responded"):
                pass
            else:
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
        conn.rollback()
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
                "SELECT id, phone FROM calls WHERE call_sid=%s LIMIT 1", (call_sid,)
            )
            row = cur.fetchone()
            if not row:
                return False
            call_id, phone = row[0], row[1]

            # If a row already exists (works even without UNIQUE(call_sid)), update it
            cur.execute(
                "SELECT id FROM demo_leads WHERE call_sid=%s LIMIT 1", (call_sid,)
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
                "SELECT id FROM demo_leads WHERE call_sid=%s LIMIT 1", (call_sid,)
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

    # sanitize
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
        # detect optional columns (state/city) safely
        has_sc = False
        try:
            with conn.cursor() as cur:
                cur.execute("SHOW COLUMNS FROM contacts LIKE 'state'")
                has_state = cur.fetchone() is not None
                cur.execute("SHOW COLUMNS FROM contacts LIKE 'city'")
                has_city = cur.fetchone() is not None
                has_sc = bool(has_state and has_city)
        except Exception:
            has_sc = False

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
                            "next_attempt_at": next_attempt_at.isoformat() + "Z"
                            if isinstance(next_attempt_at, datetime)
                            else None,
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
                            "next_attempt_at": next_attempt_at.isoformat() + "Z"
                            if isinstance(next_attempt_at, datetime)
                            else None,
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
        # detect optional columns state/city
        has_sc = False
        try:
            with conn.cursor() as cur:
                cur.execute("SHOW COLUMNS FROM contacts LIKE 'state'")
                has_state = cur.fetchone() is not None
                cur.execute("SHOW COLUMNS FROM contacts LIKE 'city'")
                has_city = cur.fetchone() is not None
                has_sc = bool(has_state and has_city)
        except Exception:
            has_sc = False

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
