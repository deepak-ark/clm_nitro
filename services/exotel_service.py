import re
import asyncio
import os
import time
import requests
from pathlib import Path
from typing import List, Optional
from urllib.parse import urlparse

from config import (
    EXOTEL_ACCOUNT_SID,
    EXOTEL_API_KEY,
    EXOTEL_API_TOKEN,
    EXOTEL_CALLER_ID,
    EXOTEL_CUSTOM_CALLER_ID,
    EXOTEL_APP_ID,
    EXOTEL_SUBDOMAIN,
    EXOTEL_TEST_MODE,
    EXOTEL_TEST_NUMBERS,
    NGROK_URL,
)

from conversation_store import register_call, set_status, calls_meta
from services.openai_realtime import FAREWELL_TEXT

ENABLE_CALL_RECORDING = os.getenv("ENABLE_CALL_RECORDING", "1").strip() == "1"
RECORDINGS_DIR = os.getenv("RECORDINGS_DIR", "static/recordings").strip()
RECORDING_FORMAT = os.getenv("RECORDING_FORMAT", "wav").strip().lower()
RECORDING_MAX_RETRIES = int(os.getenv("RECORDING_MAX_RETRIES", "12"))
RECORDING_RETRY_DELAY = int(os.getenv("RECORDING_RETRY_DELAY", "3"))

EXOTEL_ACTIVE_STATUSES = {
    "initiated", "queued", "ringing", "created",
    "in-progress", "in_progress", "answered",
}

EXOTEL_TERMINAL_STATUSES = {
    "completed", "busy", "failed", "no-answer", "canceled",
}


def normalize_exotel_status(value: str) -> str:
    """
    Convert Exotel status variants into this app's canonical values.
    """
    s = str(value or "").strip().lower().replace("_", "-").replace(" ", "-")

    aliases = {
        "inprogress": "answered",
        "in-progress": "answered",
        "answered": "answered",

        "created": "initiated",
        "queued": "initiated",
        "ringing": "initiated",
        "dialing": "initiated",

        "noanswer": "no-answer",
        "no-answer": "no-answer",

        "cancelled": "canceled",
        "cancelled-by-customer": "canceled",
    }

    return aliases.get(s, s or "unknown")


def _lookup_call_field(data: dict, names) -> str:
    """
    Read Exotel callback/details fields from flat or nested payloads.
    """
    if not isinstance(data, dict):
        return ""

    for name in names:
        value = data.get(name)
        if value is not None:
            return str(value).strip()

    for nested_key in ("Call", "call", "CallDetails", "call_details", "data"):
        nested = data.get(nested_key)
        if isinstance(nested, dict):
            for name in names:
                value = nested.get(name)
                if value is not None:
                    return str(value).strip()

    return ""


def choose_effective_exotel_status(call_data: dict) -> str:
    """
    Exotel top-level Status is not always enough.
    Prefer useful leg status when present.
    """
    status = normalize_exotel_status(
        _lookup_call_field(
            call_data,
            ["Status", "CallStatus", "call_status", "status", "CallState", "call_state"],
        )
    )

    leg1 = normalize_exotel_status(
        _lookup_call_field(
            call_data,
            ["Leg1Status", "Leg1CallStatus", "leg1_status", "leg1Status"],
        )
    )

    leg2 = normalize_exotel_status(
        _lookup_call_field(
            call_data,
            [
                "Leg2Status",
                "DialCallStatus",
                "DialWhomNumberStatus",
                "leg2_status",
                "dial_call_status",
                "dialCallStatus",
            ],
        )
    )

    # Customer phone leg did not connect.
    if leg1 in {"no-answer", "busy", "failed", "canceled"}:
        return leg1

    # Overall Exotel status already says terminal failure.
    if status in {"no-answer", "busy", "failed", "canceled"}:
        return status

    # Wrapper completed + leg2 failed:
    # Do NOT downgrade to leg2 status here.
    # If the top-level status is "completed" it means the call flow finished —
    # the customer leg (leg1) connected and the session ran to completion.
    # Leg2 (voicebot/websocket leg) failing after the call is not a "no-answer".
    # Only downgrade if leg1 also clearly failed.
    if status == "completed" and leg2 in {"no-answer", "busy", "failed", "canceled"}:
        if leg1 in {"no-answer", "busy", "failed", "canceled"}:
            return leg2   # both legs failed — genuine failure
        return "completed"  # customer leg was fine, keep completed

    if status in EXOTEL_TERMINAL_STATUSES or status in {"answered", "initiated"}:
        return status

    if leg1 in EXOTEL_TERMINAL_STATUSES or leg1 in {"answered", "initiated"}:
        return leg1

    if leg2 in EXOTEL_TERMINAL_STATUSES or leg2 in {"answered", "initiated"}:
        return leg2

    return status or leg1 or leg2 or "unknown"


