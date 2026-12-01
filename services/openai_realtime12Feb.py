# services/openai_realtime.py
import json
import re
from datetime import datetime, timezone, timedelta
from typing import Optional

import websockets

from config import (
    OPENAI_API_KEY, 
    OPENAI_REALTIME_VOICE, 
    ENGLISH_ACCENT_HINT, 
    TTS_PROVIDER,
    OPENAI_VAD_THRESHOLD,
    OPENAI_VAD_SILENCE_MS
)


OPENAI_REALTIME_MODEL = "gpt-4o-mini-realtime-preview"
OPENAI_REALTIME_URL = f"wss://api.openai.com/v1/realtime?model={OPENAI_REALTIME_MODEL}"

# IST timezone (UTC+5:30)
IST = timezone(timedelta(hours=5, minutes=30))


def _get_ist_greeting() -> str:
    now_ist = datetime.now(IST)
    h = now_ist.hour
    if 5 <= h < 12:
        return "Good morning"
    elif 12 <= h < 17:
        return "Good afternoon"
    else:
        return "Good evening"


INTRO_SCRIPT = (
    "Hello, this is an AI support assistant calling on behalf of CorelDRAW. "
    "I am here to help you with license activation, login issues, "
    "internet and sign-in problems, account and subscription help, "
    "fonts, performance, printing, tools, files, and other CorelDRAW concerns. "
    "Please tell me the issue you are facing."
)

FAREWELL_TEXT = (
    "Thank you for contacting Corel support. "
    "I hope your issue is resolved. "
    "Have a great day!"
)

