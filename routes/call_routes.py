# # routes/call_routes.py
# from fastapi import APIRouter, Request, Form
# from fastapi.responses import JSONResponse, Response
# from services.queue_runner import notify_call_status
# from services.call_summary_service import schedule_call_summary
# from services.followup_calling import handle_followup_twilio_status
# from services.followup_runner import notify_followup_call_status

# from services.twilio_service import (
#     start_outbound_call,
#     update_call_status_in_store,
#     register_answered_call,
#     build_connect_twiml,
# )

# from services.db_mysql import (
#     DB_ENABLED,
#     has_any_active_call,
#     update_call_status_in_db,
#     update_queue_from_twilio_status,
# )

# router = APIRouter()


# @router.post("/api/make_call", response_class=JSONResponse)
# async def api_make_call(phone: str = Form(...)):
#     phone = (phone or "").strip()
#     if not phone.startswith("+"):
#         return JSONResponse({"ok": False, "error": "Use E.164 format like +918700000000"}, status_code=400)

#     if DB_ENABLED and has_any_active_call():
#         return JSONResponse(
#             {"ok": False, "error": "Another call is currently active. Please wait for it to end."},
#             status_code=400,
#         )

#     call_sid = start_outbound_call(phone)
#     return JSONResponse({"ok": True, "sid": call_sid, "phone": phone, "console_url": f"/console/{call_sid}"})


# @router.post("/api/twilio/status")
# @router.post("/twilio-status")
# async def twilio_status(request: Request):
#     form = await request.form()
#     call_sid = form.get("CallSid", "")
#     raw = (form.get("CallStatus", "unknown") or "unknown").strip().lower()

#     mapped = {"in-progress": "answered", "queued": "initiated"}.get(raw, raw)

#     print(f"[TWILIO STATUS] CallSid={call_sid} raw={raw} mapped={mapped}")

#     TERMINAL = {"completed", "busy", "failed", "no-answer", "canceled"}

#     if call_sid:
#         update_call_status_in_store(call_sid, mapped)
#         update_call_status_in_db(call_sid, raw)
#         update_queue_from_twilio_status(call_sid, mapped)

#         # old queue system
#         notify_call_status(call_sid, raw)

#         # new follow-up system
#         notify_followup_call_status(call_sid, raw)
#         try:
#             handle_followup_twilio_status(call_sid, raw)
#         except Exception as e:
#             print(f"[FOLLOWUP] twilio status handling failed for {call_sid}: {e}")

#     if call_sid and raw in TERMINAL:
#         schedule_call_summary(call_sid, outcome_hint=raw)

#     return Response(status_code=204)


# @router.post("/twilio-voice")
# async def twilio_voice(request: Request):
#     form = await request.form()
#     call_sid = form.get("CallSid", "")
#     from_number = form.get("From", "")
#     to_number = form.get("To", "")

#     print(f"[TWILIO VOICE] Answered callSid={call_sid} From={from_number} To={to_number}")

#     register_answered_call(call_sid, to_number or from_number)

#     xml = build_connect_twiml()
#     return Response(xml, media_type="text/xml")
import asyncio
from typing import Any, Dict, List

from fastapi import APIRouter, Form, HTTPException, Request
from fastapi.responses import JSONResponse, Response
from fastapi.templating import Jinja2Templates

from services.call_summary_service import schedule_call_summary
from services.db_mysql import (
    DB_ENABLED,
    has_any_active_call,
    is_custom_call_sid,
    update_call_status_in_db,
    update_custom_call_status_in_db,
    update_queue_from_exotel_status,
)
from services.exotel_service import (
    choose_effective_exotel_status,
    normalize_exotel_status,
    start_outbound_call,
    update_call_status_in_store,
)
from services.followup_calling import (
    handle_followup_exotel_status,
    handle_followup_exotel_status_async,
)
from services.followup_runner import notify_followup_call_status
from services.queue_runner import notify_call_status

# Safe config imports so app does not crash if one variable is missing during migration.
try:
    from config import PUBLIC_BASE_URL
except Exception:
    PUBLIC_BASE_URL = ""

try:
    from config import NGROK_URL
