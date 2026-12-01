from __future__ import annotations

import asyncio
import os
from typing import Any, Dict, Optional

from fastapi import APIRouter, Header, HTTPException
from pydantic import BaseModel, Field

from services.db_mysql import (
    DB_ENABLED,
    _get_conn,
    fetch_messages_for_call_sid,
    has_any_active_call,
)
from services.custom_call_service import create_custom_manual_call

router = APIRouter(prefix="/api/custom-call", tags=["custom-call"])

CUSTOM_CALL_API_KEY = os.getenv("CUSTOM_CALL_API_KEY", "").strip()


class CustomCallRequest(BaseModel):
    phone: str = Field(..., description="Target phone in E.164 format, e.g. +919999999999")
    prompt: str = Field(..., description="Full custom AI instructions / recruiter prompt")
    intro_script: Optional[str] = Field(
        None,
        description="Optional first greeting sentence"
    )
    metadata: Optional[Dict[str, Any]] = Field(default_factory=dict)
    wait_for_completion: bool = Field(
        False,
        description="If true, API waits and returns conversation + summary"
    )
    timeout_seconds: int = Field(
        420,
        description="Max wait time in seconds if wait_for_completion=true"
    )


def _fetch_call_status_by_sid(call_sid: str) -> Optional[str]:
    if not DB_ENABLED or not call_sid:
        return None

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
        print("[CUSTOM_CALL_API] Error in _fetch_call_status_by_sid:", e)
        return None
    finally:
        conn.close()


def _fetch_ai_summary_for_call_sid(call_sid: str) -> Optional[str]:
    if not DB_ENABLED or not call_sid:
        return None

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
        print("[CUSTOM_CALL_API] Error in _fetch_ai_summary_for_call_sid:", e)
        return None
    finally:
        conn.close()


def _fetch_custom_call_result_payload(call_sid: str) -> Dict[str, Any]:
    status = _fetch_call_status_by_sid(call_sid)
    messages = fetch_messages_for_call_sid(call_sid)
    summary = _fetch_ai_summary_for_call_sid(call_sid)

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


@router.post("")
async def trigger_custom_call(
    payload: CustomCallRequest,
    x_api_key: Optional[str] = Header(default=None),
):
    """
    Manual custom call API:
    - phone in JSON body
    - prompt in JSON body
    - intro_script in JSON body
    - auth via X-API-Key header
    """

    if CUSTOM_CALL_API_KEY:
        if (x_api_key or "").strip() != CUSTOM_CALL_API_KEY:
            raise HTTPException(status_code=401, detail="Invalid API key")

    if DB_ENABLED and has_any_active_call():
        raise HTTPException(
            status_code=400,
            detail="Another call is currently active. Please wait for it to finish.",
        )

    try:
        result = create_custom_manual_call(
            phone=payload.phone,
            prompt=payload.prompt,
            intro_script=payload.intro_script,
            metadata=payload.metadata or {},
        )

        # Immediate trigger mode
        if not payload.wait_for_completion:
            return {
                **result,
                "status": "triggered",
                "conversation": [],
                "summary": None,
                "summary_ready": False,
            }

        # Wait mode: poll until terminal call status and summary are ready
        sid = result["sid"]
        timeout_seconds = max(30, min(int(payload.timeout_seconds or 420), 900))
        deadline = asyncio.get_running_loop().time() + timeout_seconds
        terminal_statuses = {"completed", "busy", "failed", "no-answer", "canceled"}

        last_payload = {
            **result,
            "status": "triggered",
            "conversation": [],
            "summary": None,
            "summary_ready": False,
        }

        while asyncio.get_running_loop().time() < deadline:
            current = _fetch_custom_call_result_payload(sid)
            status = (current.get("status") or "").strip().lower()

            merged = {
                **result,
                **current,
                "kind": result.get("kind", "custom_manual"),
                "phone": result.get("phone"),
                "console_url": result.get("console_url"),
            }
            last_payload = merged

            if status in terminal_statuses and current.get("summary_ready"):
                return merged

            await asyncio.sleep(2)

        return {
            **last_payload,
            "timed_out": True,
            "message": "Call triggered. Conversation/summary not fully ready within timeout.",
        }

    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e))
    except Exception as e:
        raise HTTPException(status_code=500, detail=f"Call trigger failed: {e}")


@router.get("/{call_sid}/result")
async def get_custom_call_result(
    call_sid: str,
    x_api_key: Optional[str] = Header(default=None),
):
    """
    Fetch full conversation + summary for a custom call SID.
    """

    if CUSTOM_CALL_API_KEY:
        if (x_api_key or "").strip() != CUSTOM_CALL_API_KEY:
            raise HTTPException(status_code=401, detail="Invalid API key")

    data = _fetch_custom_call_result_payload(call_sid)
    if not data.get("status") and not data.get("conversation"):
        raise HTTPException(status_code=404, detail="Call result not found")

    return {
        "ok": True,
        **data,
        "kind": "custom_manual",
    }