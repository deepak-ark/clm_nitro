import json
import math
import re
from fastapi import APIRouter, Request, Query, Form, Body, Depends
from fastapi.responses import HTMLResponse, JSONResponse
from fastapi.templating import Jinja2Templates
from typing import Optional, Dict, Any
from datetime import datetime, date as date_type


from services.auth_service import require_superadmin, hash_password, require_sf_api_key
from services.db_mysql import (
    username_exists,
    insert_user,
    list_users,
    DB_ENABLED,
    _get_conn,
    create_followup_lifecycle_for_contact,
    schedule_single_followup_stage_for_contact,
)

router = APIRouter()
templates = Jinja2Templates(directory="templates")


@router.get("/users", response_class=HTMLResponse)
async def users_page(request: Request):
    require_superadmin(request)
    return templates.TemplateResponse("users.html", {"request": request})


@router.get("/api/users", response_class=JSONResponse)
async def api_list_users(
    request: Request,
    search: Optional[str] = Query(default=None),
    page: int = Query(default=1, ge=1),
):

    require_superadmin(request)
    page_size = 10
    rows, total = list_users(search, page, page_size)
    total_pages = max(1, math.ceil(total / page_size)) if total > 0 else 1
    return JSONResponse(
        {
            "rows": rows,
            "page": page,
            "page_size": page_size,
            "total": total,
            "total_pages": total_pages,
        }
    )


@router.post("/api/users", response_class=JSONResponse)
async def api_create_user(
    request: Request,
    username: str = Form(...),
    password: str = Form(...),
    role: str = Form("user"),
):
    require_superadmin(request)

    username = (username or "").strip()
    password = password or ""
    role = (role or "user").strip()

    if not username:
        return JSONResponse(
            {"ok": False, "error": "Username is required"}, status_code=400
        )
        return JSONResponse(
            {"ok": False, "error": "Username is required"}, status_code=400
        )
    if not password:
        return JSONResponse(
            {"ok": False, "error": "Password is required"}, status_code=400
        )
        return JSONResponse(
            {"ok": False, "error": "Password is required"}, status_code=400
        )
    if role not in ("user", "superadmin"):
        role = "user"

    if username_exists(username):
        return JSONResponse(
            {"ok": False, "error": "Username already exists"}, status_code=400
        )
        return JSONResponse(
            {"ok": False, "error": "Username already exists"}, status_code=400
        )

    uid = insert_user(username, hash_password(password), role=role, is_active=1)
    if not uid:
        return JSONResponse(
            {"ok": False, "error": "Failed to create user"}, status_code=500
        )
        return JSONResponse(
            {"ok": False, "error": "Failed to create user"}, status_code=500
        )

    return JSONResponse({"ok": True, "id": uid, "username": username, "role": role})


# def _normalize_salesforce_phone(phone: str) -> str:
#     phone = str(phone or "").strip()
#     if not phone:
#         return ""
#     if phone.startswith("+"):
#         return phone
#     digits = "".join(ch for ch in phone if ch.isdigit())
#     if len(digits) == 10:
#         return "+91" + digits
#     if len(digits) > 10 and not digits.startswith("91"):
#         return "+" + digits
#     if len(digits) >= 12 and digits.startswith("91"):
#         return "+" + digits
#     return phone


def _normalize_salesforce_phone(phone: str) -> str:
    raw = str(phone or "").strip()
    if not raw:
        return ""

    digits = re.sub(r"\D", "", raw)

    # Already has India country code
    if digits.startswith("91") and len(digits) >= 12:
        return "+" + digits

    # Landline/mobile with leading 0, e.g. 02240108148
    if digits.startswith("0") and len(digits) >= 11:
        return "+91" + digits[1:]

    # Mobile or slash case like 86559 46646/47.
    # Take the first valid 10-digit Indian mobile.
    if len(digits) >= 10 and digits[0] in "6789":
        return "+91" + digits[:10]

    # Plain 10-digit landline-like number
    if len(digits) == 10:
        return "+91" + digits

    return ""


def _parse_salesforce_date(raw_val: Any):
    if raw_val in (None, ""):
        return None

    s = str(raw_val).strip()
    if not s:
        return None

    # Try full datetime first
    try:
        return datetime.fromisoformat(s.replace("Z", "+00:00")).date()
    except Exception:
        pass

    # Try common "YYYY-MM-DD HH:MM:SS"
    try:
        return datetime.strptime(s, "%Y-%m-%d %H:%M:%S").date()
    except Exception:
        pass

    # Try plain date
    try:
        return date_type.fromisoformat(s)
    except Exception:
        pass

    return None


def _normalize_clm_days(raw_val: Any) -> Optional[int]:
    s = str(raw_val or "").strip().lower()
    if not s:
        return None

    s = s.replace("days", "").replace("day", "").strip()

    try:
        stage = int(s)
    except Exception:
        return None

    if stage in (7, 45, 90, 180):
        return stage
    return None


