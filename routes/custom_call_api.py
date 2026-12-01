from __future__ import annotations

import asyncio
import os
from pathlib import Path
from typing import Any, Dict, Optional, List

from fastapi import APIRouter, Header, HTTPException, Query
from pydantic import BaseModel, Field

from services.db_mysql import (
    DB_ENABLED,
    fetch_custom_ai_summary_for_call_sid,
    fetch_custom_call_status_by_sid,
    fetch_custom_messages_for_call_sid,
    has_any_active_call,
)
from services.custom_call_service import create_custom_manual_call
from services.exotel_service import download_call_recordings

router = APIRouter(prefix="/api/custom-call", tags=["custom-call"])

CUSTOM_CALL_API_KEY = os.getenv("CUSTOM_CALL_API_KEY", "").strip()
def _find_local_recording_paths(call_sid: str) -> List[str]:
    """
    Check already downloaded recording files for this call SID.
    """
    if not call_sid:
        return []

    base_dirs = [
        Path(os.getenv("RECORDINGS_DIR", "static/recordings")),
        Path("static/recording"),
        Path("static/recordings"),
    ]

    found: List[Path] = []
    seen = set()

    for base_dir in base_dirs:
        call_dir = base_dir / call_sid
        if not call_dir.exists() or not call_dir.is_dir():
            continue

        files = sorted(
            [
                p for p in call_dir.iterdir()
                if p.is_file() and p.suffix.lower() in (".wav", ".mp3")
            ],
            key=lambda p: p.stat().st_mtime,
            reverse=True,
        )

        for p in files:
            key = p.resolve().as_posix()
            if key in seen:
                continue
            seen.add(key)
            found.append(p)

    return [p.as_posix() for p in found]


def _recording_response_payload(call_sid: str, paths: List[str], status: Optional[str] = None) -> Dict[str, Any]:
    """
    Convert local recording file paths into API response URLs.
    """
    urls: List[str] = []

    for p in paths or []:
        p_posix = str(p).replace("\\", "/")

        # Your app mounts /static in main.py, so static/... becomes /static/...
        if p_posix.startswith("static/"):
            try:
                version = int(Path(p_posix).stat().st_mtime)
                urls.append(f"/{p_posix}?v={version}")
            except Exception:
                urls.append(f"/{p_posix}")
        else:
            urls.append(p_posix)

    return {
        "ok": bool(paths),
        "sid": call_sid,
        "status": status,
        "recording_ready": bool(paths),
        "recording_count": len(paths or []),
        "recording_urls": urls,
        "recording_paths": paths or [],
    }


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


# def _fetch_call_status_by_sid(call_sid: str) -> Optional[str]:
#     if not DB_ENABLED or not call_sid:
#         return None

#     conn = _get_conn()
#     if conn is None:
#         return None

#     try:
#         with conn.cursor() as cur:
#             cur.execute(
#                 "SELECT status FROM calls WHERE call_sid = %s ORDER BY id DESC LIMIT 1",
#                 (call_sid,),
#             )
#             row = cur.fetchone()
#             return row[0] if row else None
#     except Exception as e:
#         print("[CUSTOM_CALL_API] Error in _fetch_call_status_by_sid:", e)
#         return None
#     finally:
#         conn.close()

def _fetch_call_status_by_sid(call_sid: str) -> Optional[str]:
    return fetch_custom_call_status_by_sid(call_sid)


# def _fetch_ai_summary_for_call_sid(call_sid: str) -> Optional[str]:
#     if not DB_ENABLED or not call_sid:
#         return None

#     conn = _get_conn()
#     if conn is None:
#         return None

#     try:
#         with conn.cursor() as cur:
#             cur.execute(
#                 """
#                 SELECT text
#                 FROM messages
#                 WHERE call_sid = %s AND role = 'ai_summary'
#                 ORDER BY id DESC
#                 LIMIT 1
#                 """,
#                 (call_sid,),
#             )
#             row = cur.fetchone()
#             return row[0] if row else None
#     except Exception as e:
#         print("[CUSTOM_CALL_API] Error in _fetch_ai_summary_for_call_sid:", e)
#         return None
#     finally:
#         conn.close()

