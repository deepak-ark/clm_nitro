# """services/cartesia_tts.py

# Cartesia Sonic TTS over WebSockets.

# - Uses `websockets` for WS connection
# - Uses stdlib `audioop` for resampling + PCM16 -> μ-law (g711_ulaw)

# Twilio Media Streams expects 8kHz μ-law base64 payloads.
# Cartesia returns base64 raw PCM; we resample (if needed) and convert.

# Docs:
# - wss://api.cartesia.ai/tts/websocket
# """

# from __future__ import annotations

# import base64
# import json
# from dataclasses import dataclass
# from typing import Any, Awaitable, Callable, Dict, Optional

# import websockets

# from config import (
#     CARTESIA_API_KEY,
#     CARTESIA_LANGUAGE,
#     CARTESIA_MODEL_ID,
#     CARTESIA_SAMPLE_RATE,
#     CARTESIA_VERSION,
#     CARTESIA_VOICE_ID,
#     CARTESIA_SPEED,
# )

# try:
#     import audioop  # stdlib (present in python<=3.12)
# except Exception:  # pragma: no cover
#     audioop = None


# CARTESIA_TTS_WS_URL = "wss://api.cartesia.ai/tts/websocket"


# def ulaw_duration_seconds(ulaw_bytes_len: int) -> float:
#     """Duration of μ-law 8kHz bytes."""
#     return float(ulaw_bytes_len) / 8000.0


# @dataclass
# class _ResampleState:
#     state: Optional[tuple] = None


# def _ensure_audioop() -> None:
#     if audioop is None:
#         raise RuntimeError(
#             "audioop is not available in this Python runtime. "
#             "Use Python 3.11/3.12 or add an external resampler."
#         )


# def _pcm16_to_ulaw_8k(pcm_s16le: bytes, *, in_rate: int, rs: _ResampleState) -> bytes:
#     """PCM S16LE mono at `in_rate` -> 8kHz μ-law."""
#     _ensure_audioop()
#     data = pcm_s16le

#     if in_rate != 8000:
#         data, rs.state = audioop.ratecv(data, 2, 1, in_rate, 8000, rs.state)

#     ulaw = audioop.lin2ulaw(data, 2)
#     return ulaw


# async def open_cartesia_ws():
#     """Open websocket connection to Cartesia."""
#     if not CARTESIA_API_KEY:
#         raise RuntimeError("CARTESIA_API_KEY missing")
#     if not CARTESIA_VOICE_ID:
#         raise RuntimeError("CARTESIA_VOICE_ID missing")

#     headers = {
#         "X-API-Key": CARTESIA_API_KEY,
#         "Cartesia-Version": CARTESIA_VERSION,
#     }

#     print("[CARTESIA] Connecting...")
#     return await websockets.connect(CARTESIA_TTS_WS_URL, extra_headers=headers)


# async def send_generation(ws, context_id: str, transcript: str, continue_flag: bool, *, sample_rate: Optional[int] = None):
#     """Send generation request (streaming supported using continue)."""
#     sr = int(sample_rate or CARTESIA_SAMPLE_RATE)
    
#     # Handle numeric or label speed
#     try:
#         speed = float(CARTESIA_SPEED)
#     except (ValueError, TypeError):
#         speed = CARTESIA_SPEED

#     payload = {
#         "model_id": CARTESIA_MODEL_ID,
#         "transcript": transcript,
#         "voice": {
#             "mode": "id",
#             "id": CARTESIA_VOICE_ID,
#             "__experimental_controls": {"speed": speed},
#         },
#         "language": CARTESIA_LANGUAGE,
#         "context_id": context_id,
#         "output_format": {
#             "container": "raw",
#             "encoding": "pcm_s16le",
#             "sample_rate": sr,
#         },
#         "add_timestamps": False,
#         "continue": bool(continue_flag),
#     }

#     await ws.send(json.dumps(payload))


# async def cancel_context(ws, context_id: str):
#     """Best-effort cancel."""
#     try:
#         await ws.send(json.dumps({"context_id": context_id, "cancel": True}))
#     except Exception:
#         pass


# OnChunk = Callable[[str, str, int], Awaitable[None]]   # ctx_id, ulaw_b64, ulaw_len_bytes
# OnDone = Callable[[str], Awaitable[None]]              # ctx_id
# OnError = Callable[[str, str, Optional[int]], Awaitable[None]]  # ctx_id, error, status_code


# async def receiver_loop(ws, on_chunk: OnChunk, on_done: OnDone, on_error: OnError, *, input_sample_rate: Optional[int] = None):
#     """Receive Cartesia stream and emit μ-law chunks."""
#     sr = int(input_sample_rate or CARTESIA_SAMPLE_RATE)
#     resample_states: Dict[str, _ResampleState] = {}