def _digits_only(value: str) -> str:
    return re.sub(r"\D", "", str(value or ""))


def _normalize_exotel_target_phone(phone: str, caller_id: Optional[str] = None) -> str:
    raw = str(phone or "").strip()

    if not raw:
        raise RuntimeError("Target phone is empty")

    if raw.startswith("00"):
        raw = "+" + raw[2:]

    if raw.startswith("+"):
        digits = _digits_only(raw)
        normalized = "+" + digits
    else:
        digits = _digits_only(raw)

        # Handle Indian numbers with leading trunk zero, e.g. 08700976353
        if len(digits) == 11 and digits.startswith("0"):
            digits = digits[1:]

        if len(digits) == 10:
            normalized = "+91" + digits
        elif len(digits) == 12 and digits.startswith("91"):
            normalized = "+" + digits
        elif 8 <= len(digits) <= 15:
            normalized = "+" + digits
        else:
            raise RuntimeError(f"Invalid target phone format: {phone}")

    if not re.fullmatch(r"\+\d{8,15}", normalized):
        raise RuntimeError(f"Invalid target phone after normalization: {normalized}")

    target_digits = _digits_only(normalized)
    effective_caller_id = (caller_id or EXOTEL_CALLER_ID or "").strip()
    caller_digits = _digits_only(effective_caller_id)

    # Prevent accidental dialing of own Exotel CallerId
    if caller_digits and target_digits.endswith(caller_digits[-10:]):
        raise RuntimeError(
            f"Blocked call: target phone {normalized} matches caller id {effective_caller_id}"
        )

    return normalized

def start_outbound_call(
    phone: str,
    persist_call: bool = True,
    caller_id: Optional[str] = None,
    app_id: Optional[str] = None,
) -> str:
    effective_caller_id = (caller_id or EXOTEL_CALLER_ID or "").strip()
    effective_app_id = (app_id or EXOTEL_APP_ID or "").strip()
    normalized_phone = _normalize_exotel_target_phone(phone, caller_id=effective_caller_id)

    print(f"\n[EXOTEL] Checking test mode:")
    print(f"  TEST_MODE={EXOTEL_TEST_MODE}")
    print(f"  Input phone='{phone}'")
    print(f"  Normalized phone='{normalized_phone}'")
    print(f"  Allowed test numbers={EXOTEL_TEST_NUMBERS}")

    if EXOTEL_TEST_MODE:
        print(f"[EXOTEL TEST] ✓ Test call approved for {phone}")
        import uuid
        call_sid = f"test_{uuid.uuid4().hex[:16]}"
        if persist_call:
            register_call(call_sid, phone, status="answered")
        return call_sid

    print(f"[EXOTEL] Using real API call for target={normalized_phone}, caller_id={effective_caller_id}")

    if not EXOTEL_ACCOUNT_SID or not EXOTEL_API_KEY or not EXOTEL_API_TOKEN:
        raise RuntimeError("Exotel credentials missing in .env")
    if not effective_caller_id:
        raise RuntimeError("Exotel CallerId missing in .env")

    if not effective_caller_id:
        raise RuntimeError("Exotel CallerId missing in .env")

    if not effective_app_id:
        raise RuntimeError("Exotel App ID missing in .env")

    url_flow = f"http://my.exotel.com/{EXOTEL_ACCOUNT_SID}/exoml/start_voice/{effective_app_id}"
    endpoint = f"https://{EXOTEL_SUBDOMAIN}/v1/Accounts/{EXOTEL_ACCOUNT_SID}/Calls/connect.json"

    data = {
    "From": normalized_phone,
    "CallerId": effective_caller_id,
    "Url": url_flow,
    "CallType": "trans",
    "Record": "true" if ENABLE_CALL_RECORDING else "false",
}

    status_callback = _build_status_callback_url()
    if status_callback:
        data["StatusCallback"] = status_callback
    else:
        print("[EXOTEL] StatusCallback not configured; terminal webhook updates will rely on Call Details fallback.")

    response = requests.post(endpoint, data=data, auth=(EXOTEL_API_KEY, EXOTEL_API_TOKEN), timeout=30)

    if response.status_code != 200:
        raise RuntimeError(f"Failed to start Exotel call: {response.text}")

    res_json = response.json()
    call_sid = res_json.get("Call", {}).get("Sid", "")

    if persist_call:
     register_call(call_sid, normalized_phone, status="initiated")
    return call_sid


def register_answered_call(call_sid: str, phone: str):
    if not call_sid:
        return
    if call_sid not in calls_meta:
        register_call(call_sid, phone or "", status="answered")


def update_call_status_in_store(call_sid: str, status: str):
    if call_sid:
        set_status(call_sid, status)


def exotel_farewell_and_hangup_sync(call_sid: str):
    if not call_sid:
        return
    print(f"[HANGUP] Exotel call {call_sid}: websocket-close driven hangup is handled in media_stream_routes.py")


