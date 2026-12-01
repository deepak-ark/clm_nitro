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


def start_outbound_call(phone: str) -> str:
    normalized_phone = phone.strip()

    print(f"\n[EXOTEL] Checking test mode:")
    print(f"  TEST_MODE={EXOTEL_TEST_MODE}")
    print(f"  Input phone='{phone}'")
    print(f"  Normalized phone='{normalized_phone}'")
    print(f"  Allowed test numbers={EXOTEL_TEST_NUMBERS}")

    if EXOTEL_TEST_MODE:
        print(f"[EXOTEL TEST] ✓ Test call approved for {phone}")
        import uuid
        call_sid = f"test_{uuid.uuid4().hex[:16]}"
        register_call(call_sid, phone, status="answered")
        return call_sid

    print(f"[EXOTEL] Using real API call for {phone}")

    if not EXOTEL_ACCOUNT_SID or not EXOTEL_API_KEY or not EXOTEL_API_TOKEN:
        raise RuntimeError("Exotel credentials missing in .env")

    if not EXOTEL_APP_ID:
        raise RuntimeError("Exotel App ID (EXOTEL_APP_ID) is required to map to the App Bazaar flow.")

    url_flow = f"http://my.exotel.com/{EXOTEL_ACCOUNT_SID}/exoml/start_voice/{EXOTEL_APP_ID}"
    endpoint = f"https://{EXOTEL_SUBDOMAIN}/v1/Accounts/{EXOTEL_ACCOUNT_SID}/Calls/connect.json"

    data = {
    "From": phone,
    "CallerId": EXOTEL_CALLER_ID,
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

    register_call(call_sid, phone, status="initiated")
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
        res = requests.get(endpoint, auth=(EXOTEL_API_KEY, EXOTEL_API_TOKEN), timeout=30)
        if res.status_code == 200:
            return res.json().get("Call", {}).get("Status", "").strip().lower()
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