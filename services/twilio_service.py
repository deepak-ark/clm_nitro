# # services/twilio_service.py
# import asyncio

# try:
#     from twilio.rest import Client as TwilioClient  # type: ignore
#     from twilio.twiml.voice_response import VoiceResponse  # type: ignore
# except Exception:  # pragma: no cover
#     TwilioClient = None  # type: ignore
#     VoiceResponse = None  # type: ignore

# from config import (
#     TWILIO_ACCOUNT_SID,
#     TWILIO_AUTH_TOKEN,
#     TWILIO_PHONE_NUMBER,
#     NGROK_URL,
# )
# from conversation_store import register_call, set_status, calls_meta
# from services.openai_realtime import FAREWELL_TEXT

# if not NGROK_URL:
#     print("[TWILIO] NGROK_URL missing in .env (host only, no protocol). Twilio features will not work.")

# twilio_client = None
# if TwilioClient is not None:
#     if not TWILIO_ACCOUNT_SID or not TWILIO_AUTH_TOKEN or not TWILIO_PHONE_NUMBER:
#         raise RuntimeError("Twilio credentials missing in .env")
#     twilio_client = TwilioClient(TWILIO_ACCOUNT_SID, TWILIO_AUTH_TOKEN)


# def start_outbound_call(phone: str) -> str:
#     if twilio_client is None:
#         raise RuntimeError(
#             "Twilio SDK is not available or not configured. "
#             "Install the 'twilio' package and set TWILIO_ACCOUNT_SID, TWILIO_AUTH_TOKEN, TWILIO_PHONE_NUMBER."
#         )
#     if not NGROK_URL:
#         raise RuntimeError("NGROK_URL is required (host only, no protocol) to build Twilio webhook URLs.")

#     twiml_url = f"https://{NGROK_URL}/twilio-voice"

#     call = twilio_client.calls.create(
#         to=phone,
#         from_=TWILIO_PHONE_NUMBER,
#         url=twiml_url,
#         status_callback=f"https://{NGROK_URL}/api/twilio/status",
#         status_callback_event=[
#             "initiated",
#             "ringing",
#             "answered",
#             "completed",
#             "busy",
#             "failed",
#             "no-answer",
#             "canceled",
#         ],
#         status_callback_method="POST",
#     )

#     register_call(call.sid, phone, status="initiated")
#     return call.sid


# def register_answered_call(call_sid: str, phone: str):
#     if not call_sid:
#         return
#     if call_sid not in calls_meta:
#         register_call(call_sid, phone or "", status="answered")


# def update_call_status_in_store(call_sid: str, status: str):
#     if call_sid:
#         set_status(call_sid, status)


# def build_connect_twiml() -> str:
#     """
#     TwiML that (optionally) plays a short beep and immediately
#     starts <Connect><Stream> to /media-stream, so the caller
#     hears only the AI's greeting.
#     """
#     resp = VoiceResponse()
 
#     # Optional: keep a short beep so the caller knows the agent is live.
#     # Remove this line too if you want absolutely no Twilio audio.
#    # resp.play(f"https://{NGROK_URL}/static/intro.mp3")
#     resp.play(digits="1")
 
#     # Media Stream to /media-stream (AI will handle the greeting)
#     with resp.connect() as connect:
#         connect.stream(
#             url=f"wss://{NGROK_URL}/media-stream",
#             track="inbound_track",  
#              vad="aggressive"
#         )
 
#     return str(resp)


# def twilio_farewell_and_hangup_sync(call_sid: str):
#     if not call_sid:
#         return
#     try:
#         twilio_client.calls(call_sid).update(status="completed")
#         print(f"[HANGUP] Updated Twilio call {call_sid} to completed (no Twilio voice)")
#     except Exception as e:
#         print("[HANGUP] Error updating Twilio call:", e)


# async def twilio_farewell_and_hangup(call_sid: str):
#     if not call_sid:
#         return
#     loop = asyncio.get_running_loop()
#     await loop.run_in_executor(None, twilio_farewell_and_hangup_sync, call_sid)


# def _twilio_hangup_only_sync(call_sid: str):
#     if not call_sid:
#         return
#     try:
#         twilio_client.calls(call_sid).update(status="completed")
#         print(f"[HANGUP] twilio_hangup_only: forced completion for {call_sid}")
#     except Exception as e:
#         print("[HANGUP] Error in twilio_hangup_only:", e)


# async def twilio_hangup_only(call_sid: str):
#     if not call_sid:
#         return
#     loop = asyncio.get_running_loop()
#     await loop.run_in_executor(None, _twilio_hangup_only_sync, call_sid)

