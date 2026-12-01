# # conversation_store.py
# from collections import defaultdict
# import json
# from datetime import datetime, date
# from typing import Optional
# import json

# from config import (
#     SALESFORCE_DEFAULT_COMPANY_ID,
#     SALESFORCE_DEFAULT_COMPANY_NAME,
#     SALESFORCE_DEFAULT_TECH_TEAM_ID,
#     SALESFORCE_DEFAULT_TYPE,
#     SALESFORCE_DEFAULT_TARGET_TYPE,
# )
# from services.db_mysql import (
#     save_call_to_db,
#     update_call_status_in_db,
#     insert_message_in_db,
#     fetch_contact_sfdc_by_phone,
#     fetch_remote_access_connect_by_call_sid,
#     insert_sfdc_task_create_log,
#     fetch_contact_sfdc_by_phone,
#     fetch_remote_access_connect_by_call_sid,
#     insert_sfdc_task_create_log,
# )
# from services.salesforce_api import create_salesforce_task
# from services.salesforce_api import create_salesforce_task

# # transcripts per call (in-memory)
# conversations = defaultdict(list)

# # call registry & index (in-memory)
# calls_meta = {}  # { call_sid: {phone, started_at, status} }
# calls_meta = {}  # { call_sid: {phone, started_at, status} }
# phone_to_sids = defaultdict(list)  # { phone: [sid, ...] }

# # --- Bulk-dial only: per-call custom greeting (NOT global) ---
# # Maps call_sid -> custom greeting text for this one call.
# # Set when bulk dial starts, consumed when media stream starts.
# call_custom_greetings = {}  # { call_sid: "custom greeting text" }


# def set_call_custom_greeting(call_sid: str, text: str):
#     if not call_sid:
#         return
#     t = (text or "").strip()
#     if not t:
#         # empty means default; remove if exists
#         call_custom_greetings.pop(call_sid, None)
#         return
#     call_custom_greetings[call_sid] = t


# def pop_call_custom_greeting(call_sid: str):
#     if not call_sid:
#         return None
#     return call_custom_greetings.pop(call_sid, None)


# def utcnow():
#     return datetime.utcnow().isoformat() + "Z"


# def add_msg(call_sid: str, role: str, text: str, ts: Optional[str] = None):
#     """
#     Append a message to a call transcript (in-memory + MySQL).
#     ts can be provided to control ordering if needed.
#     """
#     if not call_sid:
#         call_sid = "unknown"

#     ts = ts or utcnow()
#     msg = {"role": role, "text": text, "ts": ts}
#     conversations[call_sid].append(msg)

#     try:
#         insert_message_in_db(call_sid, role, text, ts)
#     except Exception as e:
#         print("[DB] insert_message_in_db failed:", e)


# def register_call(call_sid: str, phone: str, status: str = "initiated"):
#     """
#     Register/track a call so it shows up on the dashboard
#     (in-memory + MySQL).
#     """
#     if not call_sid:
#         return

#     ts = utcnow()
#     calls_meta[call_sid] = {
#         "phone": phone or "",
#         "started_at": ts,
#         "status": status,
#     }
#     if phone:
#         phone_to_sids[phone].append(call_sid)

#     # Persist to DB
#     try:
#         save_call_to_db(call_sid, phone or "", status, ts)
#     except Exception as e:
#         print("[DB] save_call_to_db failed:", e)


# def _build_salesforce_snippet_fallback(call_sid: str) -> str:
#     """Fallback snippet from in-memory conversation when no remote_access/connect record."""
#     msgs = conversations.get(call_sid, [])
#     user_texts = [
#         m["text"]
#         for m in msgs
#         if m.get("role") == "user" and (m.get("text") or "").strip()
#     ]
#     if not user_texts:
#         return (
#             "Can you give me the remote access? / i want to connect with support person"
#         )
#     return " / ".join(user_texts[:5])


# def _build_salesforce_payload(call_sid: str, phone: str) -> Optional[dict]:
#     """
#     Build Salesforce task payload: company_id, company_name, tech_team_id from contacts (by phone);
#     type, target_type, snippet from remote_access_requests + connect_requests (by call_sid, LEFT JOIN connect).
#     """
#     contact = fetch_contact_sfdc_by_phone(phone)
#     # print(contact)
#     if contact:
#         company_id = contact.get("company_id") or SALESFORCE_DEFAULT_COMPANY_ID
#         company_name = contact.get("company_name") or SALESFORCE_DEFAULT_COMPANY_NAME
#         tech_team_id = contact.get("tech_team_id") or SALESFORCE_DEFAULT_TECH_TEAM_ID
#         opportunityId = contact.get("opportunityId") or ""
#         contactId = contact.get("contactId") or ""
#     else:
#         company_id = SALESFORCE_DEFAULT_COMPANY_ID
#         company_name = SALESFORCE_DEFAULT_COMPANY_NAME
#         tech_team_id = SALESFORCE_DEFAULT_TECH_TEAM_ID