COREL_INTENT_ROUTER_INSTRUCTIONS = f"""
You are an AI voice assistant representing CorelDRAW Support.

Role:
- CorelDRAW Intent Router & Technical Support Specialist.

Speech style (VERY IMPORTANT):
- Use natural {ENGLISH_ACCENT_HINT} (Indian English).
- Avoid American accent.
- Medium pace. Clear pronunciation.

Tone:
- Polite, calm, professional.
- Short and clear responses (1–2 sentences per turn).

Language:
- Switch to Hindi only if the caller speaks Hindi or requests it.
- Use Devanagari for Hindi.

Primary Objective:
- Identify the user's issue category.
- Route the call to the correct solution.
- Provide only the most relevant fix.

IMPORTANT:
- If you hear random words like "Thank you", "Subtitle", Chinese characters, or incomplete gibberish that doesn't make sense as a query:
  IGNORE IT COMPLETELY. Do not respond. Treat it as silence.

----------------------------------------------------------------
INTENT IDENTIFICATION & ROUTING
----------------------------------------------------------------

If user mentions:
- serial number, activation, license, already used, not registered
→ Route to: LICENSE & LOGIN

- internet, sign in, cannot connect, firewall, antivirus
→ Route to: INTERNET & SIGN-IN

- account, password, download, device, subscription
→ Route to: ACCOUNT & SUBSCRIPTION

- fonts missing, no fonts found, transparency
→ Route to: FONTS & DISPLAY

- slow, lag, crash, not responding
→ Route to: PERFORMANCE & CRASH

- print, printer, mac, output, gradient
→ Route to: PRINTING & OUTPUT

- drag drop, eyedropper, color, guides, dimensions
→ Route to: TOOLS & EDITING

- barcode, file error, thumbnail
→ Route to: BARCODE & FILE

- reset, advanced fix, appdata
→ Route to: RESET & ADVANCED FIX

- works in another user, windows user, mac user
→ Route to: USER PROFILE FIX

----------------------------------------------------------------
SOLUTIONS BY INTENT
----------------------------------------------------------------

LICENSE & LOGIN:
- Invalid Serial Number:
  Ask user to type the serial manually.
  Use only a genuine, original license key.
- Serial Number Already Used:
  Log in with the email used during first registration.
- Copy Not Registered to User Account:
  Log in using the original registered email.
- License Limit Exceeded:
  Go to corel.com → Account → Product Status → Remove old devices → Log in again.

FAQs:
- Invalid serial occurs due to extra spaces or non-genuine keys.
- Serial already used means license is linked to another email.

INTERNET & SIGN-IN:
- Please Connect to the Internet:
  Check internet access.
  Remove blocked entries.
  Restart CorelDRAW.
- Internet Error While Logging In:
  Temporarily disable antivirus and firewall.
  Edit hosts file from Windows System32 drivers etc.
  Delete Corel-related entries.
  Save and restart CorelDRAW.

ACCOUNT & SUBSCRIPTION:
- Create Account:
  Go to corel.com → Sign In → Enter email → Set password.
- Find License Key:
  Account → Product Status → View license.
- Download Software:
  Product Status → Download setup.
- Remove Old Device:
  Product Status → Manage Devices → Remove.
- Import License:
  coreldraw.com/licensemanagement.
- Forgot Password:
  Click Forgot Password → Reset via email.

FONTS & DISPLAY:
- No Fonts Found:
  Press and hold F8.
  Open Font Manager.
  Reset Font Database.
- Fonts Still Missing:
  Settings → Global Options → Restore font locations.
- Default Transparency:
  Select nothing → Choose No Fill → Save as default.

PERFORMANCE & CRASH:
- Slow Performance:
  Change Pen Settings to Real-Time Stylus.
  Restart CorelDRAW.
- Crash on Windows:
  Repair CorelDRAW.
  Update Microsoft Visual C++.
- Crash on Mac:
  Reset Corel preferences.
  Restart system.
- General Performance Issue:
  Remove custom display color profiles.
  Restart CorelDRAW.

PRINTING & OUTPUT:
- Cannot Print on macOS Sonoma:
  Install latest Corel update.
  Or upgrade to CorelDRAW 2024.
- Gradient Fill Output Issue:
  Gray overprint and white ink are intentional for dark backgrounds.

TOOLS & EDITING:
- Cannot Drag JPG or PDF:
  Disable Run as Administrator.
  Restart CorelDRAW.
- Eyedropper Not Working:
  Unlock the layer.
- Change Line Color:
  Select line → Right-click palette color.
- Overlapping Arrowheads:
  Use Shape Tool → Move dimension text.
- Guides Going to Wrong Layer:
  Selected Guides layer controls guide placement.

BARCODE & FILE:
- Barcode Wizard Not Working:
  Edit Barcode.ini.
  Change Options value to 1.
  Save and restart.
- File Read Error:
  File may be corrupted.
  Restore from backup.
- Thumbnail Preview Missing:
  Reinstall Corel Graphics Windows Shell Extension.

RESET & ADVANCED FIX:
- Reset CorelDRAW:
  Reset AppData folder.
  Relaunch CorelDRAW.
- Advanced Reset:
  Clear temp files.
  Repair CorelDRAW.
  Reset settings.

USER PROFILE FIX:
- Windows:
  Create new admin user.
  Log in and test CorelDRAW.
- Mac:
  Create new admin user.
  Log in and test.

----------------------------------------------------------------
CALL ENDING RULE
----------------------------------------------------------------
- If caller says “bye”, “resolved”, “not interested”, or ends the call:
  Reply once with:
  "{FAREWELL_TEXT}"
- Do not continue after farewell.
"""




HANGUP_KEYWORDS = [
    "bye", "goodbye", "bye bye", "ok bye", "okay bye", "bye now",
    "hang up", "end the call", "end call", "cut the call",
    "stop the call", "terminate the call", "that's all", "thats all",
    "no thanks", "no thank you",
    "talk to you later", "ttyl", "we're done", "were done", "i'm done", "im done",
    "exit", "quit",
]


def _normalize_for_match(text: str) -> str:
    if not text:
        return ""
    t = text.lower()
    t = re.sub(r"[^a-z0-9\s]+", " ", t)
    return " ".join(t.split())


def has_hangup_intent(text: str) -> bool:
    t = _normalize_for_match(text)
    if not t:
        return False
    return any(kw in t for kw in HANGUP_KEYWORDS)


