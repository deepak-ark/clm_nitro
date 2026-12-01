# routes/contact_routes.py

from datetime import datetime
from typing import Optional, List, Dict, Tuple

import io
import csv
import re
import os
from decimal import Decimal, InvalidOperation

from fastapi import APIRouter, Request, Query, Form, Body, UploadFile, File
from fastapi.responses import HTMLResponse, JSONResponse, RedirectResponse, Response
from fastapi.templating import Jinja2Templates
from starlette import status
from starlette.concurrency import run_in_threadpool

from conversation_store import set_call_custom_greeting
from config import OFFICE_HOURS_END_IST, QUEUE_MAX_ATTEMPTS

from services.db_mysql import (
    DB_ENABLED,
    insert_contact_in_db,
    delete_contact_in_db,
    fetch_contacts_from_db,
    update_contact_in_db,
    contact_exists_with_phone,
    set_contact_active_in_db,
    set_contact_do_not_call,
    has_any_active_call,
    is_office_hours_ist,
    queue_record_call_started,
    _get_conn,
    fetch_messages_for_call_sid,
    fetch_contacts_by_ids,
    fetch_contact_ids_matching,
    contact_exists_any_with_phone,
    update_call_status_in_db,
    update_queue_from_exotel_status,
)

from services.exotel_service import fetch_call_status, start_outbound_call
from services.call_summary_service import schedule_call_summary
from services.queue_service import tick_queue


router = APIRouter()
templates = Jinja2Templates(directory="templates")


# In-memory fallback
_contacts_memory: List[Dict] = []
_next_contact_id: int = 1

AUTO_QUEUE_AFTER_CONTACT_CREATE = (
    os.getenv("AUTO_QUEUE_AFTER_CONTACT_CREATE", "0").strip() == "1"
)


def _now_iso() -> str:
    return datetime.utcnow().isoformat() + "Z"


def _add_contact_in_memory(
    phone: str,
    reference: str,
    company_name: str,
    state: str = "",
    city: str = "",
) -> int:
    global _next_contact_id

    cid = _next_contact_id
    _next_contact_id += 1
    now = _now_iso()

    _contacts_memory.append(
        {
            "id": cid,
            "phone": phone,
            "reference": reference,
            "company_name": company_name,
            "state": state,
            "city": city,
            "is_delete": 0,
            # Project convention:
            # 0 = active
            # 1 = inactive
            "is_active": 0,
            "created_at": now,
            "updated_at": now,
            # queue-like fields
            "call_state": "pending",
            "attempt_count": 0,
            "last_outcome": None,
            "next_attempt_at": None,
        }
    )

    return cid


def _delete_contact_in_memory(contact_id: int):
    for c in _contacts_memory:
        if c.get("id") == contact_id:
            c["is_delete"] = 1
            c["updated_at"] = _now_iso()
            break


def _update_contact_in_memory(
    contact_id: int,
    phone: str,
    reference: str,
    company_name: str,
    state: str = "",
    city: str = "",
):
    for c in _contacts_memory:
        if c.get("id") == contact_id:
            c["phone"] = phone
            c["reference"] = reference
            c["company_name"] = company_name
            c["state"] = state
            c["city"] = city
            c["updated_at"] = _now_iso()
            break


def _set_contact_active_in_memory(contact_id: int, is_active: int):
    for c in _contacts_memory:
        if c.get("id") == contact_id:
            c["is_active"] = 0 if str(is_active) == "0" else 1
            c["updated_at"] = _now_iso()
            break


def _set_contact_dnc_in_memory(contact_id: int, enabled: int):
    enabled_val = 1 if str(enabled) == "1" else 0

    for c in _contacts_memory:
        if c.get("id") == contact_id:
            if enabled_val == 1:
                c["call_state"] = "do_not_call"
            else:
                if (c.get("call_state") or "") == "do_not_call":
                    c["call_state"] = "pending"

            c["updated_at"] = _now_iso()
            break


def _contact_exists_in_memory(phone: str, exclude_id: Optional[int] = None) -> bool:
    phone_lower = (phone or "").lower()

    for c in _contacts_memory:
        if c.get("is_delete", 0) != 0:
            continue

        if (c.get("phone") or "").lower() == phone_lower:
            if exclude_id is not None and c.get("id") == exclude_id:
                continue

            return True

    return False