#     request_data = fetch_remote_access_connect_by_call_sid(call_sid)
#     type_val = request_data.get("type") or SALESFORCE_DEFAULT_TYPE
#     target_type = request_data.get("target_type") or SALESFORCE_DEFAULT_TARGET_TYPE
#     snippet = (request_data.get("snippet") or "").strip()
#     if not snippet:
#         snippet = _build_salesforce_snippet_fallback(call_sid)

#     # return {
#     #     "opportunityId":opportunityId,
#     #     "contactId":contactId,
#     #     "name": snippet,
#     #     "company_name": company_name,
#     #     "state": state,
#     #     "city": city,
#     #     "contact": phone,
#     #     "alternate_contact": alternate_contact,
#     #     "company_id": company_id,
#     #     "tech_team_id": tech_team_id,
#     #     "date": date.today().isoformat(),
#     #     "Executive_Name":name,
#     #     "is_delete": is_delete,
#     #     "is_active": is_active
#     # }

#     return {
#         "company_id": company_id,
#         "phone": phone,
#         "type": type_val,
#         "target_type": target_type,
#         "company_name": company_name,
#         "tech_team_id": tech_team_id,
#         "snippet": snippet,
#         "opportunityId": opportunityId,
#         "contactId": contactId,
#     }


# def _build_salesforce_snippet_fallback(call_sid: str) -> str:
#     """Fallback snippet from in-memory conversation when no remote_access/connect record."""
#     msgs = conversations.get(call_sid, [])
#     user_texts = [
#         m["text"]
#         for m in msgs
#         if m.get("role") == "user" and (m.get("text") or "").strip()
#     ]
#     if not user_texts:
#         return (
#             "Can you give me the remote access? / i want to connect with support person"
#         )
#     return " / ".join(user_texts[:5])


# def _build_salesforce_payload(call_sid: str, phone: str) -> Optional[dict]:
#     """
#     Build Salesforce task payload: company_id, company_name, tech_team_id from contacts (by phone);
#     type, target_type, snippet from remote_access_requests + connect_requests (by call_sid, LEFT JOIN connect).
#     """
#     contact = fetch_contact_sfdc_by_phone(phone)
#     # print(contact)
#     if contact:
#         company_id = contact.get("company_id") or SALESFORCE_DEFAULT_COMPANY_ID
#         company_name = contact.get("company_name") or SALESFORCE_DEFAULT_COMPANY_NAME
#         tech_team_id = contact.get("tech_team_id") or SALESFORCE_DEFAULT_TECH_TEAM_ID
#         opportunityId = contact.get("opportunityId") or ""
#         contactId = contact.get("contactId") or ""
#     else:
#         company_id = SALESFORCE_DEFAULT_COMPANY_ID
#         company_name = SALESFORCE_DEFAULT_COMPANY_NAME
#         tech_team_id = SALESFORCE_DEFAULT_TECH_TEAM_ID

#     request_data = fetch_remote_access_connect_by_call_sid(call_sid)
#     type_val = request_data.get("type") or SALESFORCE_DEFAULT_TYPE
#     target_type = request_data.get("target_type") or SALESFORCE_DEFAULT_TARGET_TYPE
#     snippet = (request_data.get("snippet") or "").strip()
#     if not snippet:
#         snippet = _build_salesforce_snippet_fallback(call_sid)

#     # return {
#     #     "opportunityId":opportunityId,
#     #     "contactId":contactId,
#     #     "name": snippet,
#     #     "company_name": company_name,
#     #     "state": state,
#     #     "city": city,
#     #     "contact": phone,
#     #     "alternate_contact": alternate_contact,
#     #     "company_id": company_id,
#     #     "tech_team_id": tech_team_id,
#     #     "date": date.today().isoformat(),
#     #     "Executive_Name":name,
#     #     "is_delete": is_delete,
#     #     "is_active": is_active
#     # }
#     return {
#         "company_id": company_id,
#         "phone": phone,
#         "type": type_val,
#         "target_type": target_type,
#         "company_name": company_name,
#         "tech_team_id": tech_team_id,
#         "snippet": snippet,
#         "opportunityId": opportunityId,
#         "contactId": contactId,
#     }