# def fetch_call_status(call_sid: str):
#     if twilio_client is None or not call_sid:
#         return None
#     try:
#         s = twilio_client.calls(call_sid).fetch().status
#         return (s or "").strip().lower()
#     except Exception as e:
#         print("[TWILIO] fetch_call_status error:", e)
#         return None


# services/twilio_service.py
import asyncio
import os
import time
from pathlib import Path
from typing import List, Optional

try:
    from twilio.rest import Client as TwilioClient  # type: ignore
    from twilio.twiml.voice_response import VoiceResponse  # type: ignore
except Exception:  # pragma: no cover
    TwilioClient = None  # type: ignore
    VoiceResponse = None  # type: ignore

from config import (
    TWILIO_ACCOUNT_SID,
    TWILIO_AUTH_TOKEN,
    TWILIO_PHONE_NUMBER,
    NGROK_URL,
)
from conversation_store import register_call, set_status, calls_meta
from services.openai_realtime import FAREWELL_TEXT  # noqa: F401

# -----------------------------
# Recording config (env-driven)
# -----------------------------
ENABLE_CALL_RECORDING = os.getenv("ENABLE_CALL_RECORDING", "1").strip() == "1"

# ✅ Default to saving inside static so it is served by /static
RECORDINGS_DIR = os.getenv("RECORDINGS_DIR", "static/recordings").strip()

# ✅ Default format is wav
RECORDING_FORMAT = os.getenv("RECORDING_FORMAT", "wav").strip().lower()  # wav or mp3

RECORDING_MAX_RETRIES = int(os.getenv("RECORDING_MAX_RETRIES", "12"))
RECORDING_RETRY_DELAY = int(os.getenv("RECORDING_RETRY_DELAY", "3"))

if not NGROK_URL:
    print("[TWILIO] NGROK_URL missing in .env (host only, no protocol). Twilio features will not work.")

twilio_client = None
if TwilioClient is not None:
    if not TWILIO_ACCOUNT_SID or not TWILIO_AUTH_TOKEN or not TWILIO_PHONE_NUMBER:
        raise RuntimeError("Twilio credentials missing in .env")
    twilio_client = TwilioClient(TWILIO_ACCOUNT_SID, TWILIO_AUTH_TOKEN)


def start_outbound_call(phone: str) -> str:
    if twilio_client is None:
        raise RuntimeError(
            "Twilio SDK is not available or not configured. "
            "Install the 'twilio' package and set TWILIO_ACCOUNT_SID, TWILIO_AUTH_TOKEN, TWILIO_PHONE_NUMBER."
        )
    if not NGROK_URL:
        raise RuntimeError("NGROK_URL is required (host only, no protocol) to build Twilio webhook URLs.")

    twiml_url = f"https://{NGROK_URL}/twilio-voice"

    create_kwargs = dict(
        to=phone,
        from_=TWILIO_PHONE_NUMBER,
        url=twiml_url,
        status_callback=f"https://{NGROK_URL}/api/twilio/status",
        status_callback_event=[
            "initiated",
            "ringing",
            "answered",
            "completed",
            "busy",
            "failed",
            "no-answer",
            "canceled",
        ],        
        status_callback_method="POST",
    )

    # ✅ Enable Twilio call recording
    if ENABLE_CALL_RECORDING:
        create_kwargs["record"] = True

    call = twilio_client.calls.create(**create_kwargs)

    register_call(call.sid, phone, status="initiated")
    return call.sid


def register_answered_call(call_sid: str, phone: str):
    if not call_sid:
        return
    if call_sid not in calls_meta:
        register_call(call_sid, phone or "", status="answered")


def update_call_status_in_store(call_sid: str, status: str):
    if call_sid:
        set_status(call_sid, status)


def build_connect_twiml() -> str:
    """
    TwiML that (optionally) plays a short beep and immediately
    starts <Connect><Stream> to /media-stream, so the caller
    hears only the AI's greeting.
    """
    resp = VoiceResponse()

    # Optional: keep a short beep so the caller knows the agent is live.
    # resp.play(f"https://{NGROK_URL}/static/intro.mp3")
    resp.play(digits="1")

    # Media Stream to /media-stream (AI will handle the greeting)
    with resp.connect() as connect:
        connect.stream(
            url=f"wss://{NGROK_URL}/media-stream",
            track="inbound_track",
            vad="aggressive",
        )

    return str(resp)