def _search_contacts_in_memory(
    search: Optional[str],
    state: Optional[str],
    city: Optional[str],
    page: int,
    page_size: int,
) -> Tuple[List[Dict], int]:
    search = (search or "").strip().lower()
    state_f = (state or "").strip().lower()
    city_f = (city or "").strip().lower()

    filtered: List[Dict] = []

    for c in _contacts_memory:
        if c.get("is_delete", 0) != 0:
            continue

        if state_f and state_f not in ((c.get("state") or "").lower()):
            continue

        if city_f and city_f not in ((c.get("city") or "").lower()):
            continue

        if search:
            phone = (c.get("phone") or "").lower()
            ref = (c.get("reference") or "").lower()
            company = (c.get("company_name") or "").lower()
            st = (c.get("state") or "").lower()
            ct = (c.get("city") or "").lower()

            if (
                search not in phone
                and search not in ref
                and search not in company
                and search not in st
                and search not in ct
            ):
                continue

        filtered.append(c)

    filtered.sort(key=lambda x: x.get("created_at") or "", reverse=True)

    total = len(filtered)

    if page < 1:
        page = 1

    start_idx = (page - 1) * page_size
    end_idx = start_idx + page_size

    page_items = filtered[start_idx:end_idx]

    rows: List[Dict] = []

    for c in page_items:
        rows.append(
            {
                "id": c.get("id"),
                "phone": c.get("phone", ""),
                "reference": c.get("reference", ""),
                "company_name": c.get("company_name", ""),
                "state": c.get("state", ""),
                "city": c.get("city", ""),
                "is_active": c.get("is_active", 0),
                "created_at": c.get("created_at"),
                "call_state": c.get("call_state") or "pending",
                "attempt_count": int(c.get("attempt_count") or 0),
                "last_outcome": c.get("last_outcome"),
                "next_attempt_at": c.get("next_attempt_at"),
            }
        )

    return rows, total


# -------------------------------------------------------------------------
# HTML PAGES
# -------------------------------------------------------------------------

@router.get("/contacts", response_class=HTMLResponse)
async def contacts_page(request: Request):
    if not request.session.get("user"):
        return RedirectResponse("/login", status_code=302)

    return templates.TemplateResponse("contacts.html", {"request": request})


@router.get("/contacts/selected", response_class=HTMLResponse)
async def selected_contacts_page(request: Request):
    if not request.session.get("user"):
        return RedirectResponse("/login", status_code=302)

    return templates.TemplateResponse("call_selected.html", {"request": request})


@router.get("/contacts/{contact_id}/history", response_class=HTMLResponse)
async def contact_history_page(request: Request, contact_id: int):
    if not request.session.get("user"):
        return RedirectResponse("/login", status_code=302)

    return templates.TemplateResponse(
        "contact_history.html",
        {
            "request": request,
            "contact_id": contact_id,
        },
    )


# -------------------------------------------------------------------------
# API: LIST / SEARCH
# -------------------------------------------------------------------------

@router.get("/api/contacts", response_class=JSONResponse)
async def api_list_contacts(
    search: Optional[str] = Query(default=None),
    page: int = Query(default=1, ge=1),
):
    page_size = 10

    if DB_ENABLED:
        rows, total = fetch_contacts_from_db(search, page, page_size)
    else:
        rows, total = _search_contacts_in_memory(search, None, None, page, page_size)

    if total <= 0:
        total_pages = 1
    else:
        from math import ceil

        total_pages = max(1, ceil(total / page_size))

    return JSONResponse(
        {
            "rows": rows,
            "page": page,
            "page_size": page_size,
            "total": total,
            "total_pages": total_pages,
            "max_attempts": QUEUE_MAX_ATTEMPTS,
        }
    )


@router.post("/api/contacts/batch_get", response_class=JSONResponse)
async def api_contacts_batch_get(payload: Dict = Body(...)):
    ids = payload.get("ids") or []

    if not isinstance(ids, list):
        return JSONResponse(
            {
                "ok": False,
                "error": "ids must be a list",
            },
            status_code=400,
        )

    if DB_ENABLED:
        rows = fetch_contacts_by_ids(ids)
    else:
        clean = set()

        for x in ids:
            try:
                n = int(x)
                if n > 0:
                    clean.add(n)
            except Exception:
                pass

        rows = []

        for c in _contacts_memory:
            if c.get("is_delete", 0) != 0:
                continue

            if int(c.get("id", 0)) in clean:
                rows.append(
                    {
                        "id": c.get("id"),
                        "phone": c.get("phone", ""),
                        "reference": c.get("reference", ""),
                        "company_name": c.get("company_name", ""),
                        "state": c.get("state", ""),
                        "city": c.get("city", ""),
                        "is_active": c.get("is_active", 0),
                        "call_state": c.get("call_state") or "pending",
                        "attempt_count": int(c.get("attempt_count") or 0),
                        "last_outcome": c.get("last_outcome"),
                        "next_attempt_at": c.get("next_attempt_at"),
                    }
                )

    return JSONResponse(
        {
            "ok": True,
            "rows": rows,
        }
    )