# def set_status(call_sid: str, status: str):
#     """
#     Update a call's status (initiated / ringing / answered / completed).
#     In-memory + MySQL. On status 'completed', sends task payload to Salesforce and logs to sfdc_task_create.
#     """
#     if call_sid in calls_meta:
#         calls_meta[call_sid]["status"] = status

#     try:
#         update_call_status_in_db(call_sid, status)
#     except Exception as e:
#         print("[DB] update_call_status_in_db failed:", e)
#     if status == "completed" and call_sid in calls_meta:
#         meta = calls_meta[call_sid]
#         phone = (meta.get("phone") or "").strip()
#         if phone:
#             payload = _build_salesforce_payload(call_sid, phone)
#             # print("=====================>", call_sid, payload)
#             # return
#             if payload:
#                 try:
#                     result = create_salesforce_task(payload)
#                     payload_json = json.dumps(payload, ensure_ascii=False)
#                     insert_sfdc_task_create_log(
#                         call_sid=call_sid,
#                         phone=phone,
#                         request_payload_json=payload_json,
#                         success=result["success"],
#                         response_status_code=result.get("response_status_code"),
#                         response_body=result.get("response_body"),
#                         error_message=result.get("error_message"),
#                     )
#                 except Exception as e:
#                     print("[Salesforce] set_status task creation failed:", e)
#                     try:
#                         insert_sfdc_task_create_log(
#                             call_sid=call_sid,
#                             phone=phone,
#                             request_payload_json=json.dumps(
#                                 payload, ensure_ascii=False
#                             ),
#                             success=False,
#                             error_message=str(e),
#                         )
#                     except Exception as log_e:
#                         print("[DB] insert_sfdc_task_create_log failed:", log_e)
# conversation_store.py
import asyncio
from collections import defaultdict
from concurrent.futures import ThreadPoolExecutor
import json
import re
from datetime import datetime
from typing import Optional

from config import (
    SALESFORCE_DEFAULT_COMPANY_ID,
    SALESFORCE_DEFAULT_COMPANY_NAME,
    SALESFORCE_DEFAULT_TECH_TEAM_ID,
    SALESFORCE_DEFAULT_TYPE,
    SALESFORCE_DEFAULT_TARGET_TYPE,
    EXOTEL_CALLER_ID,
)
from services.db_mysql import (
    save_call_to_db,
    update_call_status_in_db,
    insert_message_in_db,
    fetch_contact_sfdc_by_phone,
    fetch_remote_access_connect_by_call_sid,
    fetch_call_number_type_by_call_sid,
    insert_sfdc_task_create_log,
    save_custom_call_to_db,
    update_custom_call_status_in_db,
    insert_custom_message_in_db,
    is_custom_call_sid,
)
from services.salesforce_api import create_salesforce_task

# transcripts per call (in-memory)
conversations = defaultdict(list)

# call registry & index (in-memory)
calls_meta = {}  # { call_sid: {phone, started_at, status} }
phone_to_sids = defaultdict(list)  # { phone: [sid, ...] }

# --- Bulk-dial only: per-call custom greeting (NOT global) ---
# Maps call_sid -> custom greeting text for this one call.
# Set when bulk dial starts, consumed when media stream starts.
call_custom_greetings = {}  # { call_sid: "custom greeting text" }
call_runtime_contexts = {}  # { call_sid: {instructions, greeting_text, ...} }

custom_call_sids = set()  # SIDs started through POST /api/custom-call


def mark_custom_call_sid(call_sid: str):
    if call_sid:
        custom_call_sids.add(call_sid)


def is_custom_call_sid_in_memory(call_sid: str) -> bool:
    return bool(call_sid and call_sid in custom_call_sids)


def set_call_custom_greeting(call_sid: str, text: str):
    if not call_sid:
        return
    t = (text or "").strip()
    if not t:
        # empty means default; remove if exists
        call_custom_greetings.pop(call_sid, None)
        return
    call_custom_greetings[call_sid] = t


def pop_call_custom_greeting(call_sid: str):
    if not call_sid:
        return None
    return call_custom_greetings.pop(call_sid, None)