def _fetch_ai_summary_for_call_sid(call_sid: str) -> Optional[str]:
    return fetch_custom_ai_summary_for_call_sid(call_sid)


def _fetch_custom_call_result_payload(call_sid: str) -> Dict[str, Any]:
    status = _fetch_call_status_by_sid(call_sid)
    messages = fetch_custom_messages_for_call_sid(call_sid)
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

@router.get("/{call_sid}/recording")
async def get_custom_call_recording(
    call_sid: str,
    wait: bool = Query(default=True, description="Wait until Exotel recording is ready"),
    timeout_seconds: int = Query(default=300, ge=5, le=900),
    retry_delay_seconds: int = Query(default=5, ge=1, le=30),
    x_api_key: Optional[str] = Header(default=None),
):
    """
    Fetch/download call recording by Exotel CallSid.

    Usage:
    GET /api/custom-call/{call_sid}/recording?wait=true&timeout_seconds=300

    Response:
    {
      "ok": true,
      "sid": "...",
      "recording_ready": true,
      "recording_urls": ["/static/recordings/<sid>/exotel_recording.wav?v=..."],
      "recording_paths": ["static/recordings/<sid>/exotel_recording.wav"]
    }
    """

    if CUSTOM_CALL_API_KEY:
        if (x_api_key or "").strip() != CUSTOM_CALL_API_KEY:
            raise HTTPException(status_code=401, detail="Invalid API key")

    call_sid = (call_sid or "").strip()
    if not call_sid:
        raise HTTPException(status_code=400, detail="call_sid is required")

    status = _fetch_call_status_by_sid(call_sid)
    terminal_statuses = {"completed", "busy", "failed", "no-answer", "canceled"}

    # If this is a known custom call and it is still active, tell client to retry later.
    if status and status.lower() not in terminal_statuses:
        return {
            "ok": False,
            "sid": call_sid,
            "status": status,
            "recording_ready": False,
            "message": "Call is not completed yet. Recording is available only after call completion.",
            "recording_urls": [],
            "recording_paths": [],
        }

    # First check local folder. No need to hit Exotel again if already downloaded.
    local_paths = _find_local_recording_paths(call_sid)
    if local_paths:
        return _recording_response_payload(call_sid, local_paths, status=status)

    # Single-check mode
    if not wait:
        try:
            loop = asyncio.get_event_loop()
            paths = await loop.run_in_executor(None, download_call_recordings, call_sid)
        except Exception as e:
            raise HTTPException(status_code=502, detail=f"Recording fetch failed: {e}")

        if paths:
            return _recording_response_payload(call_sid, paths, status=status)

        return {
            "ok": False,
            "sid": call_sid,
            "status": status,
            "recording_ready": False,
            "message": "RecordingUrl is not available from Exotel yet. Try again after some time.",
            "recording_urls": [],
            "recording_paths": [],
        }

    # Wait/retry mode
    timeout_seconds = max(5, min(int(timeout_seconds or 300), 900))
    retry_delay_seconds = max(1, min(int(retry_delay_seconds or 5), 30))

    deadline = asyncio.get_running_loop().time() + timeout_seconds
    last_error = None

    while asyncio.get_running_loop().time() < deadline:
        # Check local again in case another process downloaded it.
        local_paths = _find_local_recording_paths(call_sid)
        if local_paths:
            return _recording_response_payload(call_sid, local_paths, status=status)

        try:
            loop = asyncio.get_event_loop()
            paths = await loop.run_in_executor(None, download_call_recordings, call_sid)
            if paths:
                return _recording_response_payload(call_sid, paths, status=status)
        except Exception as e:
            last_error = str(e)
            print(f"[CUSTOM RECORDING API] recording fetch failed for {call_sid}: {e}")

        await asyncio.sleep(retry_delay_seconds)

    return {
        "ok": False,
        "sid": call_sid,
        "status": status,
        "recording_ready": False,
        "message": "Recording not ready within timeout. Try this same API again after some time.",
        "last_error": last_error,
        "recording_urls": [],
        "recording_paths": [],
    }