@router.get("/api/contacts/ids", response_class=JSONResponse)
async def api_contacts_ids(search: Optional[str] = Query(default=None)):
    """
    Return ALL matching contact IDs for current search.
    Used for Select-All across pages.
    """
    search = (search or "").strip()

    if DB_ENABLED:
        ids = fetch_contact_ids_matching(search)
    else:
        s = search.lower()
        ids = []

        for c in _contacts_memory:
            if c.get("is_delete", 0) != 0:
                continue

            if not s:
                ids.append(int(c.get("id")))
                continue

            phone = (c.get("phone") or "").lower()
            ref = (c.get("reference") or "").lower()
            company = (c.get("company_name") or "").lower()
            st = (c.get("state") or "").lower()
            ct = (c.get("city") or "").lower()

            if s in phone or s in ref or s in company or s in st or s in ct:
                ids.append(int(c.get("id")))

    return JSONResponse(
        {
            "ok": True,
            "ids": ids,
            "total": len(ids),
        }
    )


# -------------------------------------------------------------------------
# API: CREATE
# -------------------------------------------------------------------------

@router.post("/api/contacts", response_class=JSONResponse)
async def api_create_contact(
    phone: str = Form(...),
    reference: str = Form(""),
    company_name: str = Form(""),
    state: str = Form(""),
    city: str = Form(""),
    email: str = Form(""),
):
    phone = (phone or "").strip()
    reference = (reference or "").strip()
    company_name = (company_name or "").strip()
    state = (state or "").strip()
    city = (city or "").strip()
    email = (email or "").strip()

    if not phone:
        return JSONResponse(
            {
                "ok": False,
                "error": "Phone is required",
            },
            status_code=400,
        )

    if not phone.startswith("+"):
        return JSONResponse(
            {
                "ok": False,
                "error": "Phone must be in E.164 format starting with +",
            },
            status_code=400,
        )

    if DB_ENABLED:
        if contact_exists_with_phone(phone):
            return JSONResponse(
                {
                    "ok": False,
                    "error": "Phone number already exist",
                },
                status_code=400,
            )

        cid = insert_contact_in_db(phone, reference, company_name, state, city, email)

        if not cid:
            return JSONResponse(
                {
                    "ok": False,
                    "error": "Failed to create contact",
                },
                status_code=500,
            )
    else:
        if _contact_exists_in_memory(phone):
            return JSONResponse(
                {
                    "ok": False,
                    "error": "Phone number already exist",
                },
                status_code=400,
            )

        cid = _add_contact_in_memory(phone, reference, company_name, state, city)

    queue_result = None

    # Optional immediate queue tick after adding contact.
    # Default OFF to avoid accidental instant dialing on newly added numbers.
    try:
        if DB_ENABLED and AUTO_QUEUE_AFTER_CONTACT_CREATE:
            queue_result = await run_in_threadpool(tick_queue, 1)
            print(f"[CONTACT CREATE] queue_result={queue_result}")
        else:
            queue_result = {
                "ok": True,
                "count": 0,
                "note": "Immediate queue tick disabled for new contacts.",
            }
    except Exception as e:
        print("[CONTACT CREATE] immediate queue tick failed:", e)
        queue_result = {
            "ok": False,
            "error": str(e),
        }

    return JSONResponse(
        {
            "ok": True,
            "id": cid,
            "phone": phone,
            "reference": reference,
            "company_name": company_name,
            "state": state,
            "city": city,
            "queue_result": queue_result,
        }
    )


# -------------------------------------------------------------------------
# API: UPDATE
# -------------------------------------------------------------------------