except Exception:
    NGROK_URL = ""


templates = Jinja2Templates(directory="templates")
router = APIRouter()


def _public_https_base() -> str:
    """
    Build public HTTPS base URL for Exotel callbacks and Voicebot websocket URL.

    Preferred:
        PUBLIC_BASE_URL=https://your-domain.com

    Fallback:
        NGROK_URL=abc.ngrok-free.app
    """
    raw = (PUBLIC_BASE_URL or "").strip()

    if not raw and NGROK_URL:
        raw = f"https://{NGROK_URL.strip()}"

    if raw and "://" not in raw:
        raw = f"https://{raw}"

    return raw.rstrip("/")


def _public_wss_base() -> str:
    """
    Convert public HTTP/HTTPS base into WS/WSS base.

    https://domain.com -> wss://domain.com
    http://domain.com  -> ws://domain.com
    """
    base = _public_https_base()

    if not base:
        return ""

    if base.startswith("https://"):
        return "wss://" + base[len("https://") :]

    if base.startswith("http://"):
        return "ws://" + base[len("http://") :]

    return base


def _extract_exotel_payload_value(
    payload: Dict[str, Any], keys: List[str], default: str = ""
) -> str:
    """
    Extract a value from Exotel payload using multiple possible key names.

    Exotel callbacks may differ depending on App Bazaar / API configuration.
    """
    for key in keys:
        value = payload.get(key)
        if value is not None:
            return str(value).strip()

    # Some integrations may nest call information.
    for nested_key in ("Call", "call", "CallDetails", "call_details", "data"):
        nested = payload.get(nested_key)
        if isinstance(nested, dict):
            for key in keys:
                value = nested.get(key)
                if value is not None:
                    return str(value).strip()

    return default


def _map_exotel_status(raw_status: str) -> str:
    """
    Map Exotel status names into internal app status names.
    """
    return normalize_exotel_status(raw_status)


def _is_terminal_exotel_status(raw_status: str) -> bool:
    raw = _map_exotel_status(raw_status)

    return raw in {
        "completed",
        "busy",
        "failed",
        "no-answer",
        "no_answer",
        "canceled",
    }


def _peek_call_runtime_context(call_sid: str):
    """
    Read runtime context without popping/removing it.

    This is used only for /test-console so refreshing the page does not destroy
    the test call context.
    """
    try:
        import conversation_store

        # Preferred if you later add this helper to conversation_store.py
        getter = getattr(conversation_store, "get_call_runtime_context", None)
        if callable(getter):
            return getter(call_sid)

        # Existing variable in CorelSupport projects
        contexts = getattr(conversation_store, "call_runtime_contexts", None)
        if isinstance(contexts, dict):
            return contexts.get(call_sid)

    except Exception:
        pass

    return None


@router.get("/api/exotel/ws-health", response_class=JSONResponse)
async def exotel_ws_health():
    """
    Simple health endpoint to confirm the server is reachable.

    Exotel should connect its Voicebot websocket to:
        wss://YOUR_PUBLIC_DOMAIN/media-stream
    """
    return {
        "ok": True,
        "message": "websocket host is reachable",
        "path": "/media-stream",
    }


@router.get("/api/exotel/voicebot-url", response_class=JSONResponse)
async def exotel_voicebot_url():
    """
    Returns the WebSocket URL that should be configured in Exotel Voicebot/App Bazaar.
    """
    ws_base = _public_wss_base()

    if not ws_base:
        return JSONResponse(
            {
                "ok": False,
                "error": "PUBLIC_BASE_URL or NGROK_URL is not configured",
            },
            status_code=500,
        )

    return {
        "ok": True,
        "url": f"{ws_base}/media-stream",
    }


