# routes/contact_upsert_api.py
from __future__ import annotations

from datetime import datetime, date
from typing import Any, Dict, Optional, Tuple

from fastapi import APIRouter, Body
from fastapi.responses import JSONResponse

# from services.db_mysql import DB_ENABLED, _get_conn
from services.db_mysql import DB_ENABLED, _get_conn, create_followup_lifecycle_for_contact

router = APIRouter()


def _normalize_phone(phone: str) -> str:
    return (phone or "").strip()


def _is_e164(phone: str) -> bool:
    # Minimal E.164 check: starts with + and then 8-15 digits
    if not phone or not phone.startswith("+"):
        return False
    digits = phone[1:]
    return digits.isdigit() and 8 <= len(digits) <= 15


def _pick(payload: Dict[str, Any], *keys: str) -> Tuple[bool, Any]:
    """
    Returns (present, value). 'present' means the key existed in payload (even if value is None).
    """
    for k in keys:
        if k in payload:
            return True, payload.get(k)
    return False, None


def _parse_date(val: Any) -> Optional[date]:
    if val is None or val == "":
        return None
    if isinstance(val, date) and not isinstance(val, datetime):
        return val
    if isinstance(val, datetime):
        return val.date()
    if isinstance(val, str):
        try:
            return date.fromisoformat(val.strip())  # YYYY-MM-DD
        except Exception:
            return None
    return None


def _as_int01(val: Any, default: int) -> int:
    if val is None:
        return int(default)
    try:
        if isinstance(val, bool):
            return 1 if val else 0
        iv = int(str(val).strip())
        return 1 if iv != 0 else 0
    except Exception:
        return int(default)


def _phone_exists_any(conn, phone: str, exclude_id: Optional[int] = None) -> bool:
    """True if ANY row exists with given phone (including soft-deleted)."""
    with conn.cursor() as cur:
        if exclude_id is None:
            cur.execute("SELECT id FROM contacts WHERE phone = %s LIMIT 1", (phone,))
        else:
            cur.execute(
                "SELECT id FROM contacts WHERE phone = %s AND id <> %s LIMIT 1",
                (phone, exclude_id),
            )
        return cur.fetchone() is not None


def _fetch_contact_row(conn, contact_id: int) -> Optional[Dict[str, Any]]:
    with conn.cursor(dictionary=True) as cur:
        cur.execute(
            """
            SELECT
                id,
                phone,
                name,
                reference,
                company_name,
                state,
                city,
                contact,
                alternate_contact,
                company_id,
                tech_team_id,
                date,
                is_delete,
                is_active,
                created_at,
                updated_at
            FROM contacts
            WHERE id = %s
            """,
            (contact_id,),
        )
        return cur.fetchone()


def _fetch_contact_by_company_id(conn, company_id: str) -> Optional[Dict[str, Any]]:
    with conn.cursor(dictionary=True) as cur:
        cur.execute(
            """
            SELECT
                id,
                phone,
                name,
                reference,
                company_name,
                state,
                city,
                contact,
                alternate_contact,
                company_id,
                tech_team_id,
                date,
                is_delete,
                is_active,
                created_at,
                updated_at
            FROM contacts
            WHERE company_id = %s
            LIMIT 1
            """,
            (company_id,),
        )
        return cur.fetchone()


def _serialize_row(row: Dict[str, Any]) -> Dict[str, Any]:
    if not row:
        return row
    if row.get("date") is not None:
        try:
            row["date"] = row["date"].isoformat()
        except Exception:
            pass
    for k in ("created_at", "updated_at"):
        if row.get(k) is not None:
            try:
                row[k] = row[k].isoformat(sep=" ")
            except Exception:
                pass
    return row