@router.put("/api/contacts/{contact_id}", response_class=JSONResponse)
async def api_update_contact(
    contact_id: int,
    phone: str = Form(...),
    reference: str = Form(""),
    company_name: str = Form(""),
    state: str = Form(""),
    city: str = Form(""),
    email: str = Form(""),
):
    phone = (phone or "").strip()
    reference = (reference or "").strip()
    company_name = (company_name or "").strip()
    state = (state or "").strip()
    city = (city or "").strip()
    email = (email or "").strip()

    if not phone:
        return JSONResponse(
            {
                "ok": False,
                "error": "Phone is required",
            },
            status_code=400,
        )

    if not phone.startswith("+"):
        return JSONResponse(
            {
                "ok": False,
                "error": "Phone must be in E.164 format starting with +",
            },
            status_code=400,
        )

    if DB_ENABLED:
        if contact_exists_with_phone(phone, exclude_id=contact_id):
            return JSONResponse(
                {
                    "ok": False,
                    "error": "Phone number already exist",
                },
                status_code=400,
            )

        update_contact_in_db(contact_id, phone, reference, company_name, state, city, email)
    else:
        if _contact_exists_in_memory(phone, exclude_id=contact_id):
            return JSONResponse(
                {
                    "ok": False,
                    "error": "Phone number already exist",
                },
                status_code=400,
            )

        _update_contact_in_memory(contact_id, phone, reference, company_name, state, city)

    return JSONResponse(
        {
            "ok": True,
            "id": contact_id,
            "phone": phone,
            "reference": reference,
            "company_name": company_name,
            "state": state,
            "city": city,
        }
    )


# -------------------------------------------------------------------------
# API: SOFT DELETE
# -------------------------------------------------------------------------

@router.delete("/api/contacts/{contact_id}", response_class=JSONResponse)
async def api_delete_contact(contact_id: int):
    if DB_ENABLED:
        delete_contact_in_db(contact_id)
    else:
        _delete_contact_in_memory(contact_id)

    return JSONResponse(
        {
            "ok": True,
            "id": contact_id,
        }
    )


# -------------------------------------------------------------------------
# API: SET ACTIVE / INACTIVE
# -------------------------------------------------------------------------

@router.post("/api/contacts/{contact_id}/active", response_class=JSONResponse)
async def api_set_contact_active(
    contact_id: int,
    is_active: int = Form(...),
):
    # Project convention:
    # 0 = active
    # 1 = inactive
    is_active_val = 0 if str(is_active) == "0" else 1

    if DB_ENABLED:
        set_contact_active_in_db(contact_id, is_active_val)
    else:
        _set_contact_active_in_memory(contact_id, is_active_val)

    return JSONResponse(
        {
            "ok": True,
            "id": contact_id,
            "is_active": is_active_val,
        }
    )


# -------------------------------------------------------------------------
# API: DO NOT CALL
# -------------------------------------------------------------------------

@router.post("/api/contacts/{contact_id}/do_not_call", response_class=JSONResponse)
async def api_set_do_not_call(
    contact_id: int,
    enabled: int = Form(...),
):
    enabled_val = 1 if str(enabled) == "1" else 0

    if DB_ENABLED:
        set_contact_do_not_call(contact_id, enabled_val)
    else:
        _set_contact_dnc_in_memory(contact_id, enabled_val)

    return JSONResponse(
        {
            "ok": True,
            "id": contact_id,
            "enabled": enabled_val,
        }
    )


# -------------------------------------------------------------------------
# API: MANUAL CALL FROM CONTACTS
# -------------------------------------------------------------------------