@router.post("/api/make_call", response_class=JSONResponse)
async def api_make_call(phone: str = Form(...)):
    """
    Manual outbound call API.

    This now starts an Exotel outbound call instead of a Twilio call.
    """
    phone = (phone or "").strip()

    if not phone.startswith("+"):
        return JSONResponse(
            {
                "ok": False,
                "error": "Use E.164 format like +918700000000",
            },
            status_code=400,
        )
    if DB_ENABLED:
        try:
            from services.queue_service import reconcile_stuck_active_calls

            await asyncio.get_running_loop().run_in_executor(
                None, reconcile_stuck_active_calls
            )
        except Exception as e:
            print(f"[MAKE CALL] stale-call reconcile failed: {e}")

    if DB_ENABLED and await asyncio.get_running_loop().run_in_executor(
        None, has_any_active_call
    ):
        return JSONResponse(
            {
                "ok": False,
                "error": "Another call is currently active. Please wait for it to end.",
            },
            status_code=400,
        )

    try:
        call_sid = await asyncio.get_running_loop().run_in_executor(
            None, start_outbound_call, phone
        )

        is_test_call = call_sid.startswith("test_")
        console_url = (
            f"/test-console/{call_sid}" if is_test_call else f"/console/{call_sid}"
        )

        return JSONResponse(
            {
                "ok": True,
                "sid": call_sid,
                "phone": phone,
                "console_url": console_url,
                "is_test_call": is_test_call,
            }
        )

    except RuntimeError as e:
        error_msg = str(e)

        if "KYC compliant" in error_msg:
            return JSONResponse(
                {
                    "ok": False,
                    "error": (
                        "Exotel account is not KYC compliant. "
                        "Please complete KYC verification to enable outbound calls."
                    ),
                },
                status_code=400,
            )

        return JSONResponse(
            {
                "ok": False,
                "error": f"Failed to start call: {error_msg}",
            },
            status_code=500,
        )

    except Exception as e:
        print(f"[MAKE CALL] Unexpected error: {e}")

        return JSONResponse(
            {
                "ok": False,
                "error": "Failed to start call due to an unexpected server error.",
            },
            status_code=500,
        )


@router.post("/api/exotel/status")
@router.post("/exotel-status")
async def exotel_status(request: Request):
    """
    Exotel call status callback.

    This replaces the old Twilio status callback.

    Expected Exotel callback URL:
        https://YOUR_PUBLIC_DOMAIN/api/exotel/status
    """
    payload: Dict[str, Any] = {}
    ctype = (request.headers.get("content-type") or "").lower()

    try:
        if "application/json" in ctype:
            body = await request.json()
            if isinstance(body, dict):
                payload = body
        else:
            form = await request.form()
            payload = dict(form)
    except Exception as e:
        print(f"[EXOTEL STATUS] Failed to parse callback payload: {e}")
        payload = {}

    call_sid = _extract_exotel_payload_value(
        payload,
        [
            "CallSid",
            "CallSID",
            "call_sid",
            "sid",
            "Sid",
            "callSid",
        ],
    )

    raw = choose_effective_exotel_status(payload)
    mapped = _map_exotel_status(raw)

    leg1_status = _extract_exotel_payload_value(
        payload,
        ["Leg1Status", "Leg1CallStatus", "leg1_status", "leg1Status"],
    )

    leg2_status = _extract_exotel_payload_value(
        payload,
        [
            "Leg2Status",
            "DialCallStatus",
            "DialWhomNumberStatus",
            "leg2_status",
            "dial_call_status",
            "dialCallStatus",
        ],
    )

    top_status = _extract_exotel_payload_value(
        payload,
        ["Status", "CallStatus", "call_status", "status", "CallState", "call_state"],
        default="unknown",
    )

    print(
        f"[EXOTEL STATUS] CallSid={call_sid} "
        f"Status={top_status} Leg1Status={leg1_status} Leg2/DialStatus={leg2_status} "
        f"effective={raw} mapped={mapped}"
    )

    if call_sid:
        # All of this is blocking MySQL work. This handler runs on the same event
        # loop that carries every live call's audio, so do it in a worker thread.
        def _status_db_work() -> bool:
            custom = False
            try:
                custom = is_custom_call_sid(call_sid)
            except Exception as e:
                print(f"[EXOTEL STATUS] custom call check failed for {call_sid}: {e}")

            if DB_ENABLED:
                try:
                    if custom:
                        update_custom_call_status_in_db(call_sid, mapped)
                    else:
                        update_call_status_in_db(call_sid, mapped)
                except Exception as e:
                    print(
                        f"[EXOTEL STATUS] DB call status update failed for {call_sid}: {e}"
                    )

                if not custom:
                    try:
                        update_queue_from_exotel_status(call_sid, mapped)
                    except Exception as e:
                        print(f"[EXOTEL STATUS] queue update failed for {call_sid}: {e}")
            return custom

        # Update in-memory call state (cheap, stays on the loop).
        try:
            update_call_status_in_store(call_sid, mapped)
        except Exception as e:
            print(f"[EXOTEL STATUS] store update failed for {call_sid}: {e}")

        custom_call = await asyncio.get_running_loop().run_in_executor(
            None, _status_db_work
        )

        if not custom_call:
            # Wake normal queue runner.
            try:
                notify_call_status(call_sid, mapped)
            except Exception as e:
                print(f"[EXOTEL STATUS] queue runner notify failed for {call_sid}: {e}")

            # Wake follow-up runner.
            try:
                notify_followup_call_status(call_sid, mapped)
            except Exception as e:
                print(
                    f"[EXOTEL STATUS] followup runner notify failed for {call_sid}: {e}"
                )

            # Finalize follow-up stage if this call belongs to follow-up system.
            # Use a short background delay so the transcript has time to flush
            # to the DB before we count human messages. This prevents a race
            # condition where the Exotel terminal webhook arrives before the
            # last transcript row is committed, causing a false "no-answer".
            try:
                _sid = call_sid
                _mapped = mapped

                async def _delayed_followup_finalize():
                    await asyncio.sleep(2.5)
                    try:
                        await handle_followup_exotel_status_async(_sid, _mapped)
                    except Exception as _e:
                        print(f"[FOLLOWUP] delayed finalize failed for {_sid}: {_e}")

                asyncio.create_task(_delayed_followup_finalize())
            except Exception as e:
                print(f"[FOLLOWUP] exotel status handling failed for {call_sid}: {e}")

    # Schedule transcript summary and lead extraction only after terminal status.
    if call_sid and _is_terminal_exotel_status(raw):
        try:
            schedule_call_summary(call_sid, outcome_hint=mapped)
        except Exception as e:
            print(f"[SUMMARY] schedule failed for {call_sid}: {e}")

    return Response(status_code=204)


