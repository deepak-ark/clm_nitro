from __future__ import annotations

from typing import Any, Dict, Optional
from datetime import datetime
from config import EXOTEL_CUSTOM_CALLER_ID, EXOTEL_CUSTOM_APP_ID
from conversation_store import mark_custom_call_sid, set_call_custom_greeting, set_call_runtime_context
from services.db_mysql import save_custom_call_to_db

#from conversation_store import set_call_custom_greeting, set_call_runtime_context
# from services.twilio_service import start_outbound_call
from services.exotel_service import start_outbound_call


DEFAULT_FAREWELL_TEXT = "Thank you for your time. Have a great day."


def _normalize_phone(phone: str) -> str:
    phone = (phone or "").strip()
    if not phone:
        raise ValueError("phone is required")
    if not phone.startswith("+"):
        raise ValueError("Phone must be in E.164 format, for example +919999999999")
    return phone


def _prepare_prompt(prompt: str) -> str:
    text = (prompt or "").strip()
    if not text:
        raise ValueError("prompt is required")

    # Replace placeholder if present
    text = text.replace("{FAREWELL_TEXT}", DEFAULT_FAREWELL_TEXT)
    return text


def build_custom_call_instructions(prompt: str) -> str:
    final_prompt = _prepare_prompt(prompt)

    return f"""
You are on a live outbound phone call.

Global calling rules:
- Speak politely, warmly, and naturally.
- Sound like a human caller, not a bot.
- Keep replies short and conversational.
- Ask only ONE question at a time.
- Wait for the person's response before moving to the next question.
- If the person interrupts, respond naturally and continue.
- If the person says they are busy, politely ask for a convenient callback time.
- If the person is not interested, close politely.
- If the person says CorelDRAW is shutting down, closing automatically, crashing, freezing, not opening, stopped working, or getting closed by itself, do not give the toll-free number.
- For CorelDRAW shutdown, crash, freezing, not opening, or closing automatically issues, say exactly:
  "Thank you for sharing this. Our Corel Technical Support team will arrange a callback within the next 24 hours to help you with this issue."
- Do not promise selection, shortlist, offer confirmation, or final outcome unless explicitly instructed.
- End the conversation politely when the script is complete.
- Do not dump multiple questions in one reply.
- Stay aligned to the provided script and objective.

Custom call instructions:
{final_prompt}
""".strip()


def create_custom_manual_call(
    phone: str,
    prompt: str,
    intro_script: Optional[str] = None,
    metadata: Optional[Dict[str, Any]] = None,
) -> Dict[str, Any]:
    phone = _normalize_phone(phone)
    instructions = build_custom_call_instructions(prompt)

    final_intro = (intro_script or "").strip() or None

    # Do not let /api/custom-call create a normal `calls` row.
    # It is persisted below into `custom_calls` instead.
    call_sid = start_outbound_call(
    phone,
    persist_call=False,
    caller_id=EXOTEL_CUSTOM_CALLER_ID,
    app_id=EXOTEL_CUSTOM_APP_ID,
)
    mark_custom_call_sid(call_sid)

    save_custom_call_to_db(
        call_sid=call_sid,
        phone=phone,
        status="answered" if call_sid.startswith("test_") else "initiated",
        started_at_iso=datetime.utcnow().isoformat() + "Z",
        prompt=prompt,
        intro_script=final_intro or "",
        metadata=metadata or {},
    )

    # media_stream_routes.py reads these keys
    set_call_runtime_context(
        call_sid,
        {
            "kind": "custom_manual",
            "source_type": "custom_call_api",
            "instructions": instructions,
            "greeting_text": final_intro,
            "metadata": metadata or {},
        },
    )

    # Optional fallback greeting store
    if final_intro:
        set_call_custom_greeting(call_sid, final_intro)

    return {
        "ok": True,
        "sid": call_sid,
        "phone": phone,
        "console_url": f"/test-console/{call_sid}" if call_sid.startswith("test_") else f"/console/{call_sid}",
        "kind": "custom_manual",
        "message": "Custom call triggered successfully",
    }