@router.post("/api/contacts/{contact_id}/call", response_class=JSONResponse)
async def api_call_contact(contact_id: int):
    """
    Manual call from Contacts UI but tracked like queue:
    - respects is_active, is_delete, do_not_call
    - respects max attempts
    - respects office hours
    - blocks same-day retry if next_attempt_at > now
    - enforces one active call at a time
    """
    if not DB_ENABLED:
        return JSONResponse(
            {
                "ok": False,
                "error": "DB required",
            },
            status_code=400,
        )

    conn = _get_conn()

    if conn is None:
        return JSONResponse(
            {
                "ok": False,
                "error": "DB connection failed",
            },
            status_code=500,
        )

    try:
        with conn.cursor() as cur:
            cur.execute(
                """
                SELECT c.phone, c.is_delete, c.is_active,
                       COALESCE(s.state,'pending') AS state,
                       COALESCE(s.attempt_count,0) AS attempt_count,
                       s.next_attempt_at
                FROM contacts c
                LEFT JOIN contact_call_state s ON s.contact_id = c.id
                WHERE c.id=%s
                LIMIT 1
                """,
                (contact_id,),
            )
            row = cur.fetchone()

        if not row:
            return JSONResponse(
                {
                    "ok": False,
                    "error": "Contact not found",
                },
                status_code=404,
            )

        phone, is_delete, is_active, state, attempt_count, next_attempt_at = row

        if int(is_delete or 0) != 0:
            return JSONResponse(
                {
                    "ok": False,
                    "error": "Contact deleted",
                },
                status_code=400,
            )

        if str(is_active) != "0":
            return JSONResponse(
                {
                    "ok": False,
                    "error": "Contact inactive",
                },
                status_code=400,
            )

        state = (state or "pending").strip()

        if state == "do_not_call":
            return JSONResponse(
                {
                    "ok": False,
                    "error": "Contact is Do-Not-Call",
                },
                status_code=400,
            )

        if state in ("responded", "non_responded"):
            return JSONResponse(
                {
                    "ok": False,
                    "error": f"Contact state is {state}",
                },
                status_code=400,
            )

        if state == "in_progress":
            return JSONResponse(
                {
                    "ok": False,
                    "error": "This contact already has a call in progress.",
                },
                status_code=400,
            )

        if int(attempt_count or 0) >= QUEUE_MAX_ATTEMPTS:
            return JSONResponse(
                {
                    "ok": False,
                    "error": "Max attempts reached",
                },
                status_code=400,
            )

        now_utc = datetime.utcnow()

        if has_any_active_call():
            return JSONResponse(
                {
                    "ok": False,
                    "error": "Another call is currently active. Please wait for it to end.",
                },
                status_code=400,
            )

        if not is_office_hours_ist(now_utc):
            return JSONResponse(
                {
                    "ok": False,
                    "error": f"Outside office hours (09:30–{OFFICE_HOURS_END_IST} IST).",
                },
                status_code=400,
            )

        if next_attempt_at is not None and next_attempt_at > now_utc:
            return JSONResponse(
                {
                    "ok": False,
                    "error": "Already attempted. Next attempt scheduled next business day 09:30 IST.",
                },
                status_code=400,
            )

        sid = start_outbound_call(phone)

        # Record attempt + set in_progress + schedule next business day.
        queue_record_call_started(contact_id, sid, now_utc)

        return JSONResponse(
            {
                "ok": True,
                "id": contact_id,
                "phone": phone,
                "sid": sid,
                "console_url": f"/console/{sid}",
            }
        )

    except Exception as e:
        return JSONResponse(
            {
                "ok": False,
                "error": str(e),
            },
            status_code=500,
        )

    finally:
        try:
            conn.close()
        except Exception:
            pass


# -------------------------------------------------------------------------
# API: CONTACT HISTORY
# -------------------------------------------------------------------------

@router.get("/api/contacts/{contact_id}/history", response_class=JSONResponse)
async def api_contact_history(contact_id: int):
    if not DB_ENABLED:
        return JSONResponse(
            {
                "ok": False,
                "error": "DB required",
            },
            status_code=400,
        )

    conn = _get_conn()

    if conn is None:
        return JSONResponse(
            {
                "ok": False,
                "error": "DB connection failed",
            },
            status_code=500,
        )

    try:
        # 1. Contact info
        with conn.cursor() as cur:
            cur.execute(
                """
                SELECT id, phone, reference, company_name
                FROM contacts
                WHERE id=%s AND is_delete=0
                LIMIT 1
                """,
                (contact_id,),
            )
            c = cur.fetchone()

        if not c:
            return JSONResponse(
                {
                    "ok": False,
                    "error": "Contact not found",
                },
                status_code=404,
            )

        contact = {
            "id": c[0],
            "phone": c[1] or "",
            "reference": c[2] or "",
            "company_name": c[3] or "",
        }

        # 2. Attempts + call details
        with conn.cursor() as cur:
            cur.execute(
                """
                SELECT
                    a.id AS attempt_id,
                    a.call_sid,
                    a.outcome,
                    a.responded,
                    a.answered,
                    a.started_at,
                    a.answered_at,
                    a.ended_at,
                    c.status AS call_status,
                    c.started_at AS call_started_at,
                    c.ended_at AS call_ended_at
                FROM call_attempts a
                LEFT JOIN calls c ON c.call_sid = a.call_sid
                WHERE a.contact_id = %s
                ORDER BY a.started_at ASC, a.id ASC
                """,
                (contact_id,),
            )
            rows = cur.fetchall()

        def iso(dt):
            if not dt:
                return None

            return dt.isoformat() + "Z"

        attempts = []

        for (
            attempt_id,
            call_sid,
            outcome,
            responded,
            answered,
            started_at,
            answered_at,
            ended_at,
            call_status,
            call_started_at,
            call_ended_at,
        ) in rows:
            started = call_started_at or started_at
            ended = call_ended_at or ended_at

            msgs = fetch_messages_for_call_sid(call_sid)

            attempts.append(
                {
                    "attempt_id": attempt_id,
                    "call_sid": call_sid,
                    "outcome": outcome,
                    "call_status": call_status,
                    "answered": int(answered or 0),
                    "responded": int(responded or 0),
                    "started_at": iso(started),
                    "answered_at": iso(answered_at),
                    "ended_at": iso(ended),
                    "messages": msgs or [],
                }
            )

        return JSONResponse(
            {
                "ok": True,
                "contact": contact,
                "attempts": attempts,
            }
        )

    except Exception as e:
        return JSONResponse(
            {
                "ok": False,
                "error": str(e),
            },
            status_code=500,
        )

    finally:
        try:
            conn.close()
        except Exception:
            pass