@router.get("/test-console/{call_sid}")
async def test_console(request: Request, call_sid: str):
    """
    Test console for Exotel test-mode calls.

    Test calls bypass the real Exotel websocket and allow text-based testing.
    """
    if not call_sid.startswith("test_"):
        raise HTTPException(status_code=400, detail="Invalid test call SID")

    runtime_context = _peek_call_runtime_context(call_sid)

    greeting_text = (runtime_context or {}).get(
        "greeting_text",
        "Hello! This is a test call from Corel Support. How can I help you today?",
    )

    instructions = (runtime_context or {}).get(
        "instructions",
        "You are a helpful Corel support representative. Be professional and friendly.",
    )

    return templates.TemplateResponse(
        "test_console.html",
        {
            "request": request,
            "call_sid": call_sid,
            "greeting_text": greeting_text,
            "instructions": instructions,
        },
    )


@router.post("/api/test-chat", response_class=JSONResponse)
async def test_chat(data: Dict[str, Any]):
    """
    Handle test chat messages for Exotel test-mode calls.
    """
    call_sid = data.get("call_sid", "")
    user_message = data.get("user_message", "")
    conversation = data.get("conversation", [])
    instructions = data.get("instructions", "")

    if not call_sid.startswith("test_"):
        return JSONResponse(
            {
                "ok": False,
                "error": "Invalid test call",
            },
            status_code=400,
        )

    try:
        # Import here to avoid circular imports.
        from services.openai_realtime import generate_ai_response_for_test

        ai_response = await generate_ai_response_for_test(
            user_message=user_message,
            conversation=conversation,
            instructions=instructions,
        )

        return JSONResponse(
            {
                "ok": True,
                "ai_response": ai_response,
            }
        )

    except Exception as e:
        print(f"[TEST CHAT] Error: {e}")

        return JSONResponse(
            {
                "ok": False,
                "error": "Failed to generate response",
            },
            status_code=500,
        )