def set_call_runtime_context(call_sid: str, context: Optional[dict]):
    if not call_sid:
        return
    if not context:
        call_runtime_contexts.pop(call_sid, None)
        return
    ctx = dict(context)
    call_runtime_contexts[call_sid] = ctx

    if (
        ctx.get("source_type") == "custom_call_api"
        or ctx.get("kind") == "custom_manual"
    ):
        mark_custom_call_sid(call_sid)


def pop_call_runtime_context(call_sid: str) -> Optional[dict]:
    if not call_sid:
        return None
    return call_runtime_contexts.pop(call_sid, None)


def utcnow():
    return datetime.utcnow().isoformat() + "Z"


# Blocking MySQL calls made while a call is live (saving transcript lines,
# marking attempts as responded) used to run inside the asyncio event loop,
# right before the bot's reply was requested. Every one is a network round
# trip, so each caller turn paid for them in reply delay, and the loop that
# forwards audio for ALL calls stalled meanwhile. Two workers keep that off the
# loop while staying under the 5-connection DB pool. Rows keep their own `ts`,
# so insert order does not affect transcript order (queries sort by ts, id).
_DB_BG_EXECUTOR = ThreadPoolExecutor(max_workers=2, thread_name_prefix="call-db")


def _run_safely(fn, args):
    try:
        fn(*args)
    except Exception as e:
        print(f"[DB-BG] {getattr(fn, '__name__', 'task')} failed:", e)


def run_db_in_background(fn, *args) -> None:
    """
    Run a blocking DB/side-effect function off the event loop (fire and
    forget, errors are logged). Outside a running loop it just runs inline.
    """
    try:
        loop = asyncio.get_running_loop()
    except RuntimeError:
        _run_safely(fn, args)
        return
    loop.run_in_executor(_DB_BG_EXECUTOR, _run_safely, fn, args)


def _persist_message(call_sid: str, role: str, text: str, ts: str) -> None:
    if is_custom_call_sid_in_memory(call_sid):
        insert_custom_message_in_db(call_sid, role, text, ts)
    else:
        insert_message_in_db(call_sid, role, text, ts)


def add_msg(call_sid: str, role: str, text: str, ts: Optional[str] = None):
    """
    Append a message to a call transcript (in-memory + MySQL).
    ts can be provided to control ordering if needed.
    The in-memory copy is immediate; the MySQL insert runs in the background.
    """
    if not call_sid:
        call_sid = "unknown"

    ts = ts or utcnow()
    msg = {"role": role, "text": text, "ts": ts}
    conversations[call_sid].append(msg)

    run_db_in_background(_persist_message, call_sid, role, text, ts)


def _digits_only(value: str) -> str:
    return re.sub(r"\D", "", str(value or ""))


def _is_exotel_caller_id(phone: str) -> bool:
    p = _digits_only(phone)
    caller = _digits_only(EXOTEL_CALLER_ID)

    if not p or not caller:
        return False

    return p == caller or p.endswith(caller[-10:]) or caller.endswith(p[-10:])


def _safe_customer_phone(phone: str) -> str:
    phone = str(phone or "").strip()

    if not phone:
        return ""

    if _is_exotel_caller_id(phone):
        return ""

    return phone


def register_call(call_sid: str, phone: str, status: str = "initiated"):
    """
    Register/track a call so it shows up on the dashboard
    (in-memory + MySQL).

    Important:
    - calls_meta/calls.phone must store customer phone only.
    - Never allow Exotel caller ID to replace customer phone.
    """
    if not call_sid:
        return

    ts = utcnow()
    incoming_phone = _safe_customer_phone(phone)

    existing = calls_meta.get(call_sid) or {}
    existing_phone = _safe_customer_phone(existing.get("phone", ""))

    final_phone = incoming_phone or existing_phone
    final_started_at = existing.get("started_at") or ts
    final_status = status or existing.get("status") or "initiated"

    calls_meta[call_sid] = {
        "phone": final_phone,
        "started_at": final_started_at,
        "status": final_status,
    }

    if final_phone and call_sid not in phone_to_sids[final_phone]:
        phone_to_sids[final_phone].append(call_sid)

    try:
        if is_custom_call_sid_in_memory(call_sid):
            save_custom_call_to_db(
                call_sid, final_phone or "", final_status, final_started_at
            )
        else:
            save_call_to_db(call_sid, final_phone or "", final_status, final_started_at)
    except Exception as e:
        print("[DB] save_call_to_db failed:", e)