@router.post("/api/contacts/upsert", response_class=JSONResponse)
async def upsert_contact(payload: Dict[str, Any] = Body(...)):
    """
    JSON upsert for contacts.

    ✅ NEW RULE:
      - If `company_id` is present and non-empty:
          - If a row exists with that company_id => UPDATE that row
          - Else => INSERT a new row
      - If `company_id` missing/empty => fallback to legacy id-based behavior

    Flags:
      - is_delete: 0 = not deleted, 1 = deleted
      - is_active: 0 = active,     1 = inactive
    """
    if not DB_ENABLED:
        return JSONResponse({"ok": False, "error": "DB is not enabled on this server"}, status_code=503)

    # Identify record by company_id first
    company_id_present, raw_company_id = _pick(payload, "company_id", "companyId")
    company_id_key = (str(raw_company_id).strip() if raw_company_id is not None else "")
    use_company_id_key = company_id_present and company_id_key != ""

    # Legacy id (fallback)
    id_present, raw_id = _pick(payload, "id", "contact_id")
    legacy_id = 0
    if id_present and raw_id not in (None, "", 0, "0"):
        try:
            legacy_id = int(raw_id)
        except Exception:
            return JSONResponse({"ok": False, "error": "Invalid id"}, status_code=400)

    # Canonical fields + accepted aliases
    phone_present, phone = _pick(payload, "phone", "mobile", "phone_number")
    name_present, name = _pick(payload, "name", "full_name", "contact_name")
    ref_present, reference = _pick(payload, "reference", "ref")
    comp_present, company_name = _pick(payload, "company_name", "companyName")
    state_present, state = _pick(payload, "state")
    city_present, city = _pick(payload, "city")
    contact_present, contact = _pick(payload, "contact")
    alt_present, alternate_contact = _pick(payload, "alternate_contact", "alternateContact")
    email_present, email_val = _pick(payload, "email", "email_address")
    # company_id already parsed above (raw_company_id)
    tech_team_id_present, tech_team_id = _pick(payload, "tech_team_id", "techTeamId")
    date_present, raw_date = _pick(payload, "date")
    is_delete_present, is_delete = _pick(payload, "is_delete", "isDelete")
    is_active_present, is_active = _pick(payload, "is_active", "isActive")

    phone = _normalize_phone(str(phone) if phone is not None else "")
    if not phone:
        return JSONResponse({"ok": False, "error": "phone is required"}, status_code=400)
    if not _is_e164(phone):
        return JSONResponse({"ok": False, "error": "phone must be in E.164 format starting with +"}, status_code=400)

    dt = _parse_date(raw_date) if date_present else None
    is_delete_val = _as_int01(is_delete, default=0) if is_delete_present else 0
    is_active_val = _as_int01(is_active, default=0) if is_active_present else 0
    now = datetime.utcnow()

    conn = _get_conn()
    if conn is None:
        return JSONResponse({"ok": False, "error": "DB connection unavailable"}, status_code=503)

    try:
        # Decide insert vs update
        target_row = None
        target_id: Optional[int] = None
        action: str

        if use_company_id_key:
            target_row = _fetch_contact_by_company_id(conn, company_id_key)
            if target_row:
                target_id = int(target_row["id"])
                action = "update"
            else:
                action = "insert"
        else:
            # Fallback legacy id logic
            if legacy_id > 0:
                target_id = legacy_id
                action = "update"
            else:
                action = "insert"

        if action == "insert":
            # If company_id is present and already exists, treat as update (extra safety)
            if use_company_id_key:
                existing = _fetch_contact_by_company_id(conn, company_id_key)
                if existing:
                    target_id = int(existing["id"])
                    action = "update"
                    target_row = existing

        # For uniqueness checks on update, exclude the target row id
        exclude_id = target_id if (action == "update" and target_id) else None

        if _phone_exists_any(conn, phone, exclude_id=exclude_id):
            return JSONResponse({"ok": False, "error": "phone already exists for another contact"}, status_code=409)

        if action == "insert":
            with conn.cursor() as cur:
                cur.execute(
                    """
                    INSERT INTO contacts
                        (phone, name, reference, company_name, state, city, email,
                         contact, alternate_contact, company_id, tech_team_id, date,
                         is_delete, is_active, created_at, updated_at)
                    VALUES
                        (%s, %s, %s, %s, %s, %s, %s,
                         %s, %s, %s, %s, %s,
                         %s, %s, %s, %s)
                    """,
                    (
                        phone,
                        (str(name).strip() if name_present and name is not None else None),
                        (str(reference).strip() if ref_present and reference is not None else ""),
                        (str(company_name).strip() if comp_present and company_name is not None else ""),
                        (str(state).strip() if state_present and state is not None else ""),
                        (str(city).strip() if city_present and city is not None else ""),
                        (str(email_val).strip() if email_present and email_val is not None else ""),
                        (str(contact).strip() if contact_present and contact is not None else None),
                        (str(alternate_contact).strip() if alt_present and alternate_contact is not None else None),
                        (company_id_key if use_company_id_key else (str(raw_company_id).strip() if raw_company_id is not None else None)),
                        (str(tech_team_id).strip() if tech_team_id_present and tech_team_id is not None else None),
                        dt,
                        is_delete_val,
                        is_active_val,
                        now,
                        now,
                    ),
                )
                new_id = cur.lastrowid or 0

            try:
                conn.commit()
            except Exception:
                pass
            if new_id:
                try:
                    create_followup_lifecycle_for_contact(int(new_id))
                except Exception as e:
                    print(f"[FOLLOWUP] lifecycle create failed for contact {new_id}: {e}")

            row = _fetch_contact_row(conn, int(new_id)) if new_id else None
            row = _serialize_row(row) if row else row
            return JSONResponse({"ok": True, "action": "insert", "contact": row}, status_code=201)

        # ---- UPDATE ----
        # target_id may be known from company_id lookup OR legacy id fallback.
        if not target_id:
            return JSONResponse({"ok": False, "error": "contact not found for update"}, status_code=404)

        sets = []
        params = []

        # phone always updated (required)
        sets.append("phone = %s")
        params.append(phone)

        # update only if present (even if value is None)
        if name_present:
            sets.append("name = %s")
            params.append(None if name is None else str(name).strip())

        if ref_present:
            sets.append("reference = %s")
            params.append("" if reference is None else str(reference).strip())

        if comp_present:
            sets.append("company_name = %s")
            params.append("" if company_name is None else str(company_name).strip())

        if state_present:
            sets.append("state = %s")
            params.append("" if state is None else str(state).strip())

        if city_present:
            sets.append("city = %s")
            params.append("" if city is None else str(city).strip())

        if contact_present:
            sets.append("contact = %s")
            params.append(None if contact is None else str(contact).strip())

        if alt_present:
            sets.append("alternate_contact = %s")
            params.append(None if alternate_contact is None else str(alternate_contact).strip())

        if email_present:
            sets.append("email = %s")
            params.append("" if email_val is None else str(email_val).strip())

        # company_id can also be updated (usually same as key)
        if company_id_present:
            sets.append("company_id = %s")
            params.append(None if raw_company_id is None else str(raw_company_id).strip())

        if tech_team_id_present:
            sets.append("tech_team_id = %s")
            params.append(None if tech_team_id is None else str(tech_team_id).strip())

        if date_present:
            sets.append("date = %s")
            params.append(_parse_date(raw_date))

        if is_delete_present:
            sets.append("is_delete = %s")
            params.append(is_delete_val)

        if is_active_present:
            sets.append("is_active = %s")
            params.append(is_active_val)

        sets.append("updated_at = %s")
        params.append(now)

        params.append(target_id)

        with conn.cursor() as cur:
            cur.execute(
                f"UPDATE contacts SET {', '.join(sets)} WHERE id = %s",
                tuple(params),
            )
            if cur.rowcount == 0:
                return JSONResponse({"ok": False, "error": "contact not found"}, status_code=404)

        try:
            conn.commit()
        except Exception:
            pass

        row = _fetch_contact_row(conn, int(target_id))
        row = _serialize_row(row) if row else row
        return JSONResponse({"ok": True, "action": "update", "contact": row}, status_code=200)

    except Exception as e:
        return JSONResponse({"ok": False, "error": f"server error: {e}"}, status_code=500)
    finally:
        try:
            conn.close()
        except Exception:
            pass
