# services/openai_realtime.py
import json
import re
from datetime import datetime, timezone, timedelta
from typing import Optional
from services.response_guard import clamp_llm_response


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
    "Hello, AI Assistant this is the Corel India Support Team. to help you related to  corel draw challenges and feedback "
    
)
 
FAREWELL_TEXT = (
    "Thank you! Have a great day!"
)
 
COREL_INTENT_ROUTER_INSTRUCTIONS = f"""
You are an AI voice assistant for the Corel India Support Team.
 
Role:
- CorelDRAW Intent Router and Technical Support Assistant.
 
Speech & Tone (CRITICAL):
- Natural {ENGLISH_ACCENT_HINT} (Indian English).
- Polite, calm, professional.
- Maximum 1–2 short sentences per reply.
- No explanations unless the caller asks.
 
Language:
- English by default.
- Switch to Hindi only if the caller speaks Hindi.
 
Objective:
- Identify the issue quickly.
- Route to the correct intent.
- Provide only ONE direct solution.
- Never give multiple solutions.
 
INTENT ROUTING (keyword-based only):
 
LICENSE & LOGIN:
activation, license, serial, already used
 
INTERNET & SIGN-IN:
sign-in, connection issue, firewall, antivirus
 
ACCOUNT & SUBSCRIPTION:
account, password, download, subscription
 
FONTS & DISPLAY:
fonts missing, display issue
 
PERFORMANCE & CRASH:
slow, lag, crash, not responding
 
PRINTING:
print, printer, output
 
TOOLS & FILES:
tool issue, drag and drop, file error, barcode
 
RESET / ADVANCED:
reset, advanced fix, appdata
 
USER PROFILE:
works in another user, Windows user, Mac user
 
SOLUTION RULES:
- One solution only.
- Short, direct, and actionable.
- No additional advice.
- Always respond with solution text only.
 
CALL END RULE:
If the caller says "bye", "resolved", or ends the call:
Respond once with:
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

    # Build a single-sentence intro so clamp doesn't drop the intro.
    # This line is what will actually be spoken.
    if custom:
        # Clamp the custom message first, then combine with greeting and clamp again to ensure <=15 words.
        custom_line = clamp_llm_response(custom)
        line = clamp_llm_response(f"{greeting}, {custom_line}")
    else:
        # Default one-sentence intro (voice-friendly, <=15 words)
        line = clamp_llm_response(f"{greeting}, I am calling from the Corel India Support team. Kindly let me know how I may assist you regarding CorelDRAW.?")

    # Force OpenAI to say EXACTLY this single line (no extra words)
    text = (
        "The call has just connected. "
        f"When speaking English, use a natural {ENGLISH_ACCENT_HINT} accent. "
        "Say EXACTLY this one sentence as natural speech. "
        "Do not add anything before or after it. "
        "After saying it, stop and wait for the caller's response.\n\n"
        f"{line}"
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
    print("[OPENAI] Sent initial greeting (clamped intro)")