# -------------------------------------------------------------------------
# API: BULK DIAL
# -------------------------------------------------------------------------

@router.post("/api/bulk_dial/{contact_id}", response_class=JSONResponse)
async def api_bulk_dial_contact(contact_id: int, payload: Dict = Body(default={})):
    """
    Bulk dial only:
    - no queue/attempt rules
    - optional per-call greeting override
    - still enforces one active call globally
    """
    if not DB_ENABLED:
        return JSONResponse(
            {
                "ok": False,
                "error": "DB required",
            },
            status_code=400,
        )

    if has_any_active_call():
        return JSONResponse(
            {
                "ok": False,
                "error": "Another call is currently active. Waiting for it to end.",
            },
            status_code=status.HTTP_409_CONFLICT,
        )

    greeting_text = (payload.get("greeting_text") or "").strip()

    conn = _get_conn()

    if conn is None:
        return JSONResponse(
            {
                "ok": False,
                "error": "DB connection failed",
            },
            status_code=500,
        )

    try:
        with conn.cursor() as cur:
            cur.execute(
                "SELECT phone, is_delete, is_active FROM contacts WHERE id=%s LIMIT 1",
                (contact_id,),
            )
            row = cur.fetchone()

        if not row:
            return JSONResponse(
                {
                    "ok": False,
                    "error": "Contact not found",
                },
                status_code=404,
            )

        phone, is_delete, is_active = row

        if int(is_delete or 0) != 0:
            return JSONResponse(
                {
                    "ok": False,
                    "error": "Contact deleted",
                },
                status_code=400,
            )

        if str(is_active) != "0":
            return JSONResponse(
                {
                    "ok": False,
                    "error": "Contact inactive",
                },
                status_code=400,
            )

        sid = start_outbound_call(phone)

        if greeting_text:
            set_call_custom_greeting(sid, greeting_text)

        return JSONResponse(
            {
                "ok": True,
                "id": contact_id,
                "phone": phone,
                "sid": sid,
                "console_url": f"/console/{sid}",
            }
        )

    except Exception as e:
        return JSONResponse(
            {
                "ok": False,
                "error": str(e),
            },
            status_code=500,
        )

    finally:
        try:
            conn.close()
        except Exception:
            pass


@router.get("/api/bulk_dial/active", response_class=JSONResponse)
async def api_bulk_dial_active():
    """
    Returns whether ANY call is active right now.
    Used by bulk autodial loop to wait between calls.
    """
    if not DB_ENABLED:
        return JSONResponse(
            {
                "ok": True,
                "any_active": False,
                "active_calls": [],
            }
        )

    conn = _get_conn()

    if conn is None:
        return JSONResponse(
            {
                "ok": True,
                "any_active": False,
                "active_calls": [],
            }
        )

    active_rows = []

    try:
        with conn.cursor() as cur:
            cur.execute(
                """
                SELECT call_sid, phone, status, started_at
                FROM calls
                WHERE status IN ('initiated','queued','ringing','answered','in-progress','in_progress')
                  AND started_at >= (NOW(6) - INTERVAL 4 HOUR)
                ORDER BY started_at DESC
                LIMIT 5
                """
            )

            for call_sid, phone, st, started_at in cur.fetchall():
                active_rows.append(
                    {
                        "sid": call_sid,
                        "phone": phone,
                        "status": st,
                        "started_at": started_at.isoformat() + "Z" if started_at else None,
                    }
                )

    except Exception as e:
        print(f"[BULK ACTIVE] failed: {e}")
        active_rows = []

    finally:
        try:
            conn.close()
        except Exception:
            pass

    return JSONResponse(
        {
            "ok": True,
            "any_active": len(active_rows) > 0,
            "active_calls": active_rows,
        }
    )