def _build_salesforce_snippet_fallback(call_sid: str) -> str:
    """Fallback snippet from in-memory conversation when no remote_access/connect record."""
    msgs = conversations.get(call_sid, [])
    user_texts = [
        m["text"]
        for m in msgs
        if m.get("role") in ("user", "human") and (m.get("text") or "").strip()
    ]
    if not user_texts:
        return (
            "Can you give me the remote access? / i want to connect with support person"
        )
    return " / ".join(user_texts[:5])


def _build_salesforce_payload(call_sid: str, phone: str) -> Optional[dict]:
    """
    Build Salesforce task payload:
    - company_id, company_name, tech_team_id from contacts (by phone)
    - type, target_type, snippet from remote_access_requests + connect_requests (by call_sid)
    """
    # Always initialize so we never get UnboundLocalError
    opportunityId = ""
    contactId = ""

    contact = fetch_contact_sfdc_by_phone(phone)

    if contact:
        company_id = contact.get("company_id") or SALESFORCE_DEFAULT_COMPANY_ID
        company_name = contact.get("company_name") or SALESFORCE_DEFAULT_COMPANY_NAME
        tech_team_id = contact.get("tech_team_id") or SALESFORCE_DEFAULT_TECH_TEAM_ID
        opportunityId = contact.get("opportunityId") or ""
        contactId = contact.get("contactId") or ""
    else:
        company_id = SALESFORCE_DEFAULT_COMPANY_ID
        company_name = SALESFORCE_DEFAULT_COMPANY_NAME
        tech_team_id = SALESFORCE_DEFAULT_TECH_TEAM_ID

    request_data = fetch_remote_access_connect_by_call_sid(call_sid) or {}
    type_val = request_data.get("type") or SALESFORCE_DEFAULT_TYPE
    target_type = request_data.get("target_type") or SALESFORCE_DEFAULT_TARGET_TYPE
    snippet = (request_data.get("snippet") or "").strip()

    if not snippet:
        snippet = _build_salesforce_snippet_fallback(call_sid)

    call_number_type = fetch_call_number_type_by_call_sid(call_sid)

    payload = {
        "company_id": company_id,
        "phone": phone,
        "type": type_val,
        "target_type": target_type,
        "company_name": company_name,
        "tech_team_id": tech_team_id,
        "snippet": snippet,
        "opportunityId": opportunityId,
        "contactId": contactId,
    }

    if call_number_type is not None:
        payload["call_number_type"] = call_number_type

    return payload


def set_status(call_sid: str, status: str):
    """
    Update a call's status (initiated / ringing / answered / completed).
    In-memory + MySQL. On status 'completed', sends task payload to Salesforce
    and logs to sfdc_task_create.
    """
    if call_sid in calls_meta:
        calls_meta[call_sid]["status"] = status

    custom_call = is_custom_call_sid_in_memory(call_sid) or is_custom_call_sid(call_sid)

    try:
        if custom_call:
            update_custom_call_status_in_db(call_sid, status)
        else:
            update_call_status_in_db(call_sid, status)
    except Exception as e:
        print("[DB] update call status failed:", e)

    if status == "completed" and custom_call:
        return

    # if status == "completed" and call_sid in calls_meta:
    #     meta = calls_meta[call_sid]
    #     phone = (meta.get("phone") or "").strip()

    #     if phone:
    #         payload = _build_salesforce_payload(call_sid, phone)

    #         if payload:
    #             try:
    #                 result = create_salesforce_task(payload)
    #                 payload_json = json.dumps(payload, ensure_ascii=False)

    #                 insert_sfdc_task_create_log(
    #                     call_sid=call_sid,
    #                     phone=phone,
    #                     request_payload_json=payload_json,
    #                     success=result["success"],
    #                     response_status_code=result.get("response_status_code"),
    #                     response_body=result.get("response_body"),
    #                     error_message=result.get("error_message"),
    #                 )
    #             except Exception as e:
    #                 print("[Salesforce] set_status task creation failed:", e)
    #                 try:
    #                     insert_sfdc_task_create_log(
    #                         call_sid=call_sid,
    #                         phone=phone,
    #                         request_payload_json=json.dumps(payload, ensure_ascii=False),
    #                         success=False,
    #                         error_message=str(e),
    #                     )
    #                 except Exception as log_e:
    #                     print("[DB] insert_sfdc_task_create_log failed:", log_e)
