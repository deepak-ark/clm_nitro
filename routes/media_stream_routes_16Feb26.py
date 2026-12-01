# routes/media_stream_routes.py
import asyncio
import json
import re
import inspect
import uuid
from services.response_guard import clamp_llm_response
from typing import Dict, Optional, Set, List

import websockets
from fastapi import APIRouter, WebSocket, WebSocketDisconnect

from config import TTS_PROVIDER, SILENCE_THRESHOLD
from services.db_mysql import mark_attempt_responded
from services.connect_request_service import maybe_flag_connect_request
from services.remote_access_service import maybe_flag_remote_access
from datetime import datetime, timedelta

from conversation_store import calls_meta, register_call, set_status, add_msg, pop_call_custom_greeting

from services.openai_realtime import (
    open_openai_session,
    send_initial_greeting,
    has_hangup_intent,
    FAREWELL_TEXT,
    build_response_create_event,
)

from services.twilio_service import twilio_hangup_only

# Cartesia (only used when TTS_PROVIDER=cartesia)
try:
    from services.cartesia_tts import (
        open_cartesia_ws,
        send_generation as cartesia_send_generation,
        cancel_context as cartesia_cancel_context,
        receiver_loop as cartesia_receiver_loop,
    )
except Exception:
    open_cartesia_ws = None  # type: ignore
    cartesia_send_generation = None  # type: ignore
    cartesia_cancel_context = None  # type: ignore
    cartesia_receiver_loop = None  # type: ignore

router = APIRouter()
ULAW_SAMPLE_RATE = 8000

# -------------------------
# Helpers (module-level)
# -------------------------

REMOTE_ACCESS_PATTERNS = [
    ("remote access", re.compile(r"\bremote\s+access\b", re.I)),
    ("remote desktop", re.compile(r"\bremote\s+desktop\b", re.I)),
    ("remote support", re.compile(r"\bremote\s+support\b", re.I)),
    ("remote session", re.compile(r"\bremote\s+session\b", re.I)),
    ("remote control", re.compile(r"\bremote\s+control\b", re.I)),
    ("screen share", re.compile(r"\b(screen\s+share|share\s+screen|screen\s+sharing)\b", re.I)),
    ("anydesk", re.compile(r"\banydesk\b", re.I)),
    ("teamviewer", re.compile(r"\bteam\s*viewer\b", re.I)),
    ("ultraviewer", re.compile(r"\bultra\s*viewer\b", re.I)),
]


def _normalize_for_match(text: str) -> str:
    if not text:
        return ""
    t = text.lower()
    t = re.sub(r"[^a-z0-9\s]+", " ", t)
    t = " ".join(t.split())
    return t


def detect_remote_access_phrase(transcript: str) -> Optional[str]:
    t = _normalize_for_match(transcript or "")
    if not t:
        return None
    for label, rx in REMOTE_ACCESS_PATTERNS:
        if rx.search(t):
            return label
    return None


def _estimate_ulaw_seconds_from_b64(b64: str) -> float:
    """Estimate g711_ulaw duration from base64 length (no decode)."""
    if not b64:
        return 0.0
    n = len(b64)
    pad = 2 if b64.endswith("==") else 1 if b64.endswith("=") else 0
    byte_len = (n * 3) // 4 - pad
    if byte_len <= 0:
        return 0.0
    return float(byte_len) / float(ULAW_SAMPLE_RATE)


def _iso_minus_ms(iso_z: str, ms: int) -> str:
    s = (iso_z or "").strip()
    if s.endswith("Z"):
        s = s[:-1]
    try:
        dt = datetime.fromisoformat(s)
    except Exception:
        dt = datetime.utcnow()
    dt = dt - timedelta(milliseconds=ms)
    return dt.isoformat() + "Z"


NORMALIZED_FAREWELL = _normalize_for_match(FAREWELL_TEXT)
AI_FAREWELL_HINTS_NORM = [_normalize_for_match(x) for x in [
    "thank you for your time",
    "have a great day",
    "have a good day",
    "goodbye",
    "bye",
    "take care",
]]