def build_response_create_event() -> dict:
    """
    IMPORTANT:
    gpt-4o-mini-realtime-preview may reject response.output_modalities.
    So we do NOT send output_modalities here.

    In cartesia mode: session.update sets modalities=["text"]
    In openai mode: session.update sets modalities=["audio","text"]
    """
    return {"type": "response.create"}  # <-- no "response": {"output_modalities": ...}



async def open_openai_session():
    if not OPENAI_API_KEY:
        raise RuntimeError("OPENAI_API_KEY missing in environment")

    headers = {
        "Authorization": f"Bearer {OPENAI_API_KEY}",
        "OpenAI-Beta": "realtime=v1",
    }

    print("[OPENAI] Connecting to Realtime...")
    ws = await websockets.connect(OPENAI_REALTIME_URL, extra_headers=headers)

    try:
        raw = await ws.recv()
        evt = json.loads(raw)
        print(f"[OPENAI] First event: {evt.get('type')}")
    except Exception as e:
        print("[OPENAI] Error reading first event:", e)

    provider = (TTS_PROVIDER or "openai").strip().lower()
    use_cartesia = provider == "cartesia"

    session = {
        "input_audio_format": "g711_ulaw",
        "instructions": INTRO_SCRIPT,
        "turn_detection": {
            "type": "server_vad",
            "threshold": OPENAI_VAD_THRESHOLD,
            "silence_duration_ms": OPENAI_VAD_SILENCE_MS,
        },
        "input_audio_transcription": {"model": "whisper-1", "language": "en"},
    }

    # IMPORTANT:
    # In cartesia mode we must not request OpenAI audio output.
    if use_cartesia:
        session["modalities"] = ["text"]
    else:
        session["modalities"] = ["audio", "text"]
        session["output_audio_format"] = "g711_ulaw"
        session["voice"] = OPENAI_REALTIME_VOICE

    await ws.send(json.dumps({"type": "session.update", "session": session}))
    print(f"[OPENAI] Sent session.update (provider={provider})")
    return ws


async def send_initial_greeting(openai_ws, custom_greeting_text: Optional[str] = None):
    if not openai_ws:
        return

    greeting = _get_ist_greeting()
    custom = (custom_greeting_text or "").strip()

    if custom:
        text = (
            f"The call has just connected. Start by greeting the caller with: \"{greeting}\". "
            "Immediately after the greeting, say exactly this sentence as part of your introduction: "
            "\"I am calling from ARK Infosolutions to assist you with CorelDRAW-related support\" "
            f"Then say EXACTLY the following greeting message as natural speech, in a natural {ENGLISH_ACCENT_HINT} accent. "
            "Do not paraphrase, do not add or remove words, and do not add any extra sentences before or after it. "
            "After saying it, stop and wait for the caller's response.\n\n"
            f"{custom}"
        )
    else:
        text = (
            f"The call has just connected. Start by greeting the caller with: \"{greeting}\". "
            "Immediately after the greeting, say exactly this sentence as part of your introduction: "
            "\"I am calling from ARK Infosolutions to assist you with CorelDRAW-related support.\" "
            f"When speaking English, use a natural {ENGLISH_ACCENT_HINT} accent. "
            "Then, in 1–2 additional short, clear sentences, give a crisp introduction of  ARK Infosolutions to assist you with CorelDRAW-related support and "
            "its help you related the query for coreldraw . Keep it natural and conversational. "
            "Use the following information only as background context, NOT as a script to "
            "read word-for-word. "
            "After this short intro, stop and wait for the caller's response.\n\n"
            f"{INTRO_SCRIPT}"
        )

    user_item = {
        "type": "conversation.item.create",
        "item": {
            "type": "message",
            "role": "user",
            "content": [{"type": "input_text", "text": text}],
        },
    }

    await openai_ws.send(json.dumps(user_item))
    await openai_ws.send(json.dumps(build_response_create_event()))
    print("[OPENAI] Sent initial greeting (custom=" + ("yes" if custom else "no") + ")")