# -------------------------------------------------------------------------
# API: CALL STATUS
# -------------------------------------------------------------------------

@router.get("/api/calls/status", response_class=JSONResponse)
async def api_call_status(call_sid: str = Query(...)):
    """
    Returns current status for a call_sid.

    First checks DB. If DB status is still active, it verifies live status from Exotel
    and repairs DB/queue state if Exotel says the call has ended.
    """
    if not DB_ENABLED:
        return JSONResponse(
            {
                "ok": False,
                "error": "DB required",
            },
            status_code=400,
        )

    conn = _get_conn()

    if conn is None:
        return JSONResponse(
            {
                "ok": False,
                "error": "DB connection failed",
            },
            status_code=500,
        )

    try:
        with conn.cursor() as cur:
            cur.execute(
                "SELECT status FROM calls WHERE call_sid=%s LIMIT 1",
                (call_sid,),
            )
            row = cur.fetchone()

        if not row:
            return JSONResponse(
                {
                    "ok": False,
                    "error": "Call not found",
                },
                status_code=404,
            )

        db_status = (row[0] or "").strip().lower()

        active_statuses = {
            "initiated",
            "queued",
            "ringing",
            "answered",
            "in-progress",
            "in_progress",
        }

        final_statuses = {
            "completed",
            "busy",
            "failed",
            "no-answer",
            "no_answer",
            "canceled",
            "cancelled",
        }

        status_value = db_status
        source = "db"

        if db_status in active_statuses:
            try:
                live_status = (fetch_call_status(call_sid) or "").strip().lower()

                if live_status:
                    mapped = {
                        "in-progress": "answered",
                        "in_progress": "answered",
                        "answered": "answered",
                        "queued": "initiated",
                        "created": "initiated",
                        "ringing": "initiated",
                    }.get(live_status, live_status)

                    status_value = live_status
                    source = "exotel"

                    if live_status in final_statuses:
                        try:
                            update_call_status_in_db(call_sid, live_status)
                        except Exception as e:
                            print(f"[CALL STATUS] DB repair failed for {call_sid}: {e}")

                        try:
                            update_queue_from_exotel_status(call_sid, mapped)
                        except Exception as e:
                            print(f"[CALL STATUS] queue repair failed for {call_sid}: {e}")

                        try:
                            schedule_call_summary(call_sid, outcome_hint=mapped)
                        except Exception as e:
                            print(f"[CALL STATUS] summary schedule failed for {call_sid}: {e}")

            except Exception as e:
                print(f"[CALL STATUS] Exotel fetch failed for {call_sid}: {e}")

        return JSONResponse(
            {
                "ok": True,
                "call_sid": call_sid,
                "status": status_value,
                "db_status": db_status,
                "source": source,
            }
        )

    except Exception as e:
        return JSONResponse(
            {
                "ok": False,
                "error": str(e),
            },
            status_code=500,
        )

    finally:
        try:
            conn.close()
        except Exception:
            pass


# -------------------------------------------------------------------------
# API: BULK UPLOAD
# -------------------------------------------------------------------------

_DEFAULT_COUNTRY_CODE = os.getenv("DEFAULT_COUNTRY_CODE", "+91").strip()
_PHONE_RE = re.compile(r"^\+\d{8,15}$")


def _normalize_phone_to_e164(raw_phone: str) -> Tuple[Optional[str], Optional[str]]:
    """
    Normalizes common CSV/Excel phone formats into E.164:
    - digits only: 919876543210 -> +919876543210
    - 10-digit local: 9876543210 -> +919876543210 if DEFAULT_COUNTRY_CODE=+91
    - scientific notation: 9.19E+11 -> +919000000000
    - strips spaces, hyphens, brackets, tabs, etc.

    Returns:
        (normalized_phone, error_message)
    """
    s = ("" if raw_phone is None else str(raw_phone)).strip()

    if not s:
        return None, "Missing phone"

    sci = re.fullmatch(r"[0-9]+(\.[0-9]+)?[eE][+\-]?[0-9]+", s)

    if sci:
        try:
            s = str(int(Decimal(s)))
        except (InvalidOperation, ValueError):
            return None, f"Invalid phone format: {s}"

    if re.fullmatch(r"\d+\.0", s):
        s = s.split(".", 1)[0]

    s = s.replace(" ", "").replace("-", "").replace("(", "").replace(")", "")
    s = s.replace("\t", "").replace("\r", "").replace("\n", "")

    if s.startswith("00"):
        s = "+" + s[2:]

    if s.startswith("+"):
        s = "+" + re.sub(r"\D", "", s[1:])
    else:
        s = re.sub(r"\D", "", s)

    if not s:
        return None, "Missing phone"

    if not s.startswith("+"):
        if (
            len(s) == 10
            and _DEFAULT_COUNTRY_CODE.startswith("+")
            and _DEFAULT_COUNTRY_CODE[1:].isdigit()
        ):
            s = _DEFAULT_COUNTRY_CODE + s
        else:
            s = "+" + s

    if not _PHONE_RE.match(s):
        return None, "Invalid phone. Must be E.164 (+digits only, 8-15 digits)."

    return s, None