def twilio_farewell_and_hangup_sync(call_sid: str):
    if not call_sid:
        return
    try:
        twilio_client.calls(call_sid).update(status="completed")
        print(f"[HANGUP] Updated Twilio call {call_sid} to completed (no Twilio voice)")
    except Exception as e:
        print("[HANGUP] Error updating Twilio call:", e)


async def twilio_farewell_and_hangup(call_sid: str):
    if not call_sid:
        return
    loop = asyncio.get_running_loop()
    await loop.run_in_executor(None, twilio_farewell_and_hangup_sync, call_sid)


def _twilio_hangup_only_sync(call_sid: str):
    if not call_sid:
        return
    try:
        twilio_client.calls(call_sid).update(status="completed")
        print(f"[HANGUP] twilio_hangup_only: forced completion for {call_sid}")
    except Exception as e:
        print("[HANGUP] Error in twilio_hangup_only:", e)


async def twilio_hangup_only(call_sid: str):
    if not call_sid:
        return
    loop = asyncio.get_running_loop()
    await loop.run_in_executor(None, _twilio_hangup_only_sync, call_sid)


def fetch_call_status(call_sid: str):
    if twilio_client is None or not call_sid:
        return None
    try:
        s = twilio_client.calls(call_sid).fetch().status
        return (s or "").strip().lower()
    except Exception as e:
        msg = str(e)
        if "20404" in msg or "was not found" in msg:
            return "__not_found__"
        print("[TWILIO] fetch_call_status error:", e)
        return None


# ============================================================
# ✅ Recording download helpers (to call AFTER summary is made)
# ============================================================

def _recording_media_url_from_uri(recording_uri: str, fmt: str) -> str:
    """
    recording.uri looks like:
      /2010-04-01/Accounts/ACxxx/Recordings/RExxx.json

    Media download is:
      https://api.twilio.com/2010-04-01/Accounts/ACxxx/Recordings/RExxx.wav (or .mp3)
    """
    base = (recording_uri or "").replace(".json", "")
    return f"https://api.twilio.com{base}.{fmt}"


def list_call_recordings(call_sid: str, limit: int = 20):
    if twilio_client is None or not call_sid:
        return []
    try:
        return twilio_client.recordings.list(call_sid=call_sid, limit=limit)
    except Exception as e:
        print("[RECORDING] list_call_recordings error:", e)
        return []


def download_call_recordings(call_sid: str) -> List[str]:
    """
    Downloads Twilio recordings for a call into:
      static/recordings/<call_sid>/<recording_sid>.<fmt>

    Returns a list of saved file paths.
    """
    if twilio_client is None or not call_sid:
        return []

    try:
        import requests  # local import so server can still run if you haven't installed it yet
    except Exception:
        raise RuntimeError('Missing dependency "requests". Install it with: pip install requests')

    fmt = (RECORDING_FORMAT or "wav").lower()
    if fmt not in ("wav", "mp3"):
        fmt = "wav"

    recs = list_call_recordings(call_sid=call_sid, limit=50)
    if not recs:
        return []

    out_dir = Path(RECORDINGS_DIR) / call_sid
    out_dir.mkdir(parents=True, exist_ok=True)

    saved: List[str] = []
    for rec in recs:
        media_url = _recording_media_url_from_uri(getattr(rec, "uri", ""), fmt)
        rec_sid = getattr(rec, "sid", "unknown")
        out_path = out_dir / f"{rec_sid}.{fmt}"

        # skip if already downloaded
        if out_path.exists() and out_path.stat().st_size > 0:
            saved.append(str(out_path))
            continue

        r = requests.get(
            media_url,
            auth=(TWILIO_ACCOUNT_SID, TWILIO_AUTH_TOKEN),
            stream=True,
            timeout=60,
        )

        if r.status_code != 200:
            raise RuntimeError(f"Recording download failed {r.status_code} for {rec_sid}")

        with open(out_path, "wb") as f:
            for chunk in r.iter_content(chunk_size=1024 * 256):
                if chunk:
                    f.write(chunk)

        saved.append(str(out_path))

    return saved


def download_call_recordings_with_retry(call_sid: str) -> List[str]:
    """
    Recording(s) may not be immediately available right after the call ends.
    This retries a few times before giving up.
    """
    last_err: Optional[Exception] = None

    tries = max(1, int(RECORDING_MAX_RETRIES))
    delay = max(1, int(RECORDING_RETRY_DELAY))

    for _ in range(tries):
        try:
            paths = download_call_recordings(call_sid)
            if paths:
                return paths
        except Exception as e:
            last_err = e

        time.sleep(delay)

    if last_err:
        print(f"[RECORDING] Failed for {call_sid}: {last_err}")
    return []