async def exotel_farewell_and_hangup(call_sid: str):
    if not call_sid:
        return
    print(f"[HANGUP] Exotel farewell requested for {call_sid}; handled by websocket closure in media_stream_routes.py")


async def exotel_hangup_only(call_sid: str):
    if not call_sid:
        return
    print(f"[HANGUP] Exotel hangup requested for {call_sid}; handled by websocket closure in media_stream_routes.py")


def fetch_call_status(call_sid: str):
    if not EXOTEL_ACCOUNT_SID or not call_sid:
        return None

    try:
        endpoint = f"https://{EXOTEL_SUBDOMAIN}/v1/Accounts/{EXOTEL_ACCOUNT_SID}/Calls/{call_sid}.json"
        res = requests.get(
            endpoint,
            auth=(EXOTEL_API_KEY, EXOTEL_API_TOKEN),
            timeout=30,
        )

        if res.status_code == 200:
            data = res.json() or {}
            call_data = data.get("Call", {}) or data
            return choose_effective_exotel_status(call_data)

        if res.status_code == 404:
            return "__not_found__"

        print(f"[EXOTEL] fetch_call_status non-200 for {call_sid}: {res.status_code} {res.text[:300]}")
        return None

    except Exception as e:
        print("[EXOTEL] fetch_call_status error:", e)
        return None


def _fetch_call_details(call_sid: str) -> dict:
    endpoint = f"https://{EXOTEL_SUBDOMAIN}/v1/Accounts/{EXOTEL_ACCOUNT_SID}/Calls/{call_sid}.json"
    res = requests.get(endpoint, auth=(EXOTEL_API_KEY, EXOTEL_API_TOKEN), timeout=30)

    if res.status_code != 200:
        raise RuntimeError(f"Call details fetch failed: {res.status_code} {res.text}")

    data = res.json() or {}
    return data.get("Call", {}) or {}


def _choose_ext_from_url(url: str) -> str:
    try:
        path = urlparse(url).path or ""
        ext = Path(path).suffix.lower()
        if ext in (".wav", ".mp3"):
            return ext
    except Exception:
        pass

    fmt = (RECORDING_FORMAT or "wav").lower()
    return ".mp3" if fmt == "mp3" else ".wav"


def download_call_recordings(call_sid: str) -> List[str]:
    if not call_sid:
        return []

    call_data = _fetch_call_details(call_sid)

    recording_url = (
        call_data.get("RecordingUrl")
        or call_data.get("recording_url")
        or ""
    ).strip()

    if not recording_url:
        print(f"[RECORDING] No RecordingUrl yet for {call_sid}")
        return []

    out_dir = Path(RECORDINGS_DIR) / call_sid
    out_dir.mkdir(parents=True, exist_ok=True)

    ext = _choose_ext_from_url(recording_url)
    out_path = out_dir / f"exotel_recording{ext}"

    if out_path.exists() and out_path.stat().st_size > 0:
        return [str(out_path)]

    last_err = None

    for auth in ((EXOTEL_API_KEY, EXOTEL_API_TOKEN), None):
        try:
            r = requests.get(recording_url, auth=auth, stream=True, timeout=60, allow_redirects=True)
            if r.status_code == 200:
                with open(out_path, "wb") as f:
                    for chunk in r.iter_content(chunk_size=1024 * 256):
                        if chunk:
                            f.write(chunk)

                if out_path.exists() and out_path.stat().st_size > 0:
                    print(f"[RECORDING] Saved recording for {call_sid} -> {out_path}")
                    return [str(out_path)]
            else:
                last_err = RuntimeError(f"Recording download failed: HTTP {r.status_code}")
        except Exception as e:
            last_err = e

    if last_err:
        raise last_err

    return []


def download_call_recordings_with_retry(call_sid: str) -> List[str]:
    last_err: Optional[Exception] = None

    tries = max(1, int(RECORDING_MAX_RETRIES))
    delay = max(1, int(RECORDING_RETRY_DELAY))

    for attempt in range(1, tries + 1):
        try:
            paths = download_call_recordings(call_sid)
            if paths:
                return paths
            print(f"[RECORDING] Attempt {attempt}/{tries}: recording not ready yet for {call_sid}")
        except Exception as e:
            last_err = e
            print(f"[RECORDING] Attempt {attempt}/{tries} failed for {call_sid}: {e}")

        time.sleep(delay)

    if last_err:
        print(f"[RECORDING] Final failure for {call_sid}: {last_err}")

    return []
    
def _build_public_base_url() -> str:
    raw = (os.getenv("PUBLIC_BASE_URL", "") or NGROK_URL or "").strip()
    if not raw:
        return ""
    if "://" not in raw:
        raw = f"https://{raw}"
    return raw.rstrip("/")


def _build_status_callback_url() -> str:
    base = _build_public_base_url()
    if not base:
        return ""
    return f"{base}/api/exotel/status"    