def _sf_active_to_db_is_active(raw_val: Any) -> int:
    """
    Salesforce sends:
      1 = active
      0 = inactive

    Project DB uses:
      0 = active
      1 = inactive
    """
    try:
        sf_val = int(str(raw_val).strip())
    except Exception:
        sf_val = 1
    return 0 if sf_val == 1 else 1


def _log_contact_json_response(response_body: Dict[str, Any]) -> None:
    """
    Save the /api/salesforce/contacts response summary into contact_json_logs.
    Logging failures must never break the API response.
    """
    conn = _get_conn()
    if conn is None:
        return

    try:
        response_text = json.dumps(response_body, default=str)
        with conn.cursor() as cur:
            cur.execute(
                "INSERT INTO contact_json_logs (response) VALUES (%s)",
                (response_text,),
            )
        conn.commit()
    except Exception as e:
        print(f"[SF_CONTACTS] Failed to save response log: {e}")
        try:
            conn.rollback()
        except Exception:
            pass
    finally:
        try:
            conn.close()
        except Exception:
            pass


@router.post("/api/salesforce/contacts", response_class=JSONResponse)
async def salesforce_create_contact(
    payload: Dict[str, Any] = Body(...), _: None = Depends(require_sf_api_key)
):
    """
    Salesforce contact upsert + single-stage follow-up scheduler.

    Behavior:
    - accepts either a single object OR {"records": [ ... ]}
    - does NOT auto-create full 7/45/90/180 lifecycle
    - uses clm_days to schedule exactly one follow-up stage
    - if phone already exists in contacts, updates that row instead of inserting again
    - supports multiple records in one API hit
    - prevents duplicate phone + clm_days within the same payload
    """
    if not DB_ENABLED:
        return JSONResponse(
            {"success": False, "error": "DB is not enabled"},
            status_code=503,
        )

    records = payload.get("records")
    if isinstance(records, list):
        items = records
    else:
        items = [payload]

    if not items:
        return JSONResponse(
            {"success": False, "error": "No records provided"},
            status_code=400,
        )

    results = []
    success_count = 0
    duplicate_count = 0
    missing_contact_count = 0
    denormalized_count = 0
    success_messages = []
    seen_payload_keys = set()

    for idx, record in enumerate(items, start=1):

        def _get(key: str, default: Any = None) -> Any:
            v = record.get(key, record.get(key.replace("_", "")))
            return v if v is not None else default

        contact_num = str(_get("contact", "") or "").strip()
        opportunity_id = str(_get("opportunityId", "") or "").strip() or None
        if not contact_num:
            missing_contact_count += 1
            results.append(
                {
                    "index": idx,
                    "success": False,
                    "opportunityId": opportunity_id,
                    "error": "contact is required",
                }
            )
            continue

        phone = _normalize_salesforce_phone(contact_num)
        if not phone:
            denormalized_count += 1
            results.append(
                {
                    "index": idx,
                    "success": False,
                    "opportunityId": opportunity_id,
                    "error": "Unable to normalize phone number",
                }
            )
            continue

        call_number_type = _normalize_clm_days(_get("clm_days"))
        if call_number_type is None:
            results.append(
                {
                    "index": idx,
                    "phone": phone,
                    "success": False,
                    "error": "Invalid clm_days. Allowed values: 7 Days, 45 Days, 90 Days, 180 Days",
                }
            )
            continue

        # Prevent duplicate scheduling inside the same payload
        payload_key = (phone, call_number_type)
        if payload_key in seen_payload_keys:
            duplicate_count += 1
            results.append(
                {
                    "index": idx,
                    "phone": phone,
                    "call_number_type": call_number_type,
                    "success": False,
                    "opportunityId": opportunity_id,
                    "error": "Duplicate phone + clm_days in same payload",
                }
            )
            continue
        seen_payload_keys.add(payload_key)

        now = datetime.utcnow()
        name = str(_get("name", "") or "").strip() or None
        company_name = str(_get("company_name", "") or "").strip() or ""
        state = str(_get("state", "") or "").strip() or ""
        city = str(_get("city", "") or "").strip() or ""
        email = str(_get("email", "") or "").strip() or ""
        alternate_contact = str(_get("alternate_contact", "") or "").strip() or None
        company_id = str(_get("company_id", "") or "").strip() or None
        tech_team_id = str(_get("tech_team_id", "") or "").strip() or None
        opportunity_id = str(_get("opportunityId", "") or "").strip() or None
        sf_contact_id = str(_get("contactId", "") or "").strip() or None
        is_delete = int(_get("is_delete", 0) or 0)

        # Salesforce: 1 = active, 0 = inactive
        # Project DB: 0 = active, 1 = inactive
        is_active = _sf_active_to_db_is_active(_get("is_active", 1))

        date_val = _parse_salesforce_date(_get("date"))

        conn = _get_conn()
        if conn is None:
            results.append(
                {
                    "index": idx,
                    "phone": phone,
                    "success": False,
                    "error": "DB connection unavailable",
                }
            )
            continue

        try:
            contact_id = 0
            action = ""

            with conn.cursor(dictionary=True) as cur:
                cur.execute(
                    """
                    SELECT id
                    FROM contacts
                    WHERE phone = %s
                    ORDER BY id ASC
                    LIMIT 1
                    """,
                    (phone,),
                )
                existing = cur.fetchone()

            if existing:
                contact_id = int(existing["id"])
                action = "updated"

                with conn.cursor() as cur:
                    cur.execute(
                        """
                        UPDATE contacts
                        SET name=%s,
                            reference=%s,
                            company_name=%s,
                            state=%s,
                            city=%s,
                            email=%s,
                            contact=%s,
                            alternate_contact=%s,
                            company_id=%s,
                            tech_team_id=%s,
                            opportunityId=%s,
                            contactId=%s,
                            date=%s,
                            is_delete=%s,
                            is_active=%s,
                            legacy_queue_enabled=%s,
                            updated_at=%s
                        WHERE id=%s
                        """,
                        (
                            name,
                            company_id or "",
                            company_name,
                            state,
                            city,
                            email,
                            contact_num,
                            alternate_contact,
                            company_id,
                            tech_team_id,
                            opportunity_id,
                            sf_contact_id,
                            date_val,
                            is_delete,
                            is_active,
                            0,  # always disable legacy queue for this Salesforce flow
                            now,
                            contact_id,
                        ),
                    )
            else:
                action = "created"

                with conn.cursor() as cur:
                    cur.execute(
                        """
                        INSERT INTO contacts
                            (
                                phone, name, reference, company_name, state, city, email,
                                contact, alternate_contact, company_id, tech_team_id,
                                opportunityId, contactId, date,
                                is_delete, is_active, legacy_queue_enabled,
                                created_at, updated_at
                            )
                        VALUES
                            (
                                %s, %s, %s, %s, %s, %s, %s,
                                %s, %s, %s, %s,
                                %s, %s, %s,
                                %s, %s, %s,
                                %s, %s
                            )
                        """,
                        (
                            phone,
                            name,
                            company_id or "",
                            company_name,
                            state,
                            city,
                            email,
                            contact_num,
                            alternate_contact,
                            company_id,
                            tech_team_id,
                            opportunity_id,
                            sf_contact_id,
                            date_val,
                            is_delete,
                            is_active,
                            0,  # always disable legacy queue for this Salesforce flow
                            now,
                            now,
                        ),
                    )
                    contact_id = int(cur.lastrowid or 0)

            conn.commit()

        except Exception as e:
            try:
                conn.rollback()
            except Exception:
                pass

            results.append(
                {
                    "index": idx,
                    "phone": phone,
                    "success": False,
                    "error": str(e),
                }
            )
            continue
        finally:
            try:
                conn.close()
            except Exception:
                pass

        if not contact_id:
            results.append(
                {
                    "index": idx,
                    "phone": phone,
                    "success": False,
                    "error": "Failed to create/update contact",
                }
            )
            continue

        followup_res = schedule_single_followup_stage_for_contact(
            contact_id=contact_id,
            call_number_type=call_number_type,
            schedule_from_utc=datetime.utcnow(),
        )

        if not followup_res.get("ok"):
            results.append(
                {
                    "index": idx,
                    "phone": phone,
                    "opportunityId": opportunity_id,
                    "contact_id": contact_id,
                    "action": action,
                    "success": False,
                    "error": followup_res.get("error") or "Follow-up scheduling failed",
                }
            )
            continue

        success_count += 1
        success_message = (
            f"Contact {phone} {action} successfully and follow-up scheduled "
            f"for {call_number_type} Days on {followup_res.get('schedule_call_date')}"
        )
        success_messages.append(success_message)
        results.append(
            {
                "index": idx,
                "success": True,
                "action": action,
                "phone": phone,
                "opportunityId": opportunity_id,
                "contact_id": contact_id,
                "call_number_type": call_number_type,
                "user_call_log_id": followup_res.get("user_call_log_id"),
                "log_id": followup_res.get("log_id"),
                "schedule_call_date": followup_res.get("schedule_call_date"),
                "message": success_message,
            }
        )

    summary = {
        "success": success_count > 0,
        "processed": len(items),
        "successful": success_count,
        "failed": len(items) - success_count,
        "duplicate": duplicate_count,
        "missing_contact": missing_contact_count,
        "denormalized": denormalized_count,
    }
    _log_contact_json_response(summary)

    return JSONResponse(
        {
            **summary,
            "messages": success_messages,
            "results": results,
        },
        status_code=200 if success_count > 0 else 400,
    )