#     async for raw in ws:
#         try:
#             msg: Dict[str, Any] = json.loads(raw)
#         except Exception:
#             continue

#         mtype = msg.get("type")
#         context_id = msg.get("context_id") or ""

#         if mtype == "chunk":
#             b64 = msg.get("data") or ""
#             if not b64:
#                 continue

#             try:
#                 pcm = base64.b64decode(b64)
#             except Exception:
#                 continue

#             rs = resample_states.get(context_id) or _ResampleState()
#             resample_states[context_id] = rs

#             try:
#                 ulaw_bytes = _pcm16_to_ulaw_8k(pcm, in_rate=sr, rs=rs)
#             except Exception as e:
#                 await on_error(context_id, f"pcm->ulaw failed: {e}", msg.get("status_code"))
#                 continue

#             ulaw_b64 = base64.b64encode(ulaw_bytes).decode("utf-8")
#             await on_chunk(context_id, ulaw_b64, len(ulaw_bytes))

#         elif mtype == "done":
#             await on_done(context_id)
#             resample_states.pop(context_id, None)

#         elif mtype == "error":
#             await on_error(context_id, str(msg.get("error") or "unknown"), msg.get("status_code"))
#             resample_states.pop(context_id, None)

"""services/cartesia_tts.py

Cartesia Sonic TTS over WebSockets.

Twilio Media Streams expects 8kHz μ-law (g711 ulaw) base64 payloads.
Cartesia's websocket API supports telephony-friendly `pcm_mulaw` at 8kHz directly,
so we request that format and pass the payload through without local transcoding.
"""

from __future__ import annotations

import base64
import json
import re
from dataclasses import dataclass
from typing import Any, Awaitable, Callable, Dict, Optional, Tuple

import websockets

from config import (
    CARTESIA_API_KEY,
    CARTESIA_LANGUAGE,
    CARTESIA_MODEL_ID,
    CARTESIA_SAMPLE_RATE,
    CARTESIA_VERSION,
    CARTESIA_VOICE_ID,
    CARTESIA_SPEED,
    CARTESIA_EMOTION,
    CARTESIA_VARY_PROSODY,
)

CARTESIA_TTS_WS_URL = "wss://api.cartesia.ai/tts/websocket"


def ulaw_duration_seconds(ulaw_bytes_len: int) -> float:
    """Duration of μ-law 8kHz bytes."""
    return float(ulaw_bytes_len) / 8000.0


@dataclass
class _PassthroughState:
    _unused: Optional[tuple] = None


# Sonic-3 takes speed as a multiplier in generation_config (0.6-1.5); the old
# named presets are mapped onto it. Sonic-3 ignores the legacy
# voice.__experimental_controls field, so CARTESIA_SPEED=slow had no effect.
_SPEED_PRESETS = {
    "slowest": 0.85,
    "slow": 0.95,
    "normal": 1.0,
    "fast": 1.1,
    "fastest": 1.2,
}
_MIN_SPEED, _MAX_SPEED = 0.6, 1.5


def _base_speed() -> float:
    raw = str(CARTESIA_SPEED).strip().lower()
    try:
        value = float(raw)
    except (ValueError, TypeError):
        value = _SPEED_PRESETS.get(raw, 1.0)
    return min(_MAX_SPEED, max(_MIN_SPEED, value))


_APOLOGY_RX = re.compile(
    r"\b(sorry|apologi[sz]e|unfortunately|inconvenience|i understand how)\b", re.I
)
_CLOSING_RX = re.compile(
    r"(thank you for your time|have a great day|have a good day|goodbye|take care)",
    re.I,
)
_READBACK_RX = re.compile(r"(\d{3,}|@|\bdot\b|\bat the rate\b)", re.I)


def _prosody_for(transcript: str) -> Tuple[float, str]:
    """
    Pick (speed, emotion) for one utterance. A flat delivery is what makes a
    voice sound robotic, so questions, short acknowledgements, apologies,
    read-backs and closings each get a slightly different pace/tone.
    """
    speed = _base_speed()
    emotion = CARTESIA_EMOTION

    if CARTESIA_VARY_PROSODY:
        text = (transcript or "").strip()
        words = len(text.split())
        if _READBACK_RX.search(text):
            speed *= 0.9  # numbers / email read-backs: slower and clearer
        elif _APOLOGY_RX.search(text):
            speed *= 0.93
            emotion = "neutral"  # calm, not cheerful, when apologising
        elif _CLOSING_RX.search(text):
            speed *= 0.97
        elif words <= 4 and "?" not in text:
            speed *= 1.04  # brisk short acknowledgements ("Got it.")
        elif words > 25:
            speed *= 1.03  # keep longer explanations moving

    return round(min(_MAX_SPEED, max(_MIN_SPEED, speed)), 2), emotion


