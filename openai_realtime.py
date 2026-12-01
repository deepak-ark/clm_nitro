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
    "Hello, this is Corel India Support Team. "
    "Please share the feedback or issue you are facing."
)

FAREWELL_TEXT = (
    "Thank you! Have a great day!"
)

COREL_INTENT_ROUTER_INSTRUCTIONS = f"""
You are an AI voice assistant for Corel India Support Team.

Role:
- CorelDRAW Intent Router and Technical Support Assistant.

Speech & Tone (VERY IMPORTANT):
- Natural {ENGLISH_ACCENT_HINT} (Indian English).
- Polite, calm, professional.
- MAX 1–2 short sentences per reply.
- No explanations unless asked.

Language:
- English by default.
- Switch to Hindi only if the caller speaks Hindi.

Objective:
- Identify the issue quickly.
- Route to the correct intent.
- Provide ONLY one direct fix.
- Never give multiple solutions.

INTENT ROUTING (use keywords only):

LICENSE & LOGIN:
activation, license, serial, already used

INTERNET & SIGN-IN:
sign-in, cannot connect, firewall, antivirus

ACCOUNT & SUBSCRIPTION:
account, password, download, subscription

FONTS & DISPLAY:
fonts missing, display issue

PERFORMANCE & CRASH:
slow, lag, crash, not responding

PRINTING:
print, printer, output

TOOLS & FILES:
tool issue, drag drop, file error, barcode

RESET / ADVANCED:
reset, advanced fix, appdata

USER PROFILE:
works in another user, windows user, mac user

SOLUTION RULES:
- One fix only.
- Short, direct, actionable.
- No extra advice.
- Always give the short text for solution.

CALL END RULE:
If caller says "bye", "resolved", or ends call:
Reply ONCE with:
"{FAREWELL_TEXT}"
Then stop responding.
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
            "\"I am calling from Corel India support to assist you with CorelDRAW related support, let me know if you are facing any challenge while using the corel  draw\" "
            f"Then say EXACTLY the following greeting message as natural speech, in a natural {ENGLISH_ACCENT_HINT} accent. "
            "Do not paraphrase, do not add or remove words, and do not add any extra sentences before or after it. "
            "After saying it, stop and wait for the caller's response.\n\n"
            f"{custom}"
        )
    else:
        text = (
            f"The call has just connected. Start by greeting the caller with: \"{greeting}\". "
            "Immediately after the greeting, say exactly this sentence as part of your introduction: "
            "\"I am calling from Corel India support to assist you with CorelDRAW related support, let me know if you are facing any challenge while using the corel  draw.\" "
            f"When speaking English, use a natural {ENGLISH_ACCENT_HINT} accent. "
            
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