@router.websocket("/media-stream")
async def media_stream(ws: WebSocket):
    await ws.accept()
    print("[WS] Twilio Media Stream connected")

    provider = (TTS_PROVIDER or "openai").strip().lower()
    use_cartesia = provider == "cartesia"
    print(f"[WS] TTS_PROVIDER={provider}")

    # --- WS clients ---
    openai_ws: Optional[websockets.WebSocketClientProtocol] = None
    openai_ready = asyncio.Event()

    cartesia_ws = None
    cartesia_rx_task: Optional[asyncio.Task] = None

    # --- Call identifiers ---
    call_sid: Optional[str] = None
    stream_sid: Optional[str] = None

    # --- States ---
    hangup_initiated = False
    user_requested_hangup = False
    greeting_sent = False  # prevent double greeting

    # Dedup: ensure we only store each AI response once
    finalized_ai_response_ids: Set[str] = set()

    # --- Buffers ---
    response_text_buffers: Dict[str, str] = {}
    cartesia_ctx_by_response_id: Dict[str, str] = {}
    current_openai_response_id: Optional[str] = None

    # --- Silence watcher ---
    SILENCE_SECONDS = float(SILENCE_THRESHOLD or 30)
    FINAL_WAIT_SECONDS = 10.0
    SILENCE_CLOSE_TEXT = "I couldn’t hear you, so I’m going to disconnect now. Goodbye."

    loop = asyncio.get_running_loop()
    silence_enabled = False
    last_user_activity_ts = 0.0

    # playout tracking
    ai_playout_deadline_ts = 0.0
    last_ai_end_ts = 0.0

    presence_prompt_sent = False
    presence_prompt_sent_ts = 0.0
    presence_check_in_progress = False
    presence_prompt_ai_done_ts = 0.0
    suppress_ai_farewell_until_ts = 0.0

    silence_task: Optional[asyncio.Task] = None
    hangup_task: Optional[asyncio.Task] = None

    # --- Cartesia state ---
    cartesia_send_lock = asyncio.Lock()
    cartesia_active_context_id: Optional[str] = None
    cartesia_text_buffer = ""
    cartesia_last_flush_ts = 0.0
    cancelled_contexts: Set[str] = set()

    async def _safe_twilio_hangup(cid: str, delay_sec: float = 0.0):
        if not cid:
            return
        if delay_sec > 0:
            await asyncio.sleep(delay_sec)
        try:
            result = twilio_hangup_only(cid)
            if inspect.iscoroutine(result):
                await result
            print(f"[HANGUP] twilio_hangup_only completed for {cid}")
        except Exception as e:
            print("[HANGUP] Error:", e)

    def _schedule_hangup_once(cid: str, delay_sec: float, reason: str):
        nonlocal hangup_task, hangup_initiated
        if not cid:
            return
        if hangup_task and not hangup_task.done():
            return
        hangup_initiated = True
        print(f"[HANGUP] Scheduling hangup in {delay_sec:.2f}s reason={reason}")
        hangup_task = asyncio.create_task(_safe_twilio_hangup(cid, delay_sec=delay_sec))

    def _delay_until_playout_end(extra: float = 0.35) -> float:
        now = loop.time()
        return max(0.0, ai_playout_deadline_ts - now) + extra

    def _estimate_speech_seconds(text: str) -> float:
        # ~160 wpm -> ~2.6 words/sec + startup buffer
        words = len(re.findall(r"[A-Za-z0-9]+", text or ""))
        return max(1.2, (words / 2.6) + 0.8)

    def _delay_for_text(text: str, extra: float = 0.4) -> float:
        # Cartesia often hasn't emitted first chunk yet when we decide to hangup.
        base = _delay_until_playout_end(extra)
        if use_cartesia:
            return max(base, _estimate_speech_seconds(text) + extra)
        return base

    async def _send_twilio_clear():
        nonlocal ai_playout_deadline_ts
        if not stream_sid:
            return
        try:
            await ws.send_text(json.dumps({"event": "clear", "streamSid": stream_sid}))
            ai_playout_deadline_ts = loop.time()
        except Exception:
            pass

    async def _cancel_cartesia():
        nonlocal cartesia_active_context_id, cartesia_text_buffer
        if not use_cartesia:
            return
        ctx = cartesia_active_context_id
        if ctx:
            cancelled_contexts.add(ctx)
            if cartesia_ws and cartesia_cancel_context:
                try:
                    await cartesia_cancel_context(cartesia_ws, ctx)
                except Exception:
                    pass
        cartesia_active_context_id = None
        cartesia_text_buffer = ""

    async def _force_ai_say_exact(text: str):
        if not openai_ws:
            return
        text = clamp_llm_response(text)
        try:
            await openai_ws.send(json.dumps({"type": "response.cancel"}))
        except Exception as e:
            print(f"[OPENAI] response.cancel failed (expected if none active): {e}")

        item = {
            "type": "conversation.item.create",
            "item": {
                "type": "message",
                "role": "user",
                "content": [{"type": "input_text", "text": (
                    "Say EXACTLY this one line, as natural speech. "
                    "Do not add anything before or after:\n\n" + text
                )}],
            },
        }
        await openai_ws.send(json.dumps(item))
        await openai_ws.send(json.dumps(build_response_create_event()))

    async def _ask_presence_once():
        nonlocal suppress_ai_farewell_until_ts, presence_check_in_progress
        suppress_ai_farewell_until_ts = loop.time() + 25.0
        presence_check_in_progress = True
        await _force_ai_say_exact("Hello? Are you there?")
        print("[SILENCE] Presence prompt requested")

    async def _force_ai_farewell():
        if not openai_ws:
            return
        try:
            await openai_ws.send(json.dumps({"type": "response.cancel"}))
        except Exception as e:
            print(f"[OPENAI] response.cancel failed (expected if none active): {e}")

        item = {
            "type": "conversation.item.create",
            "item": {
                "type": "message",
                "role": "user",
                "content": [{"type": "input_text", "text": (
                    "The caller wants to end the call now. "
                    "Say EXACTLY the following closing line as natural speech. "
                    "Do not add anything before or after.\n\n" + clamp_llm_response(FAREWELL_TEXT)
                )}],
            },
        }
        await openai_ws.send(json.dumps(item))
        await openai_ws.send(json.dumps(build_response_create_event()))
        print("[HANGUP] Forced AI farewell requested")

    async def _silence_watcher():
        nonlocal hangup_initiated, silence_enabled
        nonlocal last_user_activity_ts, last_ai_end_ts, ai_playout_deadline_ts
        nonlocal presence_prompt_sent, presence_prompt_sent_ts
        nonlocal presence_prompt_ai_done_ts, presence_check_in_progress
        nonlocal call_sid

        try:
            while True:
                await asyncio.sleep(0.25)
                if hangup_initiated or not call_sid or not silence_enabled:
                    continue

                now = loop.time()
                if now < (ai_playout_deadline_ts + 0.25):
                    continue

                idle_since = max(last_ai_end_ts, last_user_activity_ts)
                if idle_since <= 0.0:
                    idle_since = now
                    last_ai_end_ts = now

                if int(now * 4) % 8 == 0:
                    print(f"[SILENCE DEBUG] idle_for={(now - idle_since):.1f}s threshold={SILENCE_SECONDS}s presence_sent={presence_prompt_sent}")

                # Stage 1: presence prompt
                if not presence_prompt_sent:
                    if (now - idle_since) >= SILENCE_SECONDS:
                        presence_prompt_sent = True
                        presence_prompt_sent_ts = now
                        presence_prompt_ai_done_ts = 0.0
                        presence_check_in_progress = False
                        await _send_twilio_clear()
                        await _ask_presence_once()
                    continue

                # Stage 2: wait after prompt
                base_ts = presence_prompt_ai_done_ts or presence_prompt_sent_ts
                if (now - base_ts) < FINAL_WAIT_SECONDS:
                    continue

                # If user spoke since prompt, reset
                if last_user_activity_ts > base_ts:
                    presence_prompt_sent = False
                    presence_prompt_sent_ts = 0.0
                    presence_prompt_ai_done_ts = 0.0
                    presence_check_in_progress = False
                    continue

                print("[SILENCE] No user response -> hanging up")
                hangup_initiated = True
                await _send_twilio_clear()
                await _force_ai_say_exact(SILENCE_CLOSE_TEXT)
                _schedule_hangup_once(call_sid, _delay_for_text(SILENCE_CLOSE_TEXT, extra=0.4), "silence_timeout")
                return

        except asyncio.CancelledError:
            return
        except Exception as e:
            print("[SILENCE] watcher error:", e)

    async def _ensure_cartesia_connected():
        nonlocal cartesia_ws, cartesia_rx_task
        if not use_cartesia:
            return
        if cartesia_ws is not None:
            return
        if open_cartesia_ws is None or cartesia_receiver_loop is None:
            print("[CARTESIA] Cartesia module missing")
            return

        cartesia_ws = await open_cartesia_ws()
        print("[CARTESIA] Connected")

        async def _on_chunk(ctx_id: str, ulaw_b64: str, ulaw_len: int):
            nonlocal ai_playout_deadline_ts, last_ai_end_ts
            if not stream_sid or not ulaw_b64:
                return
            if ctx_id in cancelled_contexts:
                return

            now = loop.time()
            dur = float(ulaw_len) / float(ULAW_SAMPLE_RATE)
            ai_playout_deadline_ts = max(ai_playout_deadline_ts, now) + dur
            last_ai_end_ts = ai_playout_deadline_ts

            msg = {"event": "media", "streamSid": stream_sid, "media": {"payload": ulaw_b64}}
            await ws.send_text(json.dumps(msg))

        async def _on_done(ctx_id: str):
            return

        async def _on_error(ctx_id: str, err: str, status_code: Optional[int]):
            print(f"[CARTESIA] error ctx={ctx_id} status={status_code} err={err}")

        cartesia_rx_task = asyncio.create_task(
            cartesia_receiver_loop(cartesia_ws, _on_chunk, _on_done, _on_error)
        )

    def _should_flush_cartesia(buf: str) -> bool:
        if not buf:
            return False
        if len(buf) >= 180:
            return True
        if buf.endswith((".", "?", "!", "\n")):
            return True
        return False

    async def _cartesia_flush(force: bool = False):
        nonlocal cartesia_active_context_id, cartesia_text_buffer, cartesia_last_flush_ts
        if not use_cartesia or cartesia_ws is None or cartesia_send_generation is None:
            return

        txt = (cartesia_text_buffer or "").strip()
        if not txt:
            return

        now = loop.time()
        if not force and (now - cartesia_last_flush_ts) < 0.35 and len(txt) < 120:
            return

        if cartesia_active_context_id is None:
            cartesia_active_context_id = f"ctx-{uuid.uuid4().hex}"

        chunk = txt
        if len(chunk) > 320:
            chunk = chunk[:320]
            cut = chunk.rfind(" ")
            if cut > 120:
                chunk = chunk[:cut]

        cartesia_text_buffer = txt[len(chunk):].lstrip()
        cartesia_last_flush_ts = now

        async with cartesia_send_lock:
            await cartesia_send_generation(
                cartesia_ws, cartesia_active_context_id, chunk, continue_flag=True
            )

    def _extract_text_delta(evt: dict) -> Optional[str]:
        t = evt.get("type")
        if t in ("response.output_text.delta", "response.text.delta"):
            return evt.get("delta") or ""
        return None

    def _get_response_id(evt: dict) -> Optional[str]:
        rid = (evt.get("response_id") or "").strip()
        if rid:
            return rid
        rid2 = ((evt.get("response") or {}).get("id") or "").strip()
        return rid2 or None

    def _extract_text_done(evt: dict) -> Optional[str]:
        t = evt.get("type")
        if t in ("response.output_text.done", "response.text.done"):
            return evt.get("text") or evt.get("transcript") or ""
        return None

    async def twilio_to_openai():
        nonlocal openai_ws, call_sid, stream_sid, greeting_sent
        try:
            while True:
                msg = await ws.receive_text()
                data = json.loads(msg)
                event = data.get("event")

                if event == "start":
                    start = data.get("start", {})
                    call_sid = start.get("callSid")
                    stream_sid = start.get("streamSid")
                    print(f"[WS] START call_sid={call_sid} stream_sid={stream_sid}")

                    if call_sid and call_sid not in calls_meta:
                        register_call(call_sid, start.get("to") or start.get("from") or "", status="answered")

                    openai_ws = await open_openai_session()
                    openai_ready.set()

                    if use_cartesia:
                        await _ensure_cartesia_connected()

                    if not greeting_sent:
                        greeting_sent = True
                        custom = None
                        if call_sid:
                            try:
                                custom = pop_call_custom_greeting(call_sid)
                            except Exception:
                                custom = None
                        await send_initial_greeting(openai_ws, custom_greeting_text=custom)

                elif event == "media":
                    if not openai_ws or hangup_initiated:
                        continue
                    payload = data.get("media", {}).get("payload")
                    if payload:
                        await openai_ws.send(json.dumps({"type": "input_audio_buffer.append", "audio": payload}))

                elif event == "stop":
                    print("[WS] STOP")
                    return

        except WebSocketDisconnect:
            print("[WS] Twilio disconnected")
        except Exception as e:
            print("[WS] twilio_to_openai error:", e)

    async def openai_to_twilio():
        nonlocal last_user_activity_ts, hangup_initiated, user_requested_hangup
        nonlocal silence_enabled, last_ai_end_ts, ai_playout_deadline_ts
        nonlocal presence_check_in_progress, presence_prompt_ai_done_ts
        nonlocal suppress_ai_farewell_until_ts, presence_prompt_sent
        nonlocal cartesia_text_buffer, cartesia_active_context_id, current_openai_response_id

        awaiting_user_transcript = False
        pending_ai_texts: List[str] = []

        last_ai_saved_iso: Optional[str] = None
        last_ai_saved_mono: Optional[float] = None
        REORDER_WINDOW_SEC = 6.0

        await openai_ready.wait()
        if not openai_ws:
            print("[OPENAI] openai_ws missing after ready")
            return

        def _save_ai_text(text: str):
            nonlocal last_ai_saved_iso, last_ai_saved_mono, silence_enabled, last_ai_end_ts
            if not (text and call_sid):
                return
            ts_ai = datetime.utcnow().isoformat() + "Z"
            add_msg(call_sid, "ai", text, ts=ts_ai)
            last_ai_saved_iso = ts_ai
            last_ai_saved_mono = loop.time()
            now = loop.time()
            last_ai_end_ts = max(now, ai_playout_deadline_ts)
            if not silence_enabled:
                silence_enabled = True

        def _flush_pending_ai_after_human():
            nonlocal pending_ai_texts
            if not pending_ai_texts or not call_sid:
                return
            for txt in pending_ai_texts:
                _save_ai_text(txt)
            pending_ai_texts.clear()

        try:
            async for raw in openai_ws:
                evt = json.loads(raw)
                etype = evt.get("type")

                if etype == "error":
                    if evt.get("error", {}).get("code") == "response_cancel_not_active":
                        continue
                    print("[OPENAI ERROR]", evt)
                    continue

                # barge-in
                if etype == "input_audio_buffer.speech_started":
                    awaiting_user_transcript = True
                    last_user_activity_ts = loop.time()

                    if presence_prompt_sent:
                        # reset presence state on user speech
                        presence_prompt_sent = False
                        presence_prompt_sent_ts = 0.0
                        presence_prompt_ai_done_ts = 0.0
                        presence_check_in_progress = False

                    await _send_twilio_clear()
                    try:
                        await openai_ws.send(json.dumps({"type": "response.cancel"}))
                    except Exception as e:
                        print(f"[OPENAI] barge-in cancel failed: {e}")
                    await _cancel_cartesia()
                    continue

                # user transcript
                if etype == "conversation.item.input_audio_transcription.completed":
                    transcript = (evt.get("transcript") or "").strip()
                    awaiting_user_transcript = False

                    if transcript and transcript.upper() != "[NO_SPEECH]" and len(transcript) > 1 and call_sid:
                        last_user_activity_ts = loop.time()

                        ts_h = datetime.utcnow().isoformat() + "Z"
                        # If AI was saved just before this transcript event, backdate human slightly
                        try:
                            if last_ai_saved_iso and last_ai_saved_mono is not None:
                                if (loop.time() - last_ai_saved_mono) <= REORDER_WINDOW_SEC:
                                    ts_h = _iso_minus_ms(last_ai_saved_iso, 1)
                        except Exception:
                            pass

                        add_msg(call_sid, "human", transcript, ts=ts_h)
                        mark_attempt_responded(call_sid)

                        # Flag remote access / connect request (DB handled inside services)
                        try:
                            phone = (calls_meta.get(call_sid) or {}).get("phone") or ""
                            maybe_flag_remote_access(call_sid, phone, transcript)
                        except Exception as e:
                            print(f"[REMOTE_ACCESS] failed for {call_sid}: {e}")

                        try:
                            phone = (calls_meta.get(call_sid) or {}).get("phone") or ""
                            maybe_flag_connect_request(call_sid, phone, transcript)
                        except Exception as e:
                            print(f"[CONNECT_REQ] failed for {call_sid}: {e}")

                    # now that we have the user's turn saved, flush any AI that arrived early
                    _flush_pending_ai_after_human()

                    # hangup intent (ONLY here where transcript exists)
                    if transcript and has_hangup_intent(transcript) and not hangup_initiated:
                        user_requested_hangup = True
                        hangup_initiated = True
                        await _send_twilio_clear()
                        await _force_ai_farewell()
                        # ensure we don't cut before audio plays
                        if call_sid:
                            _schedule_hangup_once(call_sid, _delay_for_text(FAREWELL_TEXT, extra=0.4), "user_hangup")

                    continue

                # -----------------------------
                # OPENAI audio mode (non-cartesia)
                # -----------------------------
                if not use_cartesia:
                    if etype == "response.audio.delta":
                        b64 = evt.get("delta")
                        if b64 and stream_sid:
                            now = loop.time()
                            dur = _estimate_ulaw_seconds_from_b64(b64)
                            ai_playout_deadline_ts = max(ai_playout_deadline_ts, now) + dur
                            last_ai_end_ts = ai_playout_deadline_ts
                            await ws.send_text(json.dumps({
                                "event": "media",
                                "streamSid": stream_sid,
                                "media": {"payload": b64},
                            }))
                        continue

                    if etype == "response.audio_transcript.delta":
                        rid = (evt.get("response_id") or "r").strip()
                        response_text_buffers[rid] = response_text_buffers.get(rid, "") + (evt.get("delta") or "")
                        continue

                    if etype == "response.audio_transcript.done":
                        rid = (evt.get("response_id") or "r").strip()
                        full_text = (evt.get("transcript") or response_text_buffers.pop(rid, "") or "").strip()
                        if full_text and call_sid:
                            if rid in finalized_ai_response_ids:
                                continue
                            finalized_ai_response_ids.add(rid)

                            if awaiting_user_transcript:
                                pending_ai_texts.append(full_text)
                            else:
                                _save_ai_text(full_text)

                            # presence prompt completion timestamp
                            if presence_check_in_progress:
                                presence_prompt_ai_done_ts = max(loop.time(), ai_playout_deadline_ts)
                                presence_check_in_progress = False

                            # auto-hangup on farewell-ish AI message
                            if loop.time() >= suppress_ai_farewell_until_ts:
                                norm = _normalize_for_match(full_text)
                                farewell = (NORMALIZED_FAREWELL in norm) or any(h in norm for h in AI_FAREWELL_HINTS_NORM)
                                if farewell and not presence_prompt_sent and call_sid:
                                    _schedule_hangup_once(call_sid, _delay_for_text(full_text, extra=0.4), "ai_farewell")
                        continue

                    continue  # end non-cartesia mode

                # -----------------------------
                # CARTESIA text mode
                # -----------------------------
                if cartesia_ws is None:
                    await _ensure_cartesia_connected()

                td = _extract_text_delta(evt)
                if td:
                    rid = _get_response_id(evt) or current_openai_response_id
                    if not rid:
                        rid = f"r-{uuid.uuid4().hex}"
                    current_openai_response_id = rid

                    if rid not in cartesia_ctx_by_response_id:
                        cartesia_ctx_by_response_id[rid] = f"ctx-{uuid.uuid4().hex}"
                    cartesia_active_context_id = cartesia_ctx_by_response_id[rid]

                    # response_text_buffers[rid] = response_text_buffers.get(rid, "") + td

                    # cartesia_text_buffer += td
                    # if _should_flush_cartesia(cartesia_text_buffer):
                    #     await _cartesia_flush(force=True)
                    # else:
                    #     await _cartesia_flush(force=False)
                    # continue
                    response_text_buffers[rid] = response_text_buffers.get(rid, "") + td
                    continue

                done = _extract_text_done(evt)
                if done is not None:
                    rid = _get_response_id(evt) or current_openai_response_id
                    if not rid:
                        rid = f"r-{uuid.uuid4().hex}"
                    current_openai_response_id = rid

                    if rid in finalized_ai_response_ids:
                        continue
                    finalized_ai_response_ids.add(rid)

                    # Build full response text, clamp it, then send to Cartesia ONCE
                    full_text = (response_text_buffers.pop(rid, "") or done or "").strip()
                    final_text = clamp_llm_response(full_text)

                    # Optional: cost audit log
                    if full_text and len(full_text.split()) > len(final_text.split()):
                        print("[GUARD] Response clamped:", len(full_text.split()), "→", len(final_text.split()))

                    # Ensure Cartesia connected + choose context for this response
                    if cartesia_ws is None:
                        await _ensure_cartesia_connected()

                    ctx = cartesia_ctx_by_response_id.get(rid)
                    if not ctx:
                        ctx = f"ctx-{uuid.uuid4().hex}"
                        cartesia_ctx_by_response_id[rid] = ctx
                    cartesia_active_context_id = ctx

                    # Send clamped output to Cartesia once (no streaming)
                    async with cartesia_send_lock:
                        await cartesia_send_generation(cartesia_ws, ctx, final_text, continue_flag=False)

                    # Save transcript to DB/memory (store what user hears)
                    if final_text and call_sid:
                        if awaiting_user_transcript:
                            pending_ai_texts.append(final_text)
                        else:
                            _save_ai_text(final_text)

                        if presence_check_in_progress:
                            presence_prompt_ai_done_ts = max(loop.time(), ai_playout_deadline_ts)
                            presence_check_in_progress = False

                        # auto-hangup on farewell-ish AI message
                        if loop.time() >= suppress_ai_farewell_until_ts:
                            norm = _normalize_for_match(final_text)
                            farewell = (NORMALIZED_FAREWELL in norm) or any(h in norm for h in AI_FAREWELL_HINTS_NORM)
                            if farewell and not presence_prompt_sent and call_sid:
                                _schedule_hangup_once(call_sid, _delay_for_text(final_text, extra=0.4), "ai_farewell")

                        if user_requested_hangup and call_sid:
                            _schedule_hangup_once(call_sid, _delay_for_text(FAREWELL_TEXT, extra=0.4), "user_hangup")

                    # cleanup
                    cartesia_ctx_by_response_id.pop(rid, None)
                    cartesia_active_context_id = None
                    cartesia_text_buffer = ""
                    continue


                # Fallback: sometimes OpenAI emits response.done without text.done
                if etype == "response.done":
                    rid = _get_response_id(evt) or current_openai_response_id
                    if rid and rid not in finalized_ai_response_ids and call_sid:
                        txt = (response_text_buffers.get(rid) or "").strip()
                        if txt:
                            finalized_ai_response_ids.add(rid)
                            response_text_buffers.pop(rid, None)
                            cartesia_ctx_by_response_id.pop(rid, None)

                            if awaiting_user_transcript:
                                pending_ai_texts.append(txt)
                            else:
                                _save_ai_text(txt)

                            # if it looks like farewell, delay hangup based on text (prevents “console only” goodbye)
                            if loop.time() >= suppress_ai_farewell_until_ts:
                                norm = _normalize_for_match(txt)
                                farewell = (NORMALIZED_FAREWELL in norm) or any(h in norm for h in AI_FAREWELL_HINTS_NORM)
                                if farewell and not presence_prompt_sent and call_sid:
                                    _schedule_hangup_once(call_sid, _delay_for_text(txt, extra=0.4), "ai_farewell")

        except Exception as e:
            print("[OPENAI] openai_to_twilio error:", e)

    silence_task = asyncio.create_task(_silence_watcher())

    try:
        await asyncio.gather(twilio_to_openai(), openai_to_twilio())
    finally:
        if silence_task and not silence_task.done():
            silence_task.cancel()
        if cartesia_rx_task and not cartesia_rx_task.done():
            cartesia_rx_task.cancel()

        try:
            if openai_ws:
                await openai_ws.close()
        except Exception:
            pass
        try:
            if cartesia_ws:
                await cartesia_ws.close()
        except Exception:
            pass

        if call_sid:
            set_status(call_sid, "completed")

    print("[WS] Media stream session finished")