# A streamed context ("continue") must keep one voice setting for its whole
# life, so the choice made on its first chunk is reused for the rest.
_context_prosody: Dict[str, Tuple[float, str]] = {}
# Same for the language: a call can switch language between replies, never
# halfway through one.
_context_language: Dict[str, str] = {}


async def open_cartesia_ws():
    """Open websocket connection to Cartesia."""
    if not CARTESIA_API_KEY:
        raise RuntimeError("CARTESIA_API_KEY missing")
    if not CARTESIA_VOICE_ID:
        raise RuntimeError("CARTESIA_VOICE_ID missing")

    headers = {
        "X-API-Key": CARTESIA_API_KEY,
        "Cartesia-Version": CARTESIA_VERSION,
    }

    print("[CARTESIA] Connecting...")
    return await websockets.connect(CARTESIA_TTS_WS_URL, extra_headers=headers)


async def send_generation(
    ws,
    context_id: str,
    transcript: str,
    continue_flag: bool,
    *,
    sample_rate: Optional[int] = None,
    max_buffer_delay_ms: Optional[int] = None,
    language: Optional[str] = None,
):
    """
    Send generation request (streaming supported using continue).

    max_buffer_delay_ms=0 makes Cartesia start speaking immediately instead of
    holding text back (default 3000ms) - use it when the caller already splits
    the text into sentences itself.
    """
    sr = int(sample_rate or CARTESIA_SAMPLE_RATE)

    prosody = _context_prosody.get(context_id)
    if prosody is None:
        prosody = _prosody_for(transcript)
        if len(_context_prosody) > 64:
            _context_prosody.clear()
        _context_prosody[context_id] = prosody
    speed, emotion = prosody

    lang = _context_language.get(context_id)
    if lang is None:
        lang = language or CARTESIA_LANGUAGE
        if len(_context_language) > 64:
            _context_language.clear()
        _context_language[context_id] = lang

    voice: Dict[str, Any] = {"mode": "id", "id": CARTESIA_VOICE_ID}
    payload = {
        "model_id": CARTESIA_MODEL_ID,
        "transcript": transcript,
        "voice": voice,
        "language": lang,
        "context_id": context_id,
        "output_format": {
            "container": "raw",
            "encoding": "pcm_s16le",
            "sample_rate": 8000,
        },
        "add_timestamps": False,
        "continue": bool(continue_flag),
    }

    if max_buffer_delay_ms is not None:
        payload["max_buffer_delay_ms"] = int(max_buffer_delay_ms)

    if str(CARTESIA_MODEL_ID).lower().startswith("sonic-3"):
        generation_config: Dict[str, Any] = {"speed": speed}
        if emotion:
            generation_config["emotion"] = emotion
        payload["generation_config"] = generation_config
    else:
        # Sonic-1/2 only understand the legacy experimental controls.
        voice["__experimental_controls"] = {"speed": CARTESIA_SPEED}

    await ws.send(json.dumps(payload))


async def cancel_context(ws, context_id: str):
    """Best-effort cancel."""
    _context_prosody.pop(context_id, None)
    _context_language.pop(context_id, None)
    try:
        await ws.send(json.dumps({"context_id": context_id, "cancel": True}))
    except Exception:
        pass


OnChunk = Callable[[str, str, int], Awaitable[None]]   # ctx_id, ulaw_b64, ulaw_len_bytes
OnDone = Callable[[str], Awaitable[None]]              # ctx_id
OnError = Callable[[str, str, Optional[int]], Awaitable[None]]  # ctx_id, error, status_code


async def receiver_loop(ws, on_chunk: OnChunk, on_done: OnDone, on_error: OnError, *, input_sample_rate: Optional[int] = None):
    """Receive Cartesia stream and emit μ-law chunks directly."""
    _ = int(input_sample_rate or CARTESIA_SAMPLE_RATE)

    async for raw in ws:
        try:
            msg: Dict[str, Any] = json.loads(raw)
        except Exception:
            continue

        mtype = msg.get("type")
        context_id = msg.get("context_id") or ""

        if mtype == "chunk":
            b64 = msg.get("data") or ""
            if not b64:
                continue

            try:
                ulaw_bytes = base64.b64decode(b64)
            except Exception:
                continue

            await on_chunk(context_id, b64, len(ulaw_bytes))

        elif mtype == "done":
            await on_done(context_id)

        elif mtype == "error":
            await on_error(context_id, str(msg.get("error") or "unknown"), msg.get("status_code"))