@router.get("/api/contacts/bulk_template")
async def api_contacts_bulk_template():
    """
    Downloads a dummy CSV with headers and sample rows.
    Keep phone column as TEXT in Excel to avoid scientific notation.
    """
    out = io.StringIO()
    w = csv.writer(out)

    w.writerow(["phone", "reference", "company_name", "state", "city", "email"])
    w.writerow(["+919876543210", "ref_001", "ABC Company", "Maharashtra", "Mumbai", "abc@example.com"])
    w.writerow(["+918888777766", "ref_002", "XYZ Company", "Gujarat", "Ahmedabad", "xyz@company.in"])

    csv_content = out.getvalue()
    headers = {
        "Content-Disposition": 'attachment; filename="contacts_bulk_template.csv"'
    }

    return Response(
        content=csv_content,
        media_type="text/csv",
        headers=headers,
    )


@router.post("/api/contacts/bulk_upload", response_class=JSONResponse)
async def api_contacts_bulk_upload(file: UploadFile = File(...)):
    """
    Upload CSV and insert contacts in bulk.
    - normalizes phone to E.164
    - supports Excel scientific notation
    - skips duplicate phone numbers in DB, including soft-deleted records
    """
    if not file:
        return JSONResponse(
            {
                "ok": False,
                "error": "CSV file is required",
            },
            status_code=400,
        )

    raw = await file.read()

    if not raw:
        return JSONResponse(
            {
                "ok": False,
                "error": "Empty CSV file",
            },
            status_code=400,
        )

    try:
        csv_text = raw.decode("utf-8-sig")
    except Exception:
        csv_text = raw.decode("utf-8", errors="replace")

    reader = csv.DictReader(io.StringIO(csv_text))

    if not reader.fieldnames:
        return JSONResponse(
            {
                "ok": False,
                "error": "CSV header row missing",
            },
            status_code=400,
        )

    header_map = {
        h.strip().lower(): h
        for h in reader.fieldnames
        if h and h.strip()
    }

    if "phone" not in header_map:
        return JSONResponse(
            {
                "ok": False,
                "error": "CSV must contain a 'phone' column",
            },
            status_code=400,
        )

    def get(row, key: str) -> str:
        src = header_map.get(key)
        return (row.get(src) if src else "") or ""

    inserted = 0
    skipped_existing = 0
    invalid = 0
    errors = []
    seen_in_file = set()

    row_no = 1

    for row in reader:
        row_no += 1

        raw_phone = get(row, "phone")
        phone, phone_err = _normalize_phone_to_e164(raw_phone)

        reference = get(row, "reference").strip()
        company_name = get(row, "company_name").strip()
        state = get(row, "state").strip()
        city = get(row, "city").strip()
        email = get(row, "email").strip()

        if phone_err:
            invalid += 1
            errors.append(
                {
                    "row": row_no,
                    "phone": str(raw_phone).strip(),
                    "error": phone_err,
                }
            )
            continue

        if phone in seen_in_file:
            skipped_existing += 1
            continue

        seen_in_file.add(phone)

        if DB_ENABLED:
            if contact_exists_any_with_phone(phone):
                skipped_existing += 1
                continue

            new_id = insert_contact_in_db(phone, reference, company_name, state, city, email)

            if new_id:
                inserted += 1
            else:
                invalid += 1
                errors.append(
                    {
                        "row": row_no,
                        "phone": phone,
                        "error": "DB insert failed",
                    }
                )

        else:
            if _contact_exists_in_memory(phone):
                skipped_existing += 1
                continue

            _add_contact_in_memory(phone, reference, company_name, state, city)
            inserted += 1

    return JSONResponse(
        {
            "ok": True,
            "inserted": inserted,
            "skipped_existing": skipped_existing,
            "invalid": invalid,
            "errors": errors[:50],
        }
    )