# # routes/media_stream_routes.py
# import asyncio
# import inspect
# import json
# import re
# import uuid
# from datetime import datetime, timedelta
# from typing import Dict, List, Optional, Set

# import websockets
# from fastapi import APIRouter, WebSocket, WebSocketDisconnect

# from config import SILENCE_THRESHOLD, TTS_PROVIDER
# # from conversation_store import add_msg, calls_meta, pop_call_custom_greeting, register_call
# from conversation_store import add_msg, calls_meta, pop_call_custom_greeting, pop_call_runtime_context, register_call
# from services.connect_request_service import maybe_flag_connect_request
# from services.db_mysql import mark_attempt_responded, update_call_status_in_db, update_queue_from_twilio_status
# from services.openai_realtime import (
#     FAREWELL_TEXT,
#     build_response_create_event,
#     has_hangup_intent,
#     open_openai_session,
#     send_initial_greeting,
# )
# from services.remote_access_service import maybe_flag_remote_access
# from services.response_guard import clamp_llm_response
# from services.twilio_service import twilio_hangup_only
# from services.user_transcript_guard import clean_user_transcript, is_meaningful_user_transcript

# # Cartesia (only used when TTS_PROVIDER=cartesia)
# try:
#     from services.cartesia_tts import (
#         cancel_context as cartesia_cancel_context,
#         open_cartesia_ws,
#         receiver_loop as cartesia_receiver_loop,
#         send_generation as cartesia_send_generation,
#     )
# except Exception:
#     open_cartesia_ws = None  # type: ignore
#     cartesia_send_generation = None  # type: ignore
#     cartesia_cancel_context = None  # type: ignore
#     cartesia_receiver_loop = None  # type: ignore

# router = APIRouter()
# ULAW_SAMPLE_RATE = 8000

# # -------------------------
# # Helpers (module-level)
# # -------------------------

# REMOTE_ACCESS_PATTERNS = [
#     ("remote access", re.compile(r"\bremote\s+access\b", re.I)),
#     ("remote desktop", re.compile(r"\bremote\s+desktop\b", re.I)),
#     ("remote support", re.compile(r"\bremote\s+support\b", re.I)),
#     ("remote session", re.compile(r"\bremote\s+session\b", re.I)),
#     ("remote control", re.compile(r"\bremote\s+control\b", re.I)),
#     ("screen share", re.compile(r"\b(screen\s+share|share\s+screen|screen\s+sharing)\b", re.I)),
#     ("anydesk", re.compile(r"\banydesk\b", re.I)),
#     ("teamviewer", re.compile(r"\bteam\s*viewer\b", re.I)),
#     ("ultraviewer", re.compile(r"\bultra\s*viewer\b", re.I)),
# ]


# def _normalize_for_match(text: str) -> str:
#     if not text:
#         return ""
#     t = text.lower()
#     t = re.sub(r"[^a-z0-9\s]+", " ", t)
#     t = " ".join(t.split())
#     return t


# def detect_remote_access_phrase(transcript: str) -> Optional[str]:
#     t = _normalize_for_match(transcript or "")
#     if not t:
#         return None
#     for label, rx in REMOTE_ACCESS_PATTERNS:
#         if rx.search(t):
#             return label
#     return None


# HALLUCINATION_PHRASES = {
#     "it's not your life",
#     "oh, i love this one",
#     "thank you.",
#     "thank you",
#     "thanks for watching",
#     "amara.org",
#     "subtitle by",
#     "subtitles by",
# }


# def is_hallucination(text: str) -> bool:
#     """Check if the text is a known Whisper hallucination."""
#     if not text:
#         return False
#     t = _normalize_for_match(text)
#     if t in HALLUCINATION_PHRASES:
#         return True
#     if t.startswith("thank you") and len(t) < 15:
#         return True
#     return False


# def _estimate_ulaw_seconds_from_b64(b64: str) -> float:
#     """Estimate g711_ulaw duration from base64 length (no decode)."""
#     if not b64:
#         return 0.0
#     n = len(b64)
#     pad = 2 if b64.endswith("==") else 1 if b64.endswith("=") else 0
#     byte_len = (n * 3) // 4 - pad
#     if byte_len <= 0:
#         return 0.0
#     return float(byte_len) / float(ULAW_SAMPLE_RATE)


# def _iso_minus_ms(iso_z: str, ms: int) -> str:
#     s = (iso_z or "").strip()
#     if s.endswith("Z"):
#         s = s[:-1]
#     try:
#         dt = datetime.fromisoformat(s)
#     except Exception:
#         dt = datetime.utcnow()
#     dt = dt - timedelta(milliseconds=ms)
#     return dt.isoformat() + "Z"


# NORMALIZED_FAREWELL = _normalize_for_match(FAREWELL_TEXT)
# AI_FAREWELL_HINTS_NORM = [_normalize_for_match(x) for x in [
#     "thank you for your time",
#     "have a great day",
#     "have a good day",
#     "goodbye",
#     "bye",
#     "take care",
# ]]


# @router.websocket("/media-stream")
# async def media_stream(ws: WebSocket):
#     await ws.accept()
#     print("[WS] Twilio Media Stream connected")

#     provider = (TTS_PROVIDER or "openai").strip().lower()
#     use_cartesia = provider == "cartesia"
#     print(f"[WS] TTS_PROVIDER={provider}")

#     # --- WS clients ---
#     openai_ws: Optional[websockets.WebSocketClientProtocol] = None
#     openai_ready = asyncio.Event()

#     cartesia_ws = None
#     cartesia_rx_task: Optional[asyncio.Task] = None

#     # --- Call identifiers ---
#     call_sid: Optional[str] = None
#     stream_sid: Optional[str] = None

#     # --- States ---
#     hangup_initiated = False
#     user_requested_hangup = False
#     greeting_sent = False  # prevent double greeting

#     # --- Intro gate ---
#     intro_in_progress = False
#     intro_completed = False
#     intro_accept_user_after_ts = 0.0
#     intro_cartesia_ctx_id: Optional[str] = None

#     # If we force "Say EXACTLY ..." we should NOT clamp that next AI response
#     bypass_clamp_next_response = False

#     # Dedup: ensure we only store each AI response once
#     finalized_ai_response_ids: Set[str] = set()

#     # --- Buffers ---
#     response_text_buffers: Dict[str, str] = {}
#     cartesia_ctx_by_response_id: Dict[str, str] = {}
#     current_openai_response_id: Optional[str] = None

#     # --- Silence watcher ---
#     SILENCE_SECONDS = float(SILENCE_THRESHOLD or 30)
#     FINAL_WAIT_SECONDS = 10.0
#     SILENCE_CLOSE_TEXT = "I couldn’t hear you, so I’m going to disconnect now. Goodbye."

#     loop = asyncio.get_running_loop()
#     silence_enabled = False
#     last_user_activity_ts = 0.0

#     # playout tracking
#     ai_playout_deadline_ts = 0.0
#     last_ai_end_ts = 0.0

#     presence_prompt_sent = False
#     presence_prompt_sent_ts = 0.0
#     presence_check_in_progress = False
#     presence_prompt_ai_done_ts = 0.0
#     suppress_ai_farewell_until_ts = 0.0

#     silence_task: Optional[asyncio.Task] = None
#     hangup_task: Optional[asyncio.Task] = None

#     # --- Cartesia state ---
#     cartesia_send_lock = asyncio.Lock()
#     cartesia_active_context_id: Optional[str] = None
#     cartesia_text_buffer = ""
#     cartesia_last_flush_ts = 0.0
#     cancelled_contexts: Set[str] = set()

#     async def _safe_twilio_hangup(cid: str, delay_sec: float = 0.0):
#         if not cid:
#             return
#         if delay_sec > 0:
#             await asyncio.sleep(delay_sec)
#         try:
#             result = twilio_hangup_only(cid)
#             if inspect.iscoroutine(result):
#                 await result
#             print(f"[HANGUP] twilio_hangup_only completed for {cid}")
#         except Exception as e:
#             print("[HANGUP] Error:", e)

#     def _schedule_hangup_once(cid: str, delay_sec: float, reason: str):
#         nonlocal hangup_task, hangup_initiated
#         if not cid:
#             return
#         if hangup_task and not hangup_task.done():
#             return
#         hangup_initiated = True
#         print(f"[HANGUP] Scheduling hangup in {delay_sec:.2f}s reason={reason}")
#         hangup_task = asyncio.create_task(_safe_twilio_hangup(cid, delay_sec=delay_sec))

#     def _delay_until_playout_end(extra: float = 0.35) -> float:
#         now = loop.time()
#         return max(0.0, ai_playout_deadline_ts - now) + extra

#     def _estimate_speech_seconds(text: str) -> float:
#         words = len(re.findall(r"[A-Za-z0-9]+", text or ""))
#         return max(1.2, (words / 2.6) + 0.8)

#     def _delay_for_text(text: str, extra: float = 0.4) -> float:
#         base = _delay_until_playout_end(extra)
#         if use_cartesia:
#             return max(base, _estimate_speech_seconds(text) + extra)
#         return base

#     async def _send_twilio_clear():
#         nonlocal ai_playout_deadline_ts
#         if not stream_sid:
#             return
#         try:
#             await ws.send_text(json.dumps({"event": "clear", "streamSid": stream_sid}))
#             ai_playout_deadline_ts = loop.time()
#         except Exception:
#             pass

#     async def _cancel_cartesia():
#         nonlocal cartesia_active_context_id, cartesia_text_buffer
#         if not use_cartesia:
#             return
#         ctx = cartesia_active_context_id
#         if ctx:
#             cancelled_contexts.add(ctx)
#             if cartesia_ws and cartesia_cancel_context:
#                 try:
#                     await cartesia_cancel_context(cartesia_ws, ctx)
#                 except Exception:
#                     pass
#         cartesia_active_context_id = None
#         cartesia_text_buffer = ""

#     async def _force_ai_say_exact(text: str):
#         nonlocal bypass_clamp_next_response
#         if not openai_ws:
#             return

#         # In Cartesia mode, preserve exact line for what gets spoken.
#         if use_cartesia:
#             bypass_clamp_next_response = True
#             exact_text = text
#         else:
#             exact_text = clamp_llm_response(text)

#         try:
#             await openai_ws.send(json.dumps({"type": "response.cancel"}))
#         except Exception as e:
#             print(f"[OPENAI] response.cancel failed (expected if none active): {e}")

#         item = {
#             "type": "conversation.item.create",
#             "item": {
#                 "type": "message",
#                 "role": "user",
#                 "content": [{"type": "input_text", "text": (
#                     "Say EXACTLY this one line, as natural speech. "
#                     "Do not add anything before or after:\n\n" + exact_text
#                 )}],
#             },
#         }
#         await openai_ws.send(json.dumps(item))
#         await openai_ws.send(json.dumps(build_response_create_event()))

#     async def _ask_presence_once():
#         nonlocal suppress_ai_farewell_until_ts, presence_check_in_progress
#         suppress_ai_farewell_until_ts = loop.time() + 25.0
#         presence_check_in_progress = True
#         await _force_ai_say_exact("Hello? Are you there?")
#         print("[SILENCE] Presence prompt requested")

#     async def _force_ai_farewell():
#         nonlocal bypass_clamp_next_response
#         if not openai_ws:
#             return

#         bypass_clamp_next_response = True

#         try:
#             await openai_ws.send(json.dumps({"type": "response.cancel"}))
#         except Exception as e:
#             print(f"[OPENAI] response.cancel failed (expected if none active): {e}")

#         item = {
#             "type": "conversation.item.create",
#             "item": {
#                 "type": "message",
#                 "role": "user",
#                 "content": [{"type": "input_text", "text": (
#                     "The caller wants to end the call now. "
#                     "Say EXACTLY the following closing line as natural speech. "
#                     "Do not add anything before or after.\n\n" + clamp_llm_response(FAREWELL_TEXT)
#                 )}],
#             },
#         }
#         await openai_ws.send(json.dumps(item))
#         await openai_ws.send(json.dumps(build_response_create_event()))
#         print("[HANGUP] Forced AI farewell requested")

#     async def _silence_watcher():
#         nonlocal hangup_initiated, silence_enabled
#         nonlocal last_user_activity_ts, last_ai_end_ts, ai_playout_deadline_ts
#         nonlocal presence_prompt_sent, presence_prompt_sent_ts
#         nonlocal presence_prompt_ai_done_ts, presence_check_in_progress
#         nonlocal call_sid

#         try:
#             while True:
#                 await asyncio.sleep(0.25)
#                 if hangup_initiated or not call_sid or not silence_enabled:
#                     continue

#                 now = loop.time()
#                 if now < (ai_playout_deadline_ts + 0.25):
#                     continue

#                 idle_since = max(last_ai_end_ts, last_user_activity_ts)
#                 if idle_since <= 0.0:
#                     idle_since = now
#                     last_ai_end_ts = now

#                 if int(now * 4) % 8 == 0:
#                     print(
#                         f"[SILENCE DEBUG] idle_for={(now - idle_since):.1f}s "
#                         f"threshold={SILENCE_SECONDS}s presence_sent={presence_prompt_sent}"
#                     )

#                 if not presence_prompt_sent:
#                     if (now - idle_since) >= SILENCE_SECONDS:
#                         presence_prompt_sent = True
#                         presence_prompt_sent_ts = now
#                         presence_prompt_ai_done_ts = 0.0
#                         presence_check_in_progress = False
#                         await _send_twilio_clear()
#                         await _ask_presence_once()
#                     continue

#                 base_ts = presence_prompt_ai_done_ts or presence_prompt_sent_ts
#                 if (now - base_ts) < FINAL_WAIT_SECONDS:
#                     continue

#                 if last_user_activity_ts > base_ts:
#                     presence_prompt_sent = False
#                     presence_prompt_sent_ts = 0.0
#                     presence_prompt_ai_done_ts = 0.0
#                     presence_check_in_progress = False
#                     continue

#                 print("[SILENCE] No user response -> hanging up")
#                 hangup_initiated = True
#                 await _send_twilio_clear()
#                 await _force_ai_say_exact(SILENCE_CLOSE_TEXT)
#                 _schedule_hangup_once(call_sid, _delay_for_text(SILENCE_CLOSE_TEXT, extra=0.4), "silence_timeout")
#                 return

#         except asyncio.CancelledError:
#             return
#         except Exception as e:
#             print("[SILENCE] watcher error:", e)

#     async def _ensure_cartesia_connected():
#         nonlocal cartesia_ws, cartesia_rx_task
#         nonlocal intro_completed, intro_accept_user_after_ts, intro_cartesia_ctx_id
#         if not use_cartesia:
#             return
#         if cartesia_ws is not None:
#             return
#         if open_cartesia_ws is None or cartesia_receiver_loop is None:
#             print("[CARTESIA] Cartesia module missing")
#             return

#         cartesia_ws = await open_cartesia_ws()
#         print("[CARTESIA] Connected")

#         async def _on_chunk(ctx_id: str, ulaw_b64: str, ulaw_len: int):
#             nonlocal ai_playout_deadline_ts, last_ai_end_ts
#             if not stream_sid or not ulaw_b64:
#                 return
#             if ctx_id in cancelled_contexts:
#                 return

#             now = loop.time()
#             dur = float(ulaw_len) / float(ULAW_SAMPLE_RATE)
#             ai_playout_deadline_ts = max(ai_playout_deadline_ts, now) + dur
#             last_ai_end_ts = ai_playout_deadline_ts

#             msg = {"event": "media", "streamSid": stream_sid, "media": {"payload": ulaw_b64}}
#             try:
#                 await ws.send_text(json.dumps(msg))
#             except WebSocketDisconnect:
#                 return
#             except Exception as e:
#                 print("[WS] _on_chunk send failed:", e)
#                 return

#         async def _on_done(ctx_id: str):
#             nonlocal cartesia_active_context_id
#             nonlocal intro_completed, intro_accept_user_after_ts, intro_cartesia_ctx_id

#             if cartesia_active_context_id == ctx_id:
#                 cartesia_active_context_id = None

#             if intro_cartesia_ctx_id == ctx_id and not intro_completed:
#                 intro_completed = True
#                 intro_accept_user_after_ts = max(loop.time(), ai_playout_deadline_ts) + 0.35
#                 intro_cartesia_ctx_id = None
#                 print("[INTRO] Initial greeting playback finished; caller audio is now enabled")

#         async def _on_error(ctx_id: str, err: str, status_code: Optional[int]):
#             print(f"[CARTESIA] error ctx={ctx_id} status={status_code} err={err}")

#         cartesia_rx_task = asyncio.create_task(
#             cartesia_receiver_loop(cartesia_ws, _on_chunk, _on_done, _on_error)
#         )

#     def _extract_text_delta(evt: dict) -> Optional[str]:
#         t = evt.get("type")
#         if t in ("response.output_text.delta", "response.text.delta"):
#             return evt.get("delta") or ""
#         return None

#     def _get_response_id(evt: dict) -> Optional[str]:
#         rid = (evt.get("response_id") or "").strip()
#         if rid:
#             return rid
#         rid2 = ((evt.get("response") or {}).get("id") or "").strip()
#         return rid2 or None

#     def _extract_text_done(evt: dict) -> Optional[str]:
#         t = evt.get("type")
#         if t in ("response.output_text.done", "response.text.done"):
#             return evt.get("text") or evt.get("transcript") or ""
#         return None

#     async def twilio_to_openai():
#         nonlocal openai_ws, call_sid, stream_sid, greeting_sent
#         nonlocal intro_in_progress, intro_completed, intro_accept_user_after_ts, intro_cartesia_ctx_id
#         nonlocal cartesia_ws, hangup_initiated

#         try:
#             while True:
#                 msg = await ws.receive_text()
#                 data = json.loads(msg)
#                 event = data.get("event")

#                 if event == "start":
#                     start = data.get("start", {})
#                     call_sid = start.get("callSid")
#                     stream_sid = start.get("streamSid")
#                     print(f"[WS] START call_sid={call_sid} stream_sid={stream_sid}")

#                     if call_sid and call_sid not in calls_meta:
#                         register_call(call_sid, start.get("to") or start.get("from") or "", status="answered")

#                     runtime_context = None
#                     if call_sid:
#                         try:
#                             runtime_context = pop_call_runtime_context(call_sid)
#                         except Exception:
#                             runtime_context = None

#                     openai_ws = await open_openai_session(
#                         custom_instructions=(runtime_context or {}).get("instructions")
#                     )
#                     openai_ready.set()

#                     if not greeting_sent:
#                         greeting_sent = True
#                         intro_in_progress = True
#                         intro_completed = False
#                         intro_accept_user_after_ts = 0.0
#                         intro_cartesia_ctx_id = None

#                         custom = None
#                         opening_question = None
#                         auto_advance_after_greeting = False

#                         if runtime_context and runtime_context.get("greeting_text"):
#                             custom = runtime_context.get("greeting_text")
#                             opening_question = runtime_context.get("opening_question")
#                             auto_advance_after_greeting = bool(
#                                 runtime_context.get("auto_advance_after_greeting")
#                             )
#                         elif call_sid:
#                             try:
#                                 custom = pop_call_custom_greeting(call_sid)
#                             except Exception:
#                                 custom = None

#                         await send_initial_greeting(
#                             openai_ws,
#                             custom_greeting_text=custom,
#                             auto_advance_after_greeting=auto_advance_after_greeting,
#                             opening_question=opening_question,
#                         )

#                 elif event == "media":
#                     if not openai_ws or hangup_initiated:
#                         continue

#                     # Ignore everything caller says until intro is fully finished
#                     if not intro_completed or loop.time() < intro_accept_user_after_ts:
#                         continue

#                     payload = data.get("media", {}).get("payload")
#                     if payload:
#                         await openai_ws.send(json.dumps({
#                             "type": "input_audio_buffer.append",
#                             "audio": payload
#                         }))

#                 elif event == "stop":
#                     print("[WS] STOP")
#                     hangup_initiated = True

#                     try:
#                         if openai_ws:
#                             await openai_ws.close()
#                     except Exception:
#                         pass

#                     try:
#                         if cartesia_ws:
#                             await cartesia_ws.close()
#                     except Exception:
#                         pass

#                     return

#         except WebSocketDisconnect:
#             print("[WS] Twilio disconnected")
#         except Exception as e:
#             print("[WS] twilio_to_openai error:", e)

#     async def openai_to_twilio():
#         nonlocal last_user_activity_ts, hangup_initiated, user_requested_hangup
#         nonlocal silence_enabled, last_ai_end_ts, ai_playout_deadline_ts
#         nonlocal presence_check_in_progress, presence_prompt_ai_done_ts
#         nonlocal suppress_ai_farewell_until_ts, presence_prompt_sent
#         nonlocal presence_prompt_sent_ts
#         nonlocal bypass_clamp_next_response
#         nonlocal cartesia_text_buffer, cartesia_active_context_id, current_openai_response_id
#         nonlocal intro_in_progress, intro_completed, intro_accept_user_after_ts, intro_cartesia_ctx_id

#         awaiting_user_transcript = False
#         pending_ai_texts: List[str] = []

#         last_ai_saved_iso: Optional[str] = None
#         last_ai_saved_mono: Optional[float] = None
#         REORDER_WINDOW_SEC = 6.0

#         await openai_ready.wait()
#         if not openai_ws:
#             print("[OPENAI] openai_ws missing after ready")
#             return

#         def _save_ai_text(text: str):
#             nonlocal last_ai_saved_iso, last_ai_saved_mono, silence_enabled, last_ai_end_ts
#             if not (text and call_sid):
#                 return
#             ts_ai = datetime.utcnow().isoformat() + "Z"
#             add_msg(call_sid, "ai", text, ts=ts_ai)
#             last_ai_saved_iso = ts_ai
#             last_ai_saved_mono = loop.time()
#             now = loop.time()
#             last_ai_end_ts = max(now, ai_playout_deadline_ts)
#             if not silence_enabled:
#                 silence_enabled = True

#         def _flush_pending_ai_after_human():
#             nonlocal pending_ai_texts
#             if not pending_ai_texts or not call_sid:
#                 return
#             for txt in pending_ai_texts:
#                 _save_ai_text(txt)
#             pending_ai_texts.clear()

#         try:
#             async for raw in openai_ws:
#                 evt = json.loads(raw)
#                 etype = evt.get("type")

#                 if etype == "error":
#                     if evt.get("error", {}).get("code") == "response_cancel_not_active":
#                         continue
#                     print("[OPENAI ERROR]", evt)
#                     continue

#                 # barge-in
#                 if etype == "input_audio_buffer.speech_started":
#                     # Ignore user speech completely until intro is over
#                     if not intro_completed or loop.time() < intro_accept_user_after_ts:
#                         continue

#                     awaiting_user_transcript = True
#                     last_user_activity_ts = loop.time()

#                     if presence_prompt_sent:
#                         presence_prompt_sent = False
#                         presence_prompt_sent_ts = 0.0
#                         presence_prompt_ai_done_ts = 0.0
#                         presence_check_in_progress = False

#                     await _send_twilio_clear()
#                     try:
#                         await openai_ws.send(json.dumps({"type": "response.cancel"}))
#                     except Exception as e:
#                         print(f"[OPENAI] barge-in cancel failed: {e}")
#                     await _cancel_cartesia()
#                     continue

#                 # user transcript
#                 if etype == "conversation.item.input_audio_transcription.completed":
#                     if not intro_completed or loop.time() < intro_accept_user_after_ts:
#                         continue

#                     raw_transcript = (evt.get("transcript") or "").strip()

#                     if is_hallucination(raw_transcript):
#                         print(f"[HALLUCINATION IGNORED] {raw_transcript}")
#                         continue

#                     awaiting_user_transcript = False

#                     transcript = clean_user_transcript(raw_transcript)

#                     # Always count as activity (prevents silence watcher hangups),
#                     # but do NOT necessarily save it as meaningful.
#                     if transcript and transcript.upper() != "[NO_SPEECH]" and len(transcript) > 1:
#                         last_user_activity_ts = loop.time()

#                     # Stricter filter if AI audio is still playing
#                     during_ai = loop.time() < (ai_playout_deadline_ts + 0.25)

#                     accepted_human = False
#                     if call_sid and is_meaningful_user_transcript(transcript, during_ai=during_ai):
#                         accepted_human = True

#                         ts_h = datetime.utcnow().isoformat() + "Z"
#                         # If AI was saved just before this transcript event, backdate human slightly
#                         try:
#                             if last_ai_saved_iso and last_ai_saved_mono is not None:
#                                 if (loop.time() - last_ai_saved_mono) <= REORDER_WINDOW_SEC:
#                                     ts_h = _iso_minus_ms(last_ai_saved_iso, 1)
#                         except Exception:
#                             pass

#                         add_msg(call_sid, "human", transcript, ts=ts_h)
#                         mark_attempt_responded(call_sid)

#                         try:
#                             phone = (calls_meta.get(call_sid) or {}).get("phone") or ""
#                             maybe_flag_remote_access(call_sid, phone, transcript)
#                         except Exception as e:
#                             print(f"[REMOTE_ACCESS] failed for {call_sid}: {e}")

#                         try:
#                             phone = (calls_meta.get(call_sid) or {}).get("phone") or ""
#                             maybe_flag_connect_request(call_sid, phone, transcript)
#                         except Exception as e:
#                             print(f"[CONNECT_REQ] failed for {call_sid}: {e}")

#                     # Flush pending AI ONLY after real user turn
#                     if accepted_human:
#                         _flush_pending_ai_after_human()

#                         # hangup intent (ONLY for meaningful transcript)
#                         if has_hangup_intent(transcript) and not hangup_initiated:
#                             user_requested_hangup = True
#                             hangup_initiated = True
#                             await _send_twilio_clear()
#                             await _force_ai_farewell()
#                             if call_sid:
#                                 _schedule_hangup_once(
#                                     call_sid,
#                                     _delay_for_text(FAREWELL_TEXT, extra=0.4),
#                                     "user_hangup"
#                                 )

#                     continue

#                 # -----------------------------
#                 # OPENAI audio mode (non-cartesia)
#                 # -----------------------------
#                 if not use_cartesia:
#                     if etype == "response.audio.delta":
#                         b64 = evt.get("delta")
#                         if b64 and stream_sid:
#                             now = loop.time()
#                             dur = _estimate_ulaw_seconds_from_b64(b64)
#                             ai_playout_deadline_ts = max(ai_playout_deadline_ts, now) + dur
#                             last_ai_end_ts = ai_playout_deadline_ts
#                             await ws.send_text(json.dumps({
#                                 "event": "media",
#                                 "streamSid": stream_sid,
#                                 "media": {"payload": b64},
#                             }))
#                         continue

#                     if etype == "response.audio_transcript.delta":
#                         rid = (evt.get("response_id") or "r").strip()
#                         response_text_buffers[rid] = response_text_buffers.get(rid, "") + (evt.get("delta") or "")
#                         continue

#                     if etype == "response.audio_transcript.done":
#                         rid = (evt.get("response_id") or "r").strip()
#                         full_text = (evt.get("transcript") or response_text_buffers.pop(rid, "") or "").strip()
#                         if full_text and call_sid:
#                             if rid in finalized_ai_response_ids:
#                                 continue
#                             finalized_ai_response_ids.add(rid)

#                             if awaiting_user_transcript:
#                                 pending_ai_texts.append(full_text)
#                             else:
#                                 _save_ai_text(full_text)

#                             if presence_check_in_progress:
#                                 presence_prompt_ai_done_ts = max(loop.time(), ai_playout_deadline_ts)
#                                 presence_check_in_progress = False

#                             if loop.time() >= suppress_ai_farewell_until_ts:
#                                 norm = _normalize_for_match(full_text)
#                                 farewell = (NORMALIZED_FAREWELL in norm) or any(
#                                     h in norm for h in AI_FAREWELL_HINTS_NORM
#                                 )
#                                 if farewell and not presence_prompt_sent and call_sid:
#                                     _schedule_hangup_once(
#                                         call_sid,
#                                         _delay_for_text(full_text, extra=0.4),
#                                         "ai_farewell"
#                                     )
#                         continue

#                     if etype == "response.done":
#                         rid = _get_response_id(evt) or current_openai_response_id
#                         if rid and rid not in finalized_ai_response_ids and call_sid:
#                             raw_text = (response_text_buffers.pop(rid, "") or "").strip()
#                             if raw_text:
#                                 finalized_ai_response_ids.add(rid)
#                                 if awaiting_user_transcript:
#                                     pending_ai_texts.append(raw_text)
#                                 else:
#                                     _save_ai_text(raw_text)

#                         # IMPORTANT:
#                         # unlock caller audio only after response.done + playout buffer,
#                         # not on transcript/text completion.
#                         if intro_in_progress and not intro_completed:
#                             intro_in_progress = False
#                             intro_completed = True
#                             intro_accept_user_after_ts = max(loop.time(), ai_playout_deadline_ts) + 0.35
#                             print("[INTRO] Initial greeting playback finished; caller audio is now enabled")

#                         continue

#                     continue  # end non-cartesia mode

#                 # -----------------------------
#                 # CARTESIA text mode
#                 # -----------------------------
#                 if cartesia_ws is None:
#                     await _ensure_cartesia_connected()

#                 td = _extract_text_delta(evt)
#                 if td:
#                     rid = _get_response_id(evt) or current_openai_response_id
#                     if not rid:
#                         rid = f"r-{uuid.uuid4().hex}"
#                     current_openai_response_id = rid

#                     if rid not in cartesia_ctx_by_response_id:
#                         cartesia_ctx_by_response_id[rid] = f"ctx-{uuid.uuid4().hex}"
#                     cartesia_active_context_id = cartesia_ctx_by_response_id[rid]

#                     response_text_buffers[rid] = response_text_buffers.get(rid, "") + td
#                     continue

#                 done = _extract_text_done(evt)
#                 if done is not None:
#                     rid = _get_response_id(evt) or current_openai_response_id
#                     if not rid:
#                         rid = f"r-{uuid.uuid4().hex}"
#                     current_openai_response_id = rid

#                     if rid in finalized_ai_response_ids:
#                         continue
#                     finalized_ai_response_ids.add(rid)

#                     # Build full response text, clamp it, then send to Cartesia ONCE
#                     full_text = (response_text_buffers.pop(rid, "") or done or "").strip()

#                     if bypass_clamp_next_response:
#                         final_text = full_text
#                         bypass_clamp_next_response = False
#                     else:
#                         final_text = clamp_llm_response(full_text)

#                     if full_text and len(full_text.split()) > len(final_text.split()):
#                         print("[GUARD] Response clamped:", len(full_text.split()), "→", len(final_text.split()))

#                     # Ensure Cartesia connected + choose context for this response
#                     if cartesia_ws is None:
#                         await _ensure_cartesia_connected()

#                     ctx = cartesia_ctx_by_response_id.get(rid)
#                     if not ctx:
#                         ctx = f"ctx-{uuid.uuid4().hex}"
#                         cartesia_ctx_by_response_id[rid] = ctx
#                     cartesia_active_context_id = ctx

#                     # IMPORTANT:
#                     # for Cartesia, greeting is only complete when Cartesia playback finishes.
#                     if intro_in_progress and not intro_completed:
#                         intro_in_progress = False
#                         intro_cartesia_ctx_id = ctx
#                         print("[INTRO] Greeting text ready; waiting for Cartesia playback to finish")

#                     # Send clamped output to Cartesia once (no streaming)
#                     async with cartesia_send_lock:
#                         await cartesia_send_generation(cartesia_ws, ctx, final_text, continue_flag=False)

#                     # Save transcript to DB/memory (store what user hears)
#                     if final_text and call_sid:
#                         if awaiting_user_transcript:
#                             pending_ai_texts.append(final_text)
#                         else:
#                             _save_ai_text(final_text)

#                         if presence_check_in_progress:
#                             presence_prompt_ai_done_ts = max(loop.time(), ai_playout_deadline_ts)
#                             presence_check_in_progress = False

#                         if loop.time() >= suppress_ai_farewell_until_ts:
#                             norm = _normalize_for_match(final_text)
#                             farewell = (NORMALIZED_FAREWELL in norm) or any(
#                                 h in norm for h in AI_FAREWELL_HINTS_NORM
#                             )
#                             if farewell and not presence_prompt_sent and call_sid:
#                                 _schedule_hangup_once(
#                                     call_sid,
#                                     _delay_for_text(final_text, extra=0.4),
#                                     "ai_farewell"
#                                 )

#                         if user_requested_hangup and call_sid:
#                             _schedule_hangup_once(
#                                 call_sid,
#                                 _delay_for_text(FAREWELL_TEXT, extra=0.4),
#                                 "user_hangup"
#                             )

#                     # cleanup map only; intro completion is handled by Cartesia _on_done
#                     cartesia_ctx_by_response_id.pop(rid, None)
#                     continue

#                 # Fallback: sometimes OpenAI emits response.done without text.done
#                 if etype == "response.done":
#                     rid = _get_response_id(evt) or current_openai_response_id
#                     if rid and rid not in finalized_ai_response_ids and call_sid:
#                         raw_text = (response_text_buffers.get(rid) or "").strip()
#                         if raw_text:
#                             finalized_ai_response_ids.add(rid)
#                             response_text_buffers.pop(rid, None)

#                             if bypass_clamp_next_response:
#                                 final_text = raw_text
#                                 bypass_clamp_next_response = False
#                             else:
#                                 final_text = clamp_llm_response(raw_text)
#                                 if len(raw_text.split()) > len(final_text.split()):
#                                     print("[GUARD] Response clamped:", len(raw_text.split()), "→", len(final_text.split()))

#                             await _ensure_cartesia_connected()
#                             if cartesia_ws is not None and cartesia_send_generation is not None:
#                                 ctx_id = cartesia_ctx_by_response_id.get(rid) or f"ctx-{uuid.uuid4().hex}"
#                                 cartesia_ctx_by_response_id[rid] = ctx_id
#                                 cartesia_active_context_id = ctx_id

#                                 if intro_in_progress and not intro_completed:
#                                     intro_in_progress = False
#                                     intro_cartesia_ctx_id = ctx_id
#                                     print("[INTRO] Greeting text ready; waiting for Cartesia playback to finish")

#                                 async with cartesia_send_lock:
#                                     await cartesia_send_generation(cartesia_ws, ctx_id, final_text, continue_flag=False)

#                             cartesia_ctx_by_response_id.pop(rid, None)

#                             if awaiting_user_transcript:
#                                 pending_ai_texts.append(final_text)
#                             else:
#                                 _save_ai_text(final_text)

#                             if loop.time() >= suppress_ai_farewell_until_ts:
#                                 norm = _normalize_for_match(final_text)
#                                 farewell = (NORMALIZED_FAREWELL in norm) or any(
#                                     h in norm for h in AI_FAREWELL_HINTS_NORM
#                                 )
#                                 if farewell and not presence_prompt_sent and call_sid:
#                                     _schedule_hangup_once(
#                                         call_sid,
#                                         _delay_for_text(final_text, extra=0.4),
#                                         "ai_farewell"
#                                     )

#         except Exception as e:
#             print("[OPENAI] openai_to_twilio error:", e)

#     silence_task = asyncio.create_task(_silence_watcher())

#     try:
#         await asyncio.gather(twilio_to_openai(), openai_to_twilio())
#     finally:
#         if silence_task and not silence_task.done():
#             silence_task.cancel()
#         if cartesia_rx_task and not cartesia_rx_task.done():
#             cartesia_rx_task.cancel()
#             await asyncio.gather(cartesia_rx_task, return_exceptions=True)

#         try:
#             if openai_ws:
#                 await openai_ws.close()
#         except Exception:
#             pass
#         try:
#             if cartesia_ws:
#                 await cartesia_ws.close()
#         except Exception:
#             pass

#         if call_sid:
#             # Fallback: when the media stream closes after an answered call,
#             # make sure DB/queue state does not stay stuck in in_progress
#             # even if the Twilio terminal webhook is delayed or missed.
#             try:
#                 update_call_status_in_db(call_sid, "completed")
#             except Exception as e:
#                 print("[WS] fallback update_call_status_in_db failed:", e)
#             try:
#                 update_queue_from_twilio_status(call_sid, "completed")
#             except Exception as e:
#                 print("[WS] fallback update_queue_from_twilio_status failed:", e)

#     print("[WS] Media stream session finished")
# routes/media_stream_routes.py

import asyncio
import base64
import json
import re
import uuid
from datetime import datetime, timedelta
from typing import Dict, List, Optional, Set, Tuple

try:
    import audioop
except Exception:
    audioop = None  # Python 3.13 removes audioop; pure-Python fallbacks below cover PCM16 <-> PCMU.

import websockets
from fastapi import APIRouter, WebSocket, WebSocketDisconnect

from config import (
    AI_BARGE_IN_GRACE_MS,
    CARTESIA_STREAM_SENTENCES,
    BARGE_IN_CONFIRM_MS,
    QUESTION_CUTOFF_UNPLAYED_MS,
    EXOTEL_CALLER_ID,
    NOISE_GATE_ATTACK_MS,
    NOISE_GATE_RELEASE_MS,
    SILENCE_THRESHOLD,
    SILENCE_PRESENCE_MAX_ATTEMPTS,
    SILENCE_PRESENCE_WAIT_SECONDS,
    TTS_PROVIDER,
    ULAW_RMS_GATE,
    ULAW_RMS_GATE_DURING_AI,
)
from conversation_store import (
    add_msg,
    run_db_in_background,
    calls_meta,
    pop_call_custom_greeting,
    pop_call_runtime_context,
    register_call,
)
from services.call_summary_service import (
    mark_media_stream_active,
    mark_media_stream_closed,
    schedule_call_summary,
)
from services.connect_request_service import maybe_flag_connect_request
from services.db_mysql import (
    _get_conn,
    is_custom_call_sid,
    mark_attempt_responded,
    update_call_status_in_db,
    update_queue_from_exotel_status,
)
from services.followup_calling import (
    MANDATORY_CLOSING_LINE,
    handle_followup_exotel_status,
)
from services.followup_runner import notify_followup_call_status
from services.openai_realtime import (
    FAREWELL_TEXT,
    build_response_create_event,
    has_hangup_intent,
    open_openai_session,
    send_initial_greeting,
)
from services.pcm_noise_gate import PcmNoiseGate
from services.queue_runner import notify_call_status
from services.remote_access_service import maybe_flag_remote_access
from services.response_guard import clamp_llm_response
from services.user_transcript_guard import (
    classify_non_answer,
    clean_user_transcript,
    detect_redirect_intent,
    is_meaningful_followup_answer,
    volunteers_team_size,
    is_meaningful_user_transcript,
)

# Cartesia is only used when TTS_PROVIDER=cartesia.
# IMPORTANT for Exotel:
# services/cartesia_tts.py should output PCM16 8kHz:
# encoding = "pcm_s16le"
# sample_rate = 8000
try:
    from services.cartesia_tts import (
        cancel_context as cartesia_cancel_context,
    )
    from services.cartesia_tts import (
        open_cartesia_ws,
    )
    from services.cartesia_tts import (
        receiver_loop as cartesia_receiver_loop,
    )
    from services.cartesia_tts import (
        send_generation as cartesia_send_generation,
    )
except Exception:
    open_cartesia_ws = None  # type: ignore
    cartesia_send_generation = None  # type: ignore
    cartesia_cancel_context = None  # type: ignore
    cartesia_receiver_loop = None  # type: ignore


router = APIRouter()

SAMPLE_RATE = 8000
ULAW_SAMPLE_RATE = 8000
PCM16_BYTES_PER_SAMPLE = 2
ULAW_BIAS = 0x84
ULAW_CLIP = 32635


# -------------------------
# Exotel / audio helpers
# -------------------------


def _pcm16le_to_ulaw_bytes(pcm: bytes) -> bytes:
    """
    Convert little-endian signed PCM16 to G.711 mu-law/PCMU bytes.

    This replaces audioop.lin2ulaw on Python 3.13+.
    """
    out = bytearray(len(pcm) // 2)

    for i in range(0, len(pcm) - 1, 2):
        sample = int.from_bytes(pcm[i : i + 2], byteorder="little", signed=True)

        if sample < 0:
            sign = 0x80
            sample = -sample
        else:
            sign = 0x00

        if sample > ULAW_CLIP:
            sample = ULAW_CLIP

        sample += ULAW_BIAS
        exponent = max(0, sample.bit_length() - 8)
        if exponent > 7:
            exponent = 7

        mantissa = (sample >> (exponent + 3)) & 0x0F
        out[i // 2] = (~(sign | (exponent << 4) | mantissa)) & 0xFF

    return bytes(out)


def _ulaw_bytes_to_pcm16le(ulaw: bytes) -> bytes:
    """
    Convert G.711 mu-law/PCMU bytes to little-endian signed PCM16.

    This replaces audioop.ulaw2lin on Python 3.13+.
    """
    out = bytearray(len(ulaw) * 2)

    for i, b in enumerate(ulaw):
        u = (~b) & 0xFF
        sign = u & 0x80
        exponent = (u >> 4) & 0x07
        mantissa = u & 0x0F

        sample = ((mantissa << 3) + ULAW_BIAS) << exponent
        sample -= ULAW_BIAS

        if sign:
            sample = -sample

        if sample > 32767:
            sample = 32767
        elif sample < -32768:
            sample = -32768

        out_i = i * 2
        out[out_i : out_i + 2] = int(sample).to_bytes(
            2, byteorder="little", signed=True
        )

    return bytes(out)


def _pcm16_b64_to_ulaw_b64(b64: str) -> str:
    """
    Exotel -> OpenAI.

    Exotel sends PCM16 8kHz base64.
    OpenAI Realtime session in this project expects g711_ulaw base64.
    """
    if not b64:
        return ""

    pcm = base64.b64decode(b64)
    if audioop is not None:
        ulaw = audioop.lin2ulaw(pcm, PCM16_BYTES_PER_SAMPLE)
    else:
        ulaw = _pcm16le_to_ulaw_bytes(pcm)
    return base64.b64encode(ulaw).decode("ascii")


def _ulaw_b64_to_pcm16_b64(b64: str) -> str:
    """
    OpenAI -> Exotel.

    OpenAI returns g711_ulaw 8kHz base64.
    Exotel expects PCM16 8kHz base64.
    """
    if not b64:
        return ""

    ulaw = base64.b64decode(b64)
    if audioop is not None:
        pcm = audioop.ulaw2lin(ulaw, PCM16_BYTES_PER_SAMPLE)
    else:
        pcm = _ulaw_bytes_to_pcm16le(ulaw)
    return base64.b64encode(pcm).decode("ascii")


def _estimate_ulaw_seconds_from_b64(b64: str) -> float:
    """
    Estimate g711_ulaw duration from base64 length.
    g711_ulaw = 1 byte per sample at 8000 samples/sec.
    """
    if not b64:
        return 0.0

    n = len(b64)
    pad = 2 if b64.endswith("==") else 1 if b64.endswith("=") else 0
    byte_len = (n * 3) // 4 - pad

    if byte_len <= 0:
        return 0.0

    return float(byte_len) / float(ULAW_SAMPLE_RATE)


def _estimate_pcm16_seconds_from_bytes(byte_len: int) -> float:
    """
    PCM16 duration = bytes / 2 / sample_rate.
    """
    if byte_len <= 0:
        return 0.0

    return float(byte_len) / float(PCM16_BYTES_PER_SAMPLE * SAMPLE_RATE)


def _rms_of_pcm16_b64(b64: str) -> float:
    """
    Compute RMS energy of a PCM16 audio chunk received from Exotel (base64-encoded).
    Used as a noise gate: if RMS < ULAW_RMS_GATE, the packet is background noise
    and should NOT be forwarded to OpenAI.

    Returns 0.0 on any error so the packet is always forwarded on failure (safe default).
    """
    if not b64:
        return 0.0
    try:
        import base64

        raw = base64.b64decode(b64)
        # raw is PCM16 little-endian — 2 bytes per sample
        n = len(raw) // 2
        if n == 0:
            return 0.0
        total = 0
        for i in range(0, n * 2, 2):
            sample = int.from_bytes(raw[i : i + 2], byteorder="little", signed=True)
            total += sample * sample
        return (total / n) ** 0.5
    except Exception:
        return 0.0


def _extract_media_payload(data: dict) -> str:
    media = data.get("media") or {}

    if isinstance(media, dict):
        payload = media.get("payload") or media.get("Payload") or ""
        if payload:
            return str(payload)

    payload = data.get("payload") or data.get("Payload") or ""
    return str(payload or "")


def _resolve_call_sid(data: dict) -> Optional[str]:
    """
    Exotel payload shape may vary by App Bazaar / Voicebot configuration.
    Supports both Twilio-like start.callSid and direct callSid styles.
    """
    start = data.get("start") or {}
    if not isinstance(start, dict):
        start = {}

    candidates = [
        start.get("callSid"),
        start.get("call_sid"),
        start.get("CallSid"),
        start.get("CallSID"),
        data.get("callSid"),
        data.get("call_sid"),
        data.get("CallSid"),
        data.get("CallSID"),
        data.get("sid"),
        data.get("Sid"),
    ]

    for value in candidates:
        if value:
            return str(value).strip()

    return None


def _resolve_stream_sid(data: dict) -> Optional[str]:
    start = data.get("start") or {}
    if not isinstance(start, dict):
        start = {}

    candidates = [
        start.get("streamSid"),
        start.get("stream_sid"),
        start.get("StreamSid"),
        start.get("StreamSID"),
        data.get("streamSid"),
        data.get("stream_sid"),
        data.get("StreamSid"),
        data.get("StreamSID"),
    ]

    for value in candidates:
        if value:
            return str(value).strip()

    return None


def _digits_only(value: str) -> str:
    return re.sub(r"\D", "", str(value or ""))


def _is_exotel_caller_id(phone: str) -> bool:
    p = _digits_only(phone)
    caller = _digits_only(EXOTEL_CALLER_ID)

    if not p or not caller:
        return False

    return p == caller or p.endswith(caller[-10:]) or caller.endswith(p[-10:])


def _first_customer_phone(*values) -> str:
    for value in values:
        phone = str(value or "").strip()
        if not phone:
            continue

        if _is_exotel_caller_id(phone):
            continue

        return phone

    return ""


def _resolve_phone_from_start(data: dict) -> str:
    start = data.get("start") or {}
    if not isinstance(start, dict):
        start = {}

    # In Exotel outbound calls:
    # - customer number is usually From
    # - business caller ID may come as To
    # So prefer From first and ignore our own Exotel caller ID.
    return _first_customer_phone(
        start.get("from"),
        start.get("From"),
        data.get("from"),
        data.get("From"),
        start.get("to"),
        start.get("To"),
        data.get("to"),
        data.get("To"),
    )


def _exotel_ws_message(
    event: str, stream_sid: Optional[str] = None, payload: Optional[str] = None
) -> dict:
    """
    Build Exotel websocket message.

    Current working Second project uses Twilio-like:
        {"event": "media", "streamSid": "...", "media": {"payload": "..."}}
    """
    msg: dict = {"event": event}

    if stream_sid:
        msg["streamSid"] = stream_sid

    if payload is not None:
        msg["media"] = {"payload": payload}

    return msg


# -------------------------
# Text / transcript helpers
# -------------------------

REMOTE_ACCESS_PATTERNS = [
    ("remote access", re.compile(r"\bremote\s+access\b", re.I)),
    ("remote desktop", re.compile(r"\bremote\s+desktop\b", re.I)),
    ("remote support", re.compile(r"\bremote\s+support\b", re.I)),
    ("remote session", re.compile(r"\bremote\s+session\b", re.I)),
    ("remote control", re.compile(r"\bremote\s+control\b", re.I)),
    (
        "screen share",
        re.compile(r"\b(screen\s+share|share\s+screen|screen\s+sharing)\b", re.I),
    ),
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


HALLUCINATION_PHRASES = {
    # --- Common Whisper hallucinations (silence/noise artifacts) ---
    "its not your life",
    "oh i love this one",
    "i love you",
    "love you",
    "thanks for watching",
    "amara org",
    "amaragorg",
    "subtitle by",
    "subtitles by",
    # Subtitle / caption service artifacts
    "subtitles by the amara org community",
    "subtitled by the amara org community",
    "transcribed by the amara org community",
    "translated by",
    "transcription by",
    "captions by",
    # Single filler words (not meaningful in phone call context)
    "you",
    "i",
    "the",
    "a",
    # Music / podcast artifacts
    "music",
    "music playing",
    "applause",
    "laughter",
    "silence",
    "inaudible",
    # Bracketed stage-direction / sound-effect captions Whisper was trained
    # on (e.g. "(wink)", "(laughs)") — it hallucinates the bare word from
    # silence/noise the same way it does "music"/"applause" above.
    "wink",
    "winks",
    "laughs",
    "chuckles",
    "sighs",
    "gasps",
    "coughs",
    "clears throat",
    "background noise",
    # Common Whisper phantom phrases on silence
    "thanks for watching my video",
    "please subscribe",
    "please like and subscribe",
    "like and subscribe",
    "see you in the next video",
    "see you next time",
    "dont forget to subscribe",
    "subscribe to my channel",
    "thanks for listening",
    "thank you for listening",
    "thank you for watching",
    # Seen in production calls where the "caller" line was clearly noise
    "time for lunch alex",
    "time for lunch",
    "thank you so much for watching",
    "thanks for watching and see you next time",
    # Single punctuation / noise artifacts
    "",
}


def is_hallucination(text: str) -> bool:
    """
    Check if text is a known Whisper hallucination.
    These are phantom transcriptions that Whisper produces from silence,
    background noise, or codec artifacts. They should never reach the AI.
    """
    if not text:
        return True

    # _normalize_for_match keeps only a-z/0-9, so Hindi (Devanagari) speech
    # would normalise to "" and be discarded. Real Hindi answers must pass.
    if re.search(r"[\u0900-\u0963\u0966-\u097F]", text):
        return False

    t = _normalize_for_match(text)

    if not t:
        return True

    if t in HALLUCINATION_PHRASES:
        return True

    # Short "thank you" variants (Whisper's most common hallucination)
    if t.startswith("thank you") and len(t) < 20:
        return True

    # Single character or very short noise (but not "ok", "no", "hi", "ya")
    if len(t) <= 1:
        return True

    # Repeated single word 3+ times (e.g., "the the the", "you you you")
    words = t.split()
    if len(words) >= 3 and len(set(words)) == 1:
        return True

    return False


def is_echo_of_recent_ai_text(
    human_text: str, recent_ai_texts: "List[Tuple[str, float]]", now: float, window_sec: float
) -> bool:
    """
    True when human_text looks like phone-line echo of the AI's own recent
    speech rather than genuine caller audio: the AI's TTS output bleeds back
    into the caller leg, and Whisper transcribes a (usually truncated)
    fragment of it as if the caller had said it.

    Confirmed pattern from production data: fragments like "Noted. Have you?"
    appearing as "human" text milliseconds before/after the AI's own line
    "Noted. Have you received the purchase invoice from your reseller?".
    """
    h = _normalize_for_match(human_text)
    if not h or len(h) < 4:
        return False

    for ai_text, ai_mono in recent_ai_texts:
        if (now - ai_mono) > window_sec:
            continue

        a = _normalize_for_match(ai_text)
        if not a:
            continue

        # Echo fragments are near-verbatim prefixes of the AI's own text
        # (Whisper cuts off once real caller audio/silence resumes).
        if a.startswith(h):
            return True

        common_len = 0
        for hc, ac in zip(h, a):
            if hc != ac:
                break
            common_len += 1
        if common_len >= 8 and common_len >= 0.6 * len(h):
            return True

    return False


_AGENT_ACK_STARTS = (
    "noted",
    "got it",
    "i see",
    "alright",
    "understood",
    "thank you for sharing",
    "hello and thank you",
    "thank you for taking the time",
    "thank you for calling",
    "let me start by asking",
    "let's begin",
    "let's get started",
    "okay",
    "great",
    "sure",
    "of course",
)


def looks_like_scripted_agent_text(human_text: str) -> bool:
    """
    Complementary check to is_echo_of_recent_ai_text: catches cases where the
    "human" transcript is the AI's own scripted acknowledge-then-question
    line duplicated under the wrong role, but as a full, fluent sentence
    rather than a truncated echo fragment — e.g. "Great, I'm glad to hear
    that. Are you facing any challenges at the moment?" showing up as human
    text. A real caller in this short-answer survey flow essentially never
    produces a fluent, grammatically complete acknowledgment-then-question
    of their own, so this stays conservative (minimum length + a specific
    agent-style opener + a question) to avoid ever discarding genuine
    caller speech.
    """
    t = (human_text or "").strip()
    if not t or "?" not in t:
        return False

    words = t.split()
    if len(words) < 6:
        return False

    low = t.lower()
    return any(low.startswith(p) for p in _AGENT_ACK_STARTS)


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

AI_FAREWELL_HINTS_NORM = [
    _normalize_for_match(x)
    for x in [
        "thank you for your time",
        "have a great day",
        "have a good day",
        "goodbye",
        "bye",
        "take care",
    ]
]


_SENTENCE_END_RX = re.compile(r"[.!?।]+[\"')\]]*\s+(?=\S)")
_NO_SPLIT_ABBREVIATIONS = {
    "mr", "mrs", "ms", "dr", "sr", "jr", "st", "vs", "etc", "no", "approx",
}
# Cap on words sent ahead of the end of the reply; beyond it the normal
# end-of-reply path (which applies the length clamp) takes over.
MAX_STREAMED_WORDS = 80


def _last_sentence_boundary(buf: str, start: int) -> int:
    """
    Index just past the last complete sentence in buf[start:], or `start` if
    there is none yet. A sentence counts as complete only when more text
    follows it, so the final sentence of a reply is always held back for the
    end-of-reply send (which closes the Cartesia context). Abbreviations such
    as "Mr." and decimals do not end a sentence.
    """
    cut = start
    for m in _SENTENCE_END_RX.finditer(buf, start):
        before = buf[start : m.start() + 1]
        last_word = re.findall(r"[A-Za-z]+", before[-12:])
        if (
            last_word
            and last_word[-1].lower() in _NO_SPLIT_ABBREVIATIONS
            and buf[m.start()] == "."
        ):
            continue
        cut = m.end()
    return cut


@router.websocket("/media-stream")
async def media_stream(ws: WebSocket):
    await ws.accept()
    print("[WS] Exotel Media Stream connected")

    provider = (TTS_PROVIDER or "openai").strip().lower()
    use_cartesia = provider == "cartesia"
    print(f"[WS] TTS_PROVIDER={provider}")

    # --- WS clients ---
    openai_ws: Optional[websockets.WebSocketClientProtocol] = None
    openai_ready = asyncio.Event()
    openai_connect_task: Optional[asyncio.Task] = None

    cartesia_ws = None
    cartesia_rx_task: Optional[asyncio.Task] = None

    # --- Call identifiers ---
    call_sid: Optional[str] = None
    stream_sid: Optional[str] = None

    # --- States ---
    hangup_initiated = False
    user_requested_hangup = False
    greeting_sent = False

    # --- Noise gate hysteresis (attack/release) ---
    # Prevents a single noisy packet from being forwarded (and background
    # noise from ever reaching OpenAI's VAD), while not clipping real speech
    # during brief mid-word pauses. See config.NOISE_GATE_ATTACK_MS / _RELEASE_MS.
    noise_gate = PcmNoiseGate(NOISE_GATE_ATTACK_MS, NOISE_GATE_RELEASE_MS)

    # --- Intro gate ---
    intro_in_progress = False
    intro_completed = False
    intro_accept_user_after_ts = 0.0
    intro_cartesia_ctx_id: Optional[str] = None

    # --- OpenAI session instructions (stored for reconnect) ---
    _session_custom_instructions: Optional[str] = None

    # Deterministic follow-up progression. Question 1 is included in the
    # opening, so index 0 is the question awaiting the caller's first answer.
    scripted_questions: List[dict] = []
    scripted_question_index = 0

    # A question was handed to the model but the caller may not have heard all
    # of it. If they cut in while it was still being generated/played, the
    # question is re-asked rather than counted as answered.
    question_delivery_pending = False
    question_interrupted = False
    response_in_flight = False

    # Wrong-person / hand-off flow: once the caller says someone else is the
    # right contact the survey stops (no more questions, no re-asking).
    scripted_halted = False
    halted_turns = 0
    # Questions the caller already answered before we asked (e.g. they stated
    # their team size early). They are skipped instead of being asked again.
    volunteered_keys: Set[str] = set()

    # Timing used to ignore a short "Hello?" at the very start of a reply and
    # to log where the response delay comes from.
    ai_audio_burst_start_ts = 0.0
    last_user_speech_start_ts = 0.0
    lat_speech_stopped_ts = 0.0
    lat_response_create_ts = 0.0
    last_response_create_ts = 0.0
    # A response normally finishes within seconds; past this, treat a missing
    # response.done as lost rather than "still generating".
    RESPONSE_IN_FLIGHT_MAX_SEC = 12.0

    # If we force "Say EXACTLY ..." we should not clamp that next AI response.
    bypass_clamp_next_response = False

    # Dedup: ensure we only store each AI response once.
    finalized_ai_response_ids: Set[str] = set()

    # --- Buffers ---
    response_text_buffers: Dict[str, str] = {}
    cartesia_ctx_by_response_id: Dict[str, str] = {}
    current_openai_response_id: Optional[str] = None

    # --- Silence watcher ---
    SILENCE_SECONDS = float(SILENCE_THRESHOLD or 30)
    FINAL_WAIT_SECONDS = SILENCE_PRESENCE_WAIT_SECONDS
    SILENCE_CLOSE_TEXT = "I couldn’t hear you, so I’m going to disconnect now. Goodbye."

    loop = asyncio.get_running_loop()
    silence_enabled = False
    last_user_activity_ts = 0.0

    # AI playout tracking
    ai_playout_deadline_ts = 0.0
    last_ai_end_ts = 0.0

    presence_prompt_sent = False
    presence_prompt_sent_ts = 0.0
    presence_check_in_progress = False
    presence_prompt_ai_done_ts = 0.0
    presence_attempts = 0
    suppress_ai_farewell_until_ts = 0.0

    silence_task: Optional[asyncio.Task] = None
    hangup_task: Optional[asyncio.Task] = None

    # --- Cartesia state ---
    cartesia_send_lock = asyncio.Lock()
    cartesia_active_context_id: Optional[str] = None
    cartesia_text_buffer = ""
    cancelled_contexts: Set[str] = set()
    # Per-response progress of sentences already sent to Cartesia (streaming).
    stream_sent_idx: Dict[str, int] = {}
    stream_sent_texts: Dict[str, List[str]] = {}

    async def _safe_exotel_ws_close(cid: str, delay_sec: float = 0.0):
        """
        Exotel call ending behavior.

        In CorelSupport Second, working Exotel implementation ends the media session
        by closing the websocket. Exotel App/Voicebot then ends/returns the call
        according to the configured Exotel flow.
        """
        if delay_sec > 0:
            await asyncio.sleep(delay_sec)

        try:
            print(f"[HANGUP] Closing Exotel websocket for {cid}")
            await ws.close(code=1000)
        except RuntimeError:
            pass
        except Exception as e:
            print("[HANGUP] Error closing Exotel websocket:", e)

    async def _close_upstream_clients():
        """
        Close upstream AI/TTS sockets so asyncio.gather() can finish and the
        finally block can persist terminal status, summary, and recording work.
        """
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

    def _has_meaningful_human_response(call_sid: str) -> bool:
        """
        Returns True only if at least one meaningful human message
        exists in transcript.

        Checks both `messages` (regular/follow-up calls) and
        `custom_messages` (custom-call-api calls) so no call type
        is missed regardless of which table the transcript landed in.
        """

        conn = None

        # Filler words that are not meaningful responses.
        # NOTE: "yes" and "no" are NOT ignored because in follow-up calls,
        # customers frequently answer questions with just "Yes" or "No" and
        # those are valid, meaningful responses to the scripted questions.
        ignored = {
            "hello",
            "hmm",
            "hm",
            "ok",
            "okay",
            "hello?",
            "who is this",
        }

        def _rows_are_meaningful(rows) -> bool:
            for row in rows or []:
                text = (row.get("text") or "").strip().lower()
                if not text:
                    continue
                if text in ignored:
                    continue
                return True
            return False

        try:
            conn = _get_conn()

            if not conn:
                return False

            # Check primary messages table (regular + follow-up calls)
            with conn.cursor(dictionary=True) as cur:
                cur.execute(
                    """
                    SELECT text
                    FROM messages
                    WHERE call_sid=%s
                    AND role='human'
                    """,
                    (call_sid,),
                )
                rows = cur.fetchall() or []

            if _rows_are_meaningful(rows):
                return True

            # Fallback: check custom_messages table (custom-call-api calls)
            try:
                with conn.cursor(dictionary=True) as cur:
                    cur.execute(
                        """
                        SELECT text
                        FROM custom_messages
                        WHERE call_sid=%s
                        AND role='human'
                        """,
                        (call_sid,),
                    )
                    custom_rows = cur.fetchall() or []

                if _rows_are_meaningful(custom_rows):
                    return True
            except Exception:
                # custom_messages table may not exist — safe to ignore
                pass

            return False

        except Exception as e:
            print("[HUMAN CHECK ERROR]", e)
            return False

        finally:
            try:
                if conn:
                    conn.close()
            except Exception:
                pass

    def _finalize_call_from_media_close(cid: str, final_status: str = "completed"):
        """
        Fallback finalization for live Exotel calls when the terminal status
        webhook does not reach the app. This schedules summary generation and
        recording download through call_summary_service.
        """
        if not cid:
            return

        # Decide final status based on actual human participation
        if final_status == "completed":
            human_responded = _has_meaningful_human_response(cid)

            if not human_responded:
                final_status = "no-answer"

        print(
            f"[WS FINALIZE] cid={cid} status={final_status} source=media_stream_close"
        )

        try:
            update_call_status_in_db(cid, final_status)
        except Exception as e:
            print("[WS FINALIZE] update_call_status_in_db failed:", e)

        try:
            update_queue_from_exotel_status(cid, final_status)
        except Exception as e:
            print("[WS FINALIZE] update_queue_from_exotel_status failed:", e)

        try:
            notify_call_status(cid, final_status)
        except Exception as e:
            print("[WS FINALIZE] notify_call_status failed:", e)

        try:
            notify_followup_call_status(cid, final_status)
        except Exception as e:
            print("[WS FINALIZE] notify_followup_call_status failed:", e)

        try:
            handle_followup_exotel_status(cid, final_status)
        except Exception as e:
            print("[WS FINALIZE] handle_followup_exotel_status failed:", e)

        try:
            schedule_call_summary(cid, outcome_hint=final_status)
        except Exception as e:
            print("[WS FINALIZE] schedule_call_summary failed:", e)

    def _schedule_hangup_once(cid: str, delay_sec: float, reason: str):
        nonlocal hangup_task, hangup_initiated

        if not cid:
            return

        if hangup_task and not hangup_task.done():
            return

        hangup_initiated = True
        print(
            f"[HANGUP] Scheduling Exotel websocket close in {delay_sec:.2f}s reason={reason}"
        )

        hangup_task = asyncio.create_task(
            _safe_exotel_ws_close(cid, delay_sec=delay_sec)
        )

    def _delay_until_playout_end(extra: float = 0.35) -> float:
        now = loop.time()
        return max(0.0, ai_playout_deadline_ts - now) + extra

    def _estimate_speech_seconds(text: str) -> float:
        words = len(re.findall(r"[A-Za-z0-9]+", text or ""))
        return max(1.2, (words / 2.6) + 0.8)

    def _delay_for_text(text: str, extra: float = 0.4) -> float:
        base = _delay_until_playout_end(extra)

        if use_cartesia:
            return max(base, _estimate_speech_seconds(text) + extra)

        return base

    async def _send_exotel_clear():
        nonlocal ai_playout_deadline_ts

        if not stream_sid:
            return

        try:
            await ws.send_text(json.dumps(_exotel_ws_message("clear", stream_sid)))
            ai_playout_deadline_ts = loop.time()
        except Exception:
            pass

    async def _send_exotel_media(pcm16_b64: str):
        if not stream_sid or not pcm16_b64:
            return

        try:
            await ws.send_text(
                json.dumps(_exotel_ws_message("media", stream_sid, pcm16_b64))
            )
        except WebSocketDisconnect:
            return
        except RuntimeError:
            return
        except Exception as e:
            print("[WS] send media to Exotel failed:", e)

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
        nonlocal bypass_clamp_next_response

        if not openai_ws:
            return

        if use_cartesia:
            bypass_clamp_next_response = True
            exact_text = text
        else:
            exact_text = clamp_llm_response(text)

        try:
            await openai_ws.send(json.dumps({"type": "response.cancel"}))
        except Exception as e:
            print(f"[OPENAI] response.cancel failed, possibly no active response: {e}")

        item = {
            "type": "conversation.item.create",
            "item": {
                "type": "message",
                "role": "user",
                "content": [
                    {
                        "type": "input_text",
                        "text": (
                            "Say EXACTLY this one line, as natural speech. "
                            "Do not add anything before or after:\n\n" + exact_text
                        ),
                    }
                ],
            },
        }

        await openai_ws.send(json.dumps(item))
        await openai_ws.send(json.dumps(build_response_create_event()))

    async def _ask_presence_once():
        nonlocal suppress_ai_farewell_until_ts, presence_check_in_progress
        nonlocal presence_attempts

        suppress_ai_farewell_until_ts = loop.time() + 25.0
        presence_check_in_progress = True

        presence_attempts += 1
        prompt = (
            "Sorry, I didn't quite catch that. Could you please say that again?"
            if presence_attempts == 1
            else "Hello, are you still there? If you can hear me, please say something."
        )
        await _force_ai_say_exact(prompt)
        print(f"[SILENCE] Presence prompt requested attempt={presence_attempts}")

    async def _force_ai_farewell():
        nonlocal bypass_clamp_next_response

        if not openai_ws:
            return

        bypass_clamp_next_response = True

        try:
            await openai_ws.send(json.dumps({"type": "response.cancel"}))
        except Exception as e:
            print(f"[OPENAI] response.cancel failed, possibly no active response: {e}")

        item = {
            "type": "conversation.item.create",
            "item": {
                "type": "message",
                "role": "user",
                "content": [
                    {
                        "type": "input_text",
                        "text": (
                            "The caller wants to end the call now. "
                            "Say EXACTLY the following closing line as natural speech. "
                            "Do not add anything before or after.\n\n"
                            + clamp_llm_response(FAREWELL_TEXT)
                        ),
                    }
                ],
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
        nonlocal presence_attempts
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
                    print(
                        f"[SILENCE DEBUG] idle_for={(now - idle_since):.1f}s "
                        f"threshold={SILENCE_SECONDS}s presence_sent={presence_prompt_sent}"
                    )

                if not presence_prompt_sent:
                    if (now - idle_since) >= SILENCE_SECONDS:
                        presence_prompt_sent = True
                        presence_prompt_sent_ts = now
                        presence_prompt_ai_done_ts = 0.0
                        presence_check_in_progress = False

                        await _send_exotel_clear()
                        await _ask_presence_once()

                    continue

                base_ts = presence_prompt_ai_done_ts or presence_prompt_sent_ts

                if (now - base_ts) < FINAL_WAIT_SECONDS:
                    continue

                if last_user_activity_ts > base_ts:
                    presence_prompt_sent = False
                    presence_prompt_sent_ts = 0.0
                    presence_prompt_ai_done_ts = 0.0
                    presence_check_in_progress = False
                    presence_attempts = 0
                    continue

                if presence_attempts < SILENCE_PRESENCE_MAX_ATTEMPTS:
                    presence_prompt_sent_ts = now
                    presence_prompt_ai_done_ts = 0.0
                    presence_check_in_progress = False
                    await _send_exotel_clear()
                    await _ask_presence_once()
                    continue

                print("[SILENCE] No user response -> hanging up")

                hangup_initiated = True

                await _send_exotel_clear()
                await _force_ai_say_exact(SILENCE_CLOSE_TEXT)

                _schedule_hangup_once(
                    call_sid,
                    _delay_for_text(SILENCE_CLOSE_TEXT, extra=0.4),
                    "silence_timeout",
                )
                return

        except asyncio.CancelledError:
            return
        except Exception as e:
            print("[SILENCE] watcher error:", e)

    async def _ensure_cartesia_connected():
        nonlocal cartesia_ws, cartesia_rx_task
        nonlocal intro_completed, intro_accept_user_after_ts, intro_cartesia_ctx_id

        if not use_cartesia:
            return

        if cartesia_ws is not None:
            return

        if open_cartesia_ws is None or cartesia_receiver_loop is None:
            print("[CARTESIA] Cartesia module missing")
            return

        cartesia_ws = await open_cartesia_ws()
        print("[CARTESIA] Connected")

        async def _on_chunk(ctx_id: str, pcm16_b64: str, pcm16_len: int):
            nonlocal ai_playout_deadline_ts, last_ai_end_ts
            nonlocal ai_audio_burst_start_ts, lat_response_create_ts

            if not stream_sid or not pcm16_b64:
                return

            if ctx_id in cancelled_contexts:
                return

            now = loop.time()
            dur = _estimate_pcm16_seconds_from_bytes(int(pcm16_len or 0))

            if now >= ai_playout_deadline_ts:
                # Nothing was playing, so this chunk starts a new spoken burst.
                ai_audio_burst_start_ts = now
                if lat_response_create_ts:
                    print(
                        "[LATENCY] first audio "
                        f"{(now - lat_response_create_ts) * 1000:.0f}ms after "
                        "response.create (LLM + TTS first byte)"
                    )
                    lat_response_create_ts = 0.0

            ai_playout_deadline_ts = max(ai_playout_deadline_ts, now) + dur
            last_ai_end_ts = ai_playout_deadline_ts

            await _send_exotel_media(pcm16_b64)

        async def _on_done(ctx_id: str):
            nonlocal cartesia_active_context_id
            nonlocal intro_completed, intro_accept_user_after_ts, intro_cartesia_ctx_id

            if cartesia_active_context_id == ctx_id:
                cartesia_active_context_id = None

            if intro_cartesia_ctx_id == ctx_id and not intro_completed:
                intro_completed = True
                intro_accept_user_after_ts = (
                    max(loop.time(), ai_playout_deadline_ts) + 0.35
                )
                intro_cartesia_ctx_id = None
                print(
                    "[INTRO] Initial greeting playback finished; caller audio is now enabled"
                )

        async def _on_error(ctx_id: str, err: str, status_code: Optional[int]):
            print(f"[CARTESIA] error ctx={ctx_id} status={status_code} err={err}")

        cartesia_rx_task = asyncio.create_task(
            cartesia_receiver_loop(cartesia_ws, _on_chunk, _on_done, _on_error)
        )

    async def _connect_openai_background(runtime_context: Optional[dict]):
        """
        Connect OpenAI in the background while Cartesia is already speaking.
        This reduces first-greeting latency.
        """
        nonlocal openai_ws, _session_custom_instructions

        if openai_ws is not None:
            if not openai_ready.is_set():
                openai_ready.set()
            return

        try:
            instructions = (runtime_context or {}).get("instructions")
            _session_custom_instructions = instructions
            openai_ws = await open_openai_session(
                custom_instructions=instructions
            )
            openai_ready.set()
            print("[OPENAI] Background session ready")
        except Exception as e:
            print(f"[OPENAI] Background connect failed: {e}")
            openai_ready.set()

    def _build_fast_intro_text(
        custom_greeting_text: Optional[str],
        opening_question: Optional[str],
        auto_advance_after_greeting: bool,
    ) -> str:
        """
        Build first spoken line directly for Cartesia.
        This bypasses OpenAI only for the first greeting.
        """
        text = (custom_greeting_text or "").strip()

        if not text:
            text = "Hello, this is Corel Support. How can I help you today?"

        opening = (opening_question or "").strip()

        if auto_advance_after_greeting and opening:
            if text[-1:] not in {".", "?", "!"}:
                text += "."
            text = f"{text} {opening}"

        return text.strip()

    async def _send_fast_cartesia_intro(intro_text: str) -> bool:
        """
        Send initial greeting directly to Cartesia.
        Cartesia _on_done unlocks caller audio when playback is finished.
        """
        nonlocal intro_in_progress, intro_completed, intro_accept_user_after_ts
        nonlocal intro_cartesia_ctx_id, cartesia_active_context_id
        nonlocal silence_enabled, last_ai_end_ts

        if not use_cartesia:
            return False

        if not intro_text:
            return False

        await _ensure_cartesia_connected()

        if cartesia_ws is None or cartesia_send_generation is None:
            print("[INTRO] Cartesia unavailable; cannot use fast intro")
            return False

        ctx = f"intro-{uuid.uuid4().hex}"

        intro_in_progress = True
        intro_completed = False
        intro_accept_user_after_ts = 0.0
        intro_cartesia_ctx_id = ctx
        cartesia_active_context_id = ctx

        print("[INTRO] Sending fast Cartesia greeting directly")

        async with cartesia_send_lock:
            await cartesia_send_generation(
                cartesia_ws,
                ctx,
                intro_text,
                continue_flag=False,
            )

        if call_sid:
            try:
                add_msg(
                    call_sid,
                    "ai",
                    intro_text,
                    ts=datetime.utcnow().isoformat() + "Z",
                )
                silence_enabled = True
                last_ai_end_ts = max(loop.time(), ai_playout_deadline_ts)
            except Exception as e:
                print(f"[INTRO] Failed to save fast greeting: {e}")

        return True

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

    async def exotel_to_openai():
        nonlocal openai_ws, openai_connect_task, call_sid, stream_sid, greeting_sent
        nonlocal \
            intro_in_progress, \
            intro_completed, \
            intro_accept_user_after_ts, \
            intro_cartesia_ctx_id
        nonlocal cartesia_ws, hangup_initiated
        nonlocal scripted_questions, scripted_question_index

        try:
            while True:
                msg = await ws.receive_text()
                data = json.loads(msg)

                event = str(data.get("event") or "").strip().lower()

                if event in {"connected", "start"}:
                    resolved_call_sid = _resolve_call_sid(data)
                    resolved_stream_sid = _resolve_stream_sid(data)

                    if resolved_call_sid:
                        call_sid = resolved_call_sid
                        mark_media_stream_active(call_sid)

                    if resolved_stream_sid:
                        stream_sid = resolved_stream_sid

                    print(
                        f"[WS] {event.upper()} call_sid={call_sid} stream_sid={stream_sid}"
                    )

                    if not call_sid:
                        print("[WS] Exotel start/connected event missing call_sid")
                        continue

                    if call_sid and call_sid not in calls_meta:
                        phone = _resolve_phone_from_start(data)
                        register_call(call_sid, phone, status="answered")

                    runtime_context = None

                    if call_sid:
                        try:
                            runtime_context = pop_call_runtime_context(call_sid)
                        except Exception:
                            runtime_context = None

                    custom = None
                    opening_question = None
                    auto_advance_after_greeting = False

                    if runtime_context and runtime_context.get("greeting_text"):
                        custom = runtime_context.get("greeting_text")
                        opening_question = runtime_context.get("opening_question")
                        auto_advance_after_greeting = bool(
                            runtime_context.get("auto_advance_after_greeting")
                        )
                        scripted_questions = list(
                            runtime_context.get("followup_questions") or []
                        )
                        scripted_question_index = 0
                    elif call_sid:
                        try:
                            custom = pop_call_custom_greeting(call_sid)
                        except Exception:
                            custom = None

                    # Fast path for Cartesia:
                    # Start OpenAI in background and speak greeting directly via Cartesia.
                    if use_cartesia:
                        if openai_ws is None:
                            if (
                                openai_connect_task is None
                                or openai_connect_task.done()
                            ):
                                openai_connect_task = asyncio.create_task(
                                    _connect_openai_background(runtime_context)
                                )

                        if not greeting_sent:
                            greeting_sent = True

                            intro_text = _build_fast_intro_text(
                                custom,
                                opening_question,
                                auto_advance_after_greeting,
                            )

                            fast_intro_ok = await _send_fast_cartesia_intro(intro_text)

                            if not fast_intro_ok:
                                if openai_ws is None:
                                    await openai_ready.wait()

                                if openai_ws:
                                    intro_in_progress = True
                                    intro_completed = False
                                    intro_accept_user_after_ts = 0.0
                                    intro_cartesia_ctx_id = None

                                    await send_initial_greeting(
                                        openai_ws,
                                        custom_greeting_text=custom,
                                        auto_advance_after_greeting=auto_advance_after_greeting,
                                        opening_question=opening_question,
                                    )

                    # Normal OpenAI audio path.
                    else:
                        if openai_ws is None:
                            _session_custom_instructions = (runtime_context or {}).get(
                                "instructions"
                            )
                            openai_ws = await open_openai_session(
                                custom_instructions=_session_custom_instructions
                            )
                            openai_ready.set()

                        if not greeting_sent:
                            greeting_sent = True
                            intro_in_progress = True
                            intro_completed = False
                            intro_accept_user_after_ts = 0.0
                            intro_cartesia_ctx_id = None

                            await send_initial_greeting(
                                openai_ws,
                                custom_greeting_text=custom,
                                auto_advance_after_greeting=auto_advance_after_greeting,
                                opening_question=opening_question,
                            )

                    continue

                if event == "media":
                    if hangup_initiated:
                        continue

                    if not openai_ws:
                        try:
                            await asyncio.wait_for(openai_ready.wait(), timeout=2.0)
                        except Exception:
                            continue

                    if not openai_ws:
                        continue

                    # Ignore caller audio until greeting has fully finished.
                    if not intro_completed or loop.time() < intro_accept_user_after_ts:
                        continue

                    payload = _extract_media_payload(data)

                    if payload:
                        try:
                            # ── Noise gate (attack/release hysteresis) ──
                            # RMS is computed on the raw PCM16 from Exotel before conversion.
                            # A single noisy packet must not be able to trigger OpenAI's VAD
                            # (false "speech started" -> interrupts the AI / gets treated as
                            # a real turn), and background noise (fan, AC, traffic hum) must
                            # never be forwarded at all. While the AI is actively speaking we
                            # additionally require a higher energy level, since a stricter
                            # bar there filters out the AI's own voice echoing back on noisy
                            # phone lines instead of being treated as the caller interrupting.
                            payloads_to_forward = [payload]
                            if ULAW_RMS_GATE > 0:
                                rms = _rms_of_pcm16_b64(payload)
                                ai_speaking = loop.time() < (ai_playout_deadline_ts + 0.25)
                                effective_gate = (
                                    ULAW_RMS_GATE_DURING_AI if ai_speaking else ULAW_RMS_GATE
                                )
                                now_m = loop.time()
                                payloads_to_forward = noise_gate.filter(
                                    payload,
                                    rms=rms,
                                    threshold=effective_gate,
                                    now=now_m,
                                )

                            for forward_payload in payloads_to_forward:
                                # Exotel PCM16 -> OpenAI g711_ulaw.
                                openai_audio_b64 = _pcm16_b64_to_ulaw_b64(
                                    forward_payload
                                )

                                await openai_ws.send(
                                    json.dumps(
                                        {
                                            "type": "input_audio_buffer.append",
                                            "audio": openai_audio_b64,
                                        }
                                    )
                                )
                        except Exception as e:
                            print("[WS] Exotel audio conversion/send failed:", e)

                    continue

                if event in {
                    "stop",
                    "closed",
                    "close",
                    "disconnect",
                    "disconnected",
                    "end",
                }:
                    print(f"[WS] {event.upper()}")
                    hangup_initiated = True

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

                    return

        except WebSocketDisconnect:
            print("[WS] Exotel disconnected")
            hangup_initiated = True
            await _close_upstream_clients()
            return
        except Exception as e:
            print("[WS] exotel_to_openai error:", e)
            hangup_initiated = True
            await _close_upstream_clients()
            return

    async def openai_to_exotel():
        nonlocal last_user_activity_ts, hangup_initiated, user_requested_hangup
        nonlocal silence_enabled, last_ai_end_ts, ai_playout_deadline_ts
        nonlocal presence_check_in_progress, presence_prompt_ai_done_ts
        nonlocal suppress_ai_farewell_until_ts, presence_prompt_sent
        nonlocal presence_prompt_sent_ts, presence_attempts
        nonlocal scripted_question_index
        nonlocal question_delivery_pending, question_interrupted, response_in_flight
        nonlocal scripted_halted, halted_turns
        nonlocal ai_audio_burst_start_ts, last_user_speech_start_ts
        nonlocal lat_speech_stopped_ts, lat_response_create_ts, last_response_create_ts
        nonlocal bypass_clamp_next_response
        nonlocal \
            cartesia_text_buffer, \
            cartesia_active_context_id, \
            current_openai_response_id
        nonlocal \
            intro_in_progress, \
            intro_completed, \
            intro_accept_user_after_ts, \
            intro_cartesia_ctx_id

        awaiting_user_transcript = False
        pending_ai_texts: List[str] = []

        # Assistant audio item currently being played (OpenAI audio mode), and
        # how many ms of it have been sent to Exotel. Used on barge-in to
        # truncate the item to what the caller actually heard.
        ai_audio_item_id: Optional[str] = None
        ai_audio_item_sent_ms = 0.0

        # Deferred barge-in while the AI is audible (see BARGE_IN_CONFIRM_MS).
        pending_barge_in: Optional[asyncio.Task] = None
        # Set when a short sound was ignored; its transcript is then dropped
        # unless it is clearly real speech.
        ignored_noise_burst = False

        last_ai_saved_iso: Optional[str] = None
        last_ai_saved_mono: Optional[float] = None
        REORDER_WINDOW_SEC = 6.0

        # Rolling window of the AI's own recently-spoken text, used to catch
        # phone-line echo: the AI's TTS audio bleeding back into the caller
        # leg gets transcribed by Whisper as if the caller said it. Echo
        # fragments are near-verbatim (usually truncated) copies of what the
        # AI just said, so we can detect and drop them before they're ever
        # stored as a "human" turn.
        recent_ai_texts: List[Tuple[str, float]] = []
        ECHO_WINDOW_SEC = 6.0

        await openai_ready.wait()

        if not openai_ws:
            print("[OPENAI] openai_ws missing after ready")
            return

        def _save_ai_text(text: str):
            nonlocal \
                last_ai_saved_iso, \
                last_ai_saved_mono, \
                silence_enabled, \
                last_ai_end_ts

            if not (text and call_sid):
                return

            ts_ai = datetime.utcnow().isoformat() + "Z"

            add_msg(call_sid, "ai", text, ts=ts_ai)

            recent_ai_texts.append((text, loop.time()))
            del recent_ai_texts[:-3]

            last_ai_saved_iso = ts_ai
            last_ai_saved_mono = loop.time()

            now = loop.time()
            last_ai_end_ts = max(now, ai_playout_deadline_ts)

            if not silence_enabled:
                silence_enabled = True

        def _queue_or_save_ai_text(text: str):
            nonlocal pending_ai_texts

            if not (text and call_sid):
                return

            if awaiting_user_transcript:
                pending_ai_texts.append(text)
            else:
                _save_ai_text(text)

        def _flush_pending_ai_texts():
            nonlocal pending_ai_texts

            if not pending_ai_texts or not call_sid:
                return

            for txt in pending_ai_texts:
                _save_ai_text(txt)

            pending_ai_texts.clear()

        def _ai_reply_pending(now: float) -> bool:
            """
            True while a reply requested a moment ago is still being generated
            or synthesised (so not yet audible). Bounded in time so a lost
            response.done / TTS "done" can never leave it stuck on.
            """
            if (now - last_response_create_ts) >= RESPONSE_IN_FLIGHT_MAX_SEC:
                return False
            return response_in_flight or bool(cartesia_active_context_id)

        async def _interrupt_ai():
            """Stop the AI immediately because the caller is talking."""
            nonlocal awaiting_user_transcript, ai_audio_item_id, ai_audio_item_sent_ms
            nonlocal question_interrupted

            awaiting_user_transcript = True

            # Was the caller still hearing AI audio? Must be read
            # before _send_exotel_clear resets the playout deadline.
            now = loop.time()
            unplayed_ms = max(0.0, (ai_playout_deadline_ts - now) * 1000.0)

            # If a question was still being generated, or most of it had not
            # played yet, the caller never heard it. Remember that so their
            # next words are not counted as the answer to it.
            if question_delivery_pending and (
                _ai_reply_pending(now) or unplayed_ms >= QUESTION_CUTOFF_UNPLAYED_MS
            ):
                question_interrupted = True
                print(
                    "[QUESTION] Interrupted before the caller heard it "
                    f"(in_flight={response_in_flight}, unplayed={unplayed_ms:.0f}ms)"
                )

            await _send_exotel_clear()

            try:
                await openai_ws.send(json.dumps({"type": "response.cancel"}))
            except Exception as e:
                print(f"[OPENAI] barge-in cancel failed: {e}")

            if unplayed_ms > 0:
                if not use_cartesia and ai_audio_item_id:
                    # Trim the assistant item to the audio actually
                    # played, so the model (and its transcript) does
                    # not contain words the caller never heard.
                    played_ms = int(
                        max(0.0, ai_audio_item_sent_ms - unplayed_ms)
                    )
                    try:
                        await openai_ws.send(
                            json.dumps(
                                {
                                    "type": "conversation.item.truncate",
                                    "item_id": ai_audio_item_id,
                                    "content_index": 0,
                                    "audio_end_ms": played_ms,
                                }
                            )
                        )
                    except Exception as e:
                        print(f"[OPENAI] barge-in truncate failed: {e}")
                elif use_cartesia:
                    # Text items can't be truncated; tell the model its
                    # last reply was cut off so it doesn't assume the
                    # caller heard all of it.
                    try:
                        await openai_ws.send(
                            json.dumps(
                                {
                                    "type": "conversation.item.create",
                                    "item": {
                                        "type": "message",
                                        "role": "system",
                                        "content": [
                                            {
                                                "type": "input_text",
                                                "text": (
                                                    "The caller interrupted your last reply "
                                                    "before it finished; they may not have "
                                                    "heard the end of it. Do not continue or "
                                                    "restart it. Respond to what they say next."
                                                ),
                                            }
                                        ],
                                    },
                                }
                            )
                        )
                    except Exception as e:
                        print(f"[OPENAI] barge-in note failed: {e}")

            ai_audio_item_id = None
            ai_audio_item_sent_ms = 0.0

            await _cancel_cartesia()

        async def _confirm_barge_in(delay_ms: float):
            try:
                await asyncio.sleep(delay_ms / 1000.0)
            except asyncio.CancelledError:
                return
            await _interrupt_ai()

        CONTACT_REQUEST_TEXT = (
            "Could you please provide the concerned person's name and contact "
            "number so we can reach them directly?"
        )
        _IDENTITY_NEGATIVE_RX = re.compile(
            r"^(no|nope|nahi|nahin|नहीं|नही)\b|\bwrong (number|person)\b", re.IGNORECASE
        )

        def _scripted_state_rule(
            transcript: str, meaningful_human: bool, displayable_human: bool
        ) -> Tuple[str, bool]:
            """
            Decide what the model must do for this caller turn in a scripted
            (follow-up) call. Returns (instruction_suffix, skip_response).
            Advances/halts the question pointer as a side effect.
            """
            nonlocal scripted_question_index, scripted_halted, halted_turns
            nonlocal question_delivery_pending, question_interrupted

            head = "\n\nAUTHORITATIVE QUESTION STATE FOR THIS RESPONSE:\n"
            total = len(scripted_questions)
            was_cut_off = question_delivery_pending and question_interrupted
            question_delivery_pending = False
            question_interrupted = False

            idx = min(scripted_question_index, total)
            pending_key = scripted_questions[idx].get("key", "") if idx < total else ""
            kind = classify_non_answer(transcript) if displayable_human else "unclear"
            has_contact = bool(re.search(r"\d{5,}", transcript or ""))

            volunteered_now = False
            if (
                displayable_human
                and pending_key != "team_size"
                and "team_size" not in volunteered_keys
                and any(q.get("key") == "team_size" for q in scripted_questions)
                and volunteers_team_size(transcript)
            ):
                volunteered_keys.add("team_size")
                volunteered_now = True
                print("[FLOW] Caller volunteered team size; it will not be asked later")

            # --- Wrong person / hand-off: stop the survey -------------------
            if (
                not scripted_halted
                and displayable_human
                and (
                    detect_redirect_intent(transcript)
                    or (
                        pending_key == "identity_confirmation"
                        and _IDENTITY_NEGATIVE_RX.search(transcript or "")
                    )
                )
            ):
                scripted_halted = True
                halted_turns = 0
                print(f"[FLOW] Caller redirected/not the right person: {transcript!r}")

            if scripted_halted:
                if halted_turns >= 1 and kind in ("presence", "repeat"):
                    question_delivery_pending = True
                    return (
                        head
                        + "The caller is checking you are there or did not catch your "
                        "last line. Say 'Yes, I'm here.' or 'Sure,' and briefly repeat "
                        f"ONLY this: {CONTACT_REQUEST_TEXT} Ask no survey question."
                    ), False
                halted_turns += 1
                if halted_turns == 1 and not has_contact:
                    question_delivery_pending = True
                    return (
                        head
                        + "The person on the line is NOT the right contact (or said "
                        "someone else will answer). Do NOT ask any survey question and "
                        "do not treat identity as confirmed. Acknowledge in a few words "
                        "using what they said, then ask exactly once: "
                        f"{CONTACT_REQUEST_TEXT}"
                    ), False
                scripted_question_index = total
                return (
                    head
                    + "The caller has answered the contact request (or declined/said "
                    "you already have it). Do NOT ask it again and ask no other "
                    "question. Say 'No problem, thank you.' and then say exactly this "
                    f"closing line, nothing else: {MANDATORY_CLOSING_LINE}"
                ), False

            # --- Every scripted question is already done ---------------------
            if idx >= total:
                return (
                    head
                    + "All scripted questions have been answered. Do not ask any "
                    "question again. If the caller asked something, answer briefly; "
                    "then use the configured closing line once."
                ), False

            current_question = scripted_questions[idx].get("text", "")

            # --- The last question was cut off before the caller heard it ----
            if was_cut_off:
                question_delivery_pending = True
                return (
                    head
                    + "Your previous question was cut off before the caller heard it, "
                    "so it has NOT been answered and must not be counted as answered. "
                    f"The caller just said: \"{transcript}\". Respond briefly to what "
                    "they said (if they are only checking you are there, say 'Yes, I'm "
                    "here.'), then ask exactly this question once: "
                    f"{current_question} Do not restart the introduction."
                ), False

            # --- A real answer: acknowledge it and move on --------------------
            if meaningful_human:
                answered_index = idx
                scripted_question_index = min(idx + 1, total)
                while (
                    scripted_question_index < total
                    and scripted_questions[scripted_question_index].get("key")
                    in volunteered_keys
                ):
                    scripted_question_index += 1
                if scripted_question_index < total:
                    next_question = scripted_questions[scripted_question_index].get(
                        "text", ""
                    )
                    answered_key = scripted_questions[answered_index].get("key")
                    if answered_key == "identity_confirmation":
                        rule = (
                            head
                            + "The caller has just answered the identity question. "
                            "If they confirmed they are the right person, briefly "
                            f"thank them and say exactly: {next_question} "
                            "If they said it is the wrong person or that person is "
                            "unavailable, do not ask it; follow the wrong-person rule "
                            "in your instructions instead."
                        )
                    else:
                        rule = (
                            head
                            + f"Question {answered_index + 1} has just been answered. "
                            "Do not repeat it and do not restart the introduction. "
                            "Acknowledge in a few words by echoing the key words of what "
                            "the caller actually said, specific to THIS answer; do not "
                            "use a generic 'Thank you for sharing that'. If they said they "
                            "don't know, or that someone else will answer, accept it "
                            "with 'No problem' and do not ask it again. Then ask exactly "
                            f"this next question: {next_question}"
                        )
                    rule += (
                        "\nException: if the caller said they are busy, not "
                        "interested, wants to end the call, or reported a "
                        "CorelDRAW crash/closing/not-opening issue, follow those "
                        "rules from your instructions instead of asking the next "
                        "question."
                    )
                    question_delivery_pending = True
                    return rule, False
                return (
                    head
                    + "All scripted questions have been answered. Acknowledge the last "
                    "answer in a few words, do not ask any question again, and use the "
                    "configured closing line now."
                ), False

            # --- Not an answer ---------------------------------------------
            if kind == "presence":
                # The agent already started replying after the caller began
                # speaking ("Hello?" said while the reply was being prepared):
                # that reply answers them, so don't talk over it.
                if (
                    loop.time() < ai_playout_deadline_ts + 0.3
                    and ai_audio_burst_start_ts >= last_user_speech_start_ts - 0.3
                ):
                    question_delivery_pending = True
                    return "", True
                question_delivery_pending = True
                return (
                    head
                    + "The caller is only checking that you are there. Say 'Yes, I'm "
                    "here.' then ask exactly this current question once: "
                    f"{current_question} Do not reintroduce yourself and do not say you "
                    "can hear them now."
                ), False

            question_delivery_pending = True
            if kind == "repeat":
                return (
                    head
                    + "The caller did not catch your last question. Say 'Sure,' and "
                    "repeat or briefly rephrase ONLY this current question in one "
                    f"short sentence: {current_question}"
                ), False

            if volunteered_now:
                return (
                    head
                    + "The caller just told you something that answers a LATER "
                    "question (their team size). Acknowledge it in a few words using "
                    "the key words they said (for example 'Alright, just one "
                    "designer' only if that is what they said) and "
                    "do not ask about team size later. Then ask exactly this current "
                    f"question once: {current_question}"
                ), False

            return (
                head
                + "The audio transcript was not a clear answer. Do not advance to "
                "another question and do not treat the fragment as customer "
                "information. Do not invent anything the caller did not say. If they "
                "are correcting or adding to an earlier answer, acknowledge it in a "
                "few words and continue with the current question. Otherwise briefly "
                "say you did not quite catch it, then ask exactly this current "
                f"question once: {current_question}"
            ), False

        try:
            async for raw in openai_ws:
                evt = json.loads(raw)
                etype = evt.get("type")

                if etype == "error":
                    if evt.get("error", {}).get("code") == "response_cancel_not_active":
                        continue
                    print("[OPENAI ERROR]", evt)
                    continue

                if etype == "response.done":
                    response_in_flight = False

                # Barge-in.
                if etype == "input_audio_buffer.speech_started":
                    # Ignore user speech completely until intro is over.
                    if not intro_completed or loop.time() < intro_accept_user_after_ts:
                        continue

                    last_user_activity_ts = loop.time()
                    last_user_speech_start_ts = last_user_activity_ts

                    if presence_prompt_sent:
                        presence_prompt_sent = False
                        presence_prompt_sent_ts = 0.0
                        presence_prompt_ai_done_ts = 0.0
                        presence_check_in_progress = False
                        presence_attempts = 0

                    now_sp = loop.time()
                    audible = now_sp < ai_playout_deadline_ts
                    # A reply the model is still generating counts as "about to
                    # be heard": callers say "Hello?" while waiting for it, and
                    # cutting it off just makes the wait longer.
                    ai_pending = _ai_reply_pending(now_sp)

                    if BARGE_IN_CONFIRM_MS > 0 and (audible or ai_pending):
                        # Wait to see whether this is the caller really talking
                        # or a short sound ("Hello?", cough, noise) before
                        # cutting the agent off. Right after a reply starts the
                        # sound must also outlast the grace window.
                        if audible:
                            grace_left_ms = max(
                                0.0,
                                (
                                    ai_audio_burst_start_ts
                                    + AI_BARGE_IN_GRACE_MS / 1000.0
                                    - now_sp
                                )
                                * 1000.0,
                            )
                        else:
                            grace_left_ms = float(AI_BARGE_IN_GRACE_MS)
                        confirm_ms = max(float(BARGE_IN_CONFIRM_MS), grace_left_ms)
                        if pending_barge_in is None or pending_barge_in.done():
                            pending_barge_in = asyncio.create_task(
                                _confirm_barge_in(confirm_ms)
                            )
                    else:
                        await _interrupt_ai()
                    continue

                if etype == "input_audio_buffer.speech_stopped":
                    lat_speech_stopped_ts = loop.time()
                    if pending_barge_in and not pending_barge_in.done():
                        pending_barge_in.cancel()
                        ignored_noise_burst = True
                        print(
                            "[BARGE-IN] Ignored short sound while AI was speaking"
                        )
                    pending_barge_in = None
                    continue

                # User transcript.
                if etype == "conversation.item.input_audio_transcription.completed":
                    if not intro_completed or loop.time() < intro_accept_user_after_ts:
                        continue

                    raw_transcript = (evt.get("transcript") or "").strip()
                    awaiting_user_transcript = False

                    if is_hallucination(raw_transcript):
                        print(f"[HALLUCINATION IGNORED] {raw_transcript}")
                        _flush_pending_ai_texts()
                        continue

                    transcript = clean_user_transcript(raw_transcript)

                    if ignored_noise_burst:
                        ignored_noise_burst = False
                        if scripted_questions:
                            # A short real answer ("Yes", "No", "only one")
                            # spoken while the agent was talking or about to
                            # talk must not be thrown away: that is the caller
                            # speaking and the agent "not hearing" them. Only
                            # greetings ("Hello?") and noise are dropped.
                            burst_key = (
                                scripted_questions[scripted_question_index].get("key", "")
                                if scripted_question_index < len(scripted_questions)
                                else ""
                            )
                            real_answer = (
                                is_meaningful_followup_answer(transcript, burst_key)
                                and classify_non_answer(transcript) == "unclear"
                            )
                        else:
                            real_answer = is_meaningful_user_transcript(
                                transcript, during_ai=True
                            )

                        if not real_answer:
                            print(f"[NOISE BURST IGNORED] {transcript!r}")
                            _flush_pending_ai_texts()
                            continue

                        if scripted_questions:
                            print(
                                f"[BARGE-IN] Short sound turned out to be a real answer: {transcript!r}"
                            )
                            # Stop the stale reply, then answer the caller.
                            await _interrupt_ai()
                            awaiting_user_transcript = False

                    if is_echo_of_recent_ai_text(
                        transcript, recent_ai_texts, loop.time(), ECHO_WINDOW_SEC
                    ):
                        print(f"[ECHO IGNORED] {transcript!r} matches recent AI speech")
                        _flush_pending_ai_texts()
                        continue

                    if looks_like_scripted_agent_text(transcript):
                        print(
                            f"[SCRIPTED TEXT IGNORED] {transcript!r} looks like the "
                            f"agent's own script, not caller speech"
                        )
                        _flush_pending_ai_texts()
                        continue

                    displayable_human = bool(
                        transcript
                        and transcript.upper() != "[NO_SPEECH]"
                        and len(transcript) > 1
                    )

                    if displayable_human:
                        last_user_activity_ts = loop.time()

                    # Keep strict filter only for business actions, not console visibility.
                    during_ai = loop.time() < (ai_playout_deadline_ts + 0.25)
                    if scripted_questions:
                        pending_question_key = ""
                        if scripted_question_index < len(scripted_questions):
                            pending_question_key = scripted_questions[
                                scripted_question_index
                            ].get("key", "")
                        meaningful_human = bool(
                            displayable_human
                            and is_meaningful_followup_answer(
                                transcript, pending_question_key
                            )
                        )
                    else:
                        meaningful_human = bool(
                            displayable_human
                            and is_meaningful_user_transcript(
                                transcript, during_ai=during_ai
                            )
                        )

                    # Always save non-empty user transcript so console shows what happened.
                    if displayable_human and call_sid:
                        ts_h = datetime.utcnow().isoformat() + "Z"

                        try:
                            if last_ai_saved_iso and last_ai_saved_mono is not None:
                                if (
                                    loop.time() - last_ai_saved_mono
                                ) <= REORDER_WINDOW_SEC:
                                    ts_h = _iso_minus_ms(last_ai_saved_iso, 1)
                        except Exception:
                            pass

                        add_msg(call_sid, "human", transcript, ts=ts_h)

                    # Only meaningful user turns affect business logic.
                    if (
                        meaningful_human
                        and call_sid
                        and not is_custom_call_sid(call_sid)
                    ):
                        # These write to MySQL. Run them off the event loop so
                        # they neither delay the reply nor stall call audio.
                        phone = (calls_meta.get(call_sid) or {}).get("phone") or ""
                        run_db_in_background(mark_attempt_responded, call_sid)
                        run_db_in_background(
                            maybe_flag_remote_access, call_sid, phone, transcript
                        )
                        run_db_in_background(
                            maybe_flag_connect_request, call_sid, phone, transcript
                        )

                    # Always flush pending AI after transcript completion.
                    _flush_pending_ai_texts()

                    # Keep hangup detection based on any displayable transcript.
                    if (
                        displayable_human
                        and has_hangup_intent(transcript)
                        and not hangup_initiated
                    ):
                        user_requested_hangup = True
                        hangup_initiated = True

                        await _send_exotel_clear()
                        await _force_ai_farewell()

                        if call_sid:
                            _schedule_hangup_once(
                                call_sid,
                                _delay_for_text(FAREWELL_TEXT, extra=0.4),
                                "user_hangup",
                            )

                    elif openai_ws:
                        response_instructions = _session_custom_instructions
                        skip_response = False

                        if scripted_questions:
                            state_rule, skip_response = _scripted_state_rule(
                                transcript, meaningful_human, displayable_human
                            )
                            response_instructions = (
                                (response_instructions or "") + state_rule
                            )

                        if not skip_response:
                            now_rc = loop.time()
                            if lat_speech_stopped_ts:
                                print(
                                    "[LATENCY] caller stopped speaking -> response "
                                    f"requested {(now_rc - lat_speech_stopped_ts) * 1000:.0f}ms "
                                    "(VAD wait + transcription)"
                                )
                            lat_response_create_ts = now_rc
                            last_response_create_ts = now_rc
                            response_in_flight = True
                            await openai_ws.send(
                                json.dumps(
                                    build_response_create_event(response_instructions)
                                )
                            )
                        else:
                            print(
                                f"[FLOW] Skipped response to {transcript!r}: the agent "
                                "is already replying to the caller"
                            )

                    continue

                # -----------------------------
                # OPENAI audio mode, non-Cartesia
                # -----------------------------
                if not use_cartesia:
                    if etype in ("response.audio.delta", "response.output_audio.delta"):
                        b64 = evt.get("delta")

                        if b64 and stream_sid and not awaiting_user_transcript:
                            try:
                                # OpenAI g711_ulaw -> Exotel PCM16.
                                pcm16_b64 = _ulaw_b64_to_pcm16_b64(b64)

                                now = loop.time()
                                dur = _estimate_ulaw_seconds_from_b64(b64)

                                if now >= ai_playout_deadline_ts:
                                    ai_audio_burst_start_ts = now

                                ai_playout_deadline_ts = (
                                    max(ai_playout_deadline_ts, now) + dur
                                )
                                last_ai_end_ts = ai_playout_deadline_ts

                                item_id = evt.get("item_id")
                                if item_id and item_id != ai_audio_item_id:
                                    ai_audio_item_id = item_id
                                    ai_audio_item_sent_ms = 0.0
                                ai_audio_item_sent_ms += dur * 1000.0

                                await _send_exotel_media(pcm16_b64)
                            except Exception as e:
                                print("[WS] OpenAI audio conversion/send failed:", e)

                        continue

                    if etype in (
                        "response.audio_transcript.delta",
                        "response.output_audio_transcript.delta",
                    ):
                        rid = (evt.get("response_id") or "r").strip()
                        response_text_buffers[rid] = response_text_buffers.get(
                            rid, ""
                        ) + (evt.get("delta") or "")
                        continue

                    if etype in (
                        "response.audio_transcript.done",
                        "response.output_audio_transcript.done",
                    ):
                        rid = (evt.get("response_id") or "r").strip()
                        full_text = (
                            evt.get("transcript")
                            or response_text_buffers.pop(rid, "")
                            or ""
                        ).strip()

                        if full_text and call_sid:
                            if rid in finalized_ai_response_ids:
                                continue

                            finalized_ai_response_ids.add(rid)

                            _queue_or_save_ai_text(full_text)

                            if presence_check_in_progress:
                                presence_prompt_ai_done_ts = max(
                                    loop.time(), ai_playout_deadline_ts
                                )
                                presence_check_in_progress = False

                            if loop.time() >= suppress_ai_farewell_until_ts:
                                norm = _normalize_for_match(full_text)
                                farewell = (NORMALIZED_FAREWELL in norm) or any(
                                    h in norm for h in AI_FAREWELL_HINTS_NORM
                                )

                                if farewell and not presence_prompt_sent and call_sid:
                                    _schedule_hangup_once(
                                        call_sid,
                                        _delay_for_text(full_text, extra=0.4),
                                        "ai_farewell",
                                    )

                        continue

                    if etype == "response.done":
                        rid = _get_response_id(evt) or current_openai_response_id

                        if rid and rid not in finalized_ai_response_ids and call_sid:
                            raw_text = (
                                response_text_buffers.pop(rid, "") or ""
                            ).strip()

                            if raw_text:
                                finalized_ai_response_ids.add(rid)
                                _queue_or_save_ai_text(raw_text)

                        # Unlock caller audio only after response.done + playout buffer.
                        if intro_in_progress and not intro_completed:
                            intro_in_progress = False
                            intro_completed = True
                            intro_accept_user_after_ts = (
                                max(loop.time(), ai_playout_deadline_ts) + 0.35
                            )
                            print(
                                "[INTRO] Initial greeting playback finished; caller audio is now enabled"
                            )

                        continue

                    continue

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

                    delta_ctx = cartesia_ctx_by_response_id[rid]

                    # Text still arriving for a reply the caller already
                    # interrupted must not revive its (cancelled) context.
                    if delta_ctx in cancelled_contexts:
                        continue

                    cartesia_active_context_id = delta_ctx

                    response_text_buffers[rid] = response_text_buffers.get(rid, "") + td

                    if (
                        CARTESIA_STREAM_SENTENCES
                        and not intro_in_progress
                        and cartesia_ws is not None
                        and cartesia_send_generation is not None
                    ):
                        buf = response_text_buffers[rid]
                        sent_idx = stream_sent_idx.get(rid, 0)
                        cut = _last_sentence_boundary(buf, sent_idx)
                        chunk = buf[sent_idx:cut].strip() if cut > sent_idx else ""
                        already_words = sum(
                            len(t.split()) for t in stream_sent_texts.get(rid, [])
                        )
                        if chunk and already_words + len(chunk.split()) <= MAX_STREAMED_WORDS:
                            try:
                                async with cartesia_send_lock:
                                    await cartesia_send_generation(
                                        cartesia_ws,
                                        delta_ctx,
                                        chunk,
                                        continue_flag=True,
                                        max_buffer_delay_ms=0,
                                    )
                            except Exception as e:
                                # Leave it unsent; the end-of-reply send will
                                # include it.
                                print(f"[CARTESIA] stream chunk send failed: {e}")
                            else:
                                stream_sent_idx[rid] = cut
                                stream_sent_texts.setdefault(rid, []).append(chunk)
                                if len(stream_sent_texts[rid]) == 1 and lat_response_create_ts:
                                    print(
                                        "[LATENCY] first sentence handed to TTS "
                                        f"{(loop.time() - lat_response_create_ts) * 1000:.0f}ms "
                                        "after response.create"
                                    )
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

                    # Build full response text, clamp it, then send the rest to
                    # Cartesia. Sentences already streamed during generation are
                    # not sent again; only the held-back tail is, closing the
                    # context.
                    buffered_text = response_text_buffers.pop(rid, "")
                    streamed_chunks = stream_sent_texts.pop(rid, [])
                    streamed_idx = stream_sent_idx.pop(rid, 0)
                    streamed = bool(streamed_chunks and buffered_text)

                    if streamed:
                        tail_raw = buffered_text[streamed_idx:].strip()
                        if bypass_clamp_next_response:
                            tail_text = tail_raw
                        else:
                            tail_text = clamp_llm_response(tail_raw) if tail_raw else ""
                        bypass_clamp_next_response = False
                        full_text = " ".join(streamed_chunks + [tail_raw]).strip()
                        final_text = " ".join(streamed_chunks + [tail_text]).strip()
                        send_text = tail_text
                    else:
                        full_text = (buffered_text or done or "").strip()
                        if bypass_clamp_next_response:
                            final_text = full_text
                            bypass_clamp_next_response = False
                        else:
                            final_text = clamp_llm_response(full_text)
                        send_text = final_text

                    if full_text and len(full_text.split()) > len(final_text.split()):
                        print(
                            "[GUARD] Response clamped:",
                            len(full_text.split()),
                            "->",
                            len(final_text.split()),
                        )

                    if cartesia_ws is None:
                        await _ensure_cartesia_connected()

                    ctx = cartesia_ctx_by_response_id.get(rid)

                    if not ctx:
                        ctx = f"ctx-{uuid.uuid4().hex}"
                        cartesia_ctx_by_response_id[rid] = ctx

                    cartesia_active_context_id = ctx

                    # This only applies to old fallback OpenAI-generated intro.
                    # Fast intro is handled by _send_fast_cartesia_intro().
                    if (
                        intro_in_progress
                        and not intro_completed
                        and not intro_cartesia_ctx_id
                    ):
                        intro_in_progress = False
                        intro_cartesia_ctx_id = ctx
                        print(
                            "[INTRO] Greeting text ready; waiting for Cartesia playback to finish"
                        )

                    if cartesia_ws is not None and cartesia_send_generation is not None:
                        if streamed and ctx in cancelled_contexts:
                            # Interrupted mid-reply: nothing more to say.
                            pass
                        elif streamed and not send_text:
                            # Everything went out as chunks; close the context
                            # with a minimal final message.
                            async with cartesia_send_lock:
                                await cartesia_send_generation(
                                    cartesia_ws,
                                    ctx,
                                    " ",
                                    continue_flag=False,
                                    max_buffer_delay_ms=0,
                                )
                        elif streamed:
                            async with cartesia_send_lock:
                                await cartesia_send_generation(
                                    cartesia_ws,
                                    ctx,
                                    send_text,
                                    continue_flag=False,
                                    max_buffer_delay_ms=0,
                                )
                        else:
                            async with cartesia_send_lock:
                                await cartesia_send_generation(
                                    cartesia_ws,
                                    ctx,
                                    send_text,
                                    continue_flag=False,
                                )

                    # Save transcript to DB/memory. Store what user hears.
                    if final_text and call_sid:
                        _queue_or_save_ai_text(final_text)

                        if presence_check_in_progress:
                            presence_prompt_ai_done_ts = max(
                                loop.time(), ai_playout_deadline_ts
                            )
                            presence_check_in_progress = False

                        if loop.time() >= suppress_ai_farewell_until_ts:
                            norm = _normalize_for_match(final_text)
                            farewell = (NORMALIZED_FAREWELL in norm) or any(
                                h in norm for h in AI_FAREWELL_HINTS_NORM
                            )

                            if farewell and not presence_prompt_sent and call_sid:
                                _schedule_hangup_once(
                                    call_sid,
                                    _delay_for_text(final_text, extra=0.4),
                                    "ai_farewell",
                                )

                        if user_requested_hangup and call_sid:
                            _schedule_hangup_once(
                                call_sid,
                                _delay_for_text(FAREWELL_TEXT, extra=0.4),
                                "user_hangup",
                            )

                    cartesia_ctx_by_response_id.pop(rid, None)
                    continue

                # Fallback: sometimes OpenAI emits response.done without text.done.
                if etype == "response.done":
                    rid = _get_response_id(evt) or current_openai_response_id

                    if rid and rid not in finalized_ai_response_ids and call_sid:
                        raw_text = (response_text_buffers.get(rid) or "").strip()

                        if raw_text:
                            finalized_ai_response_ids.add(rid)
                            response_text_buffers.pop(rid, None)

                            # Sentences already streamed to Cartesia must not be
                            # spoken a second time; only the tail is still unsent.
                            fb_chunks = stream_sent_texts.pop(rid, [])
                            fb_idx = stream_sent_idx.pop(rid, 0)
                            fb_send_text = (
                                (raw_text[fb_idx:].strip() or " ") if fb_chunks else None
                            )

                            if bypass_clamp_next_response:
                                final_text = raw_text
                                bypass_clamp_next_response = False
                            else:
                                final_text = clamp_llm_response(raw_text)

                                if len(raw_text.split()) > len(final_text.split()):
                                    print(
                                        "[GUARD] Response clamped:",
                                        len(raw_text.split()),
                                        "->",
                                        len(final_text.split()),
                                    )

                            await _ensure_cartesia_connected()

                            if (
                                cartesia_ws is not None
                                and cartesia_send_generation is not None
                            ):
                                ctx_id = (
                                    cartesia_ctx_by_response_id.get(rid)
                                    or f"ctx-{uuid.uuid4().hex}"
                                )
                                cartesia_ctx_by_response_id[rid] = ctx_id
                                cartesia_active_context_id = ctx_id

                                if (
                                    intro_in_progress
                                    and not intro_completed
                                    and not intro_cartesia_ctx_id
                                ):
                                    intro_in_progress = False
                                    intro_cartesia_ctx_id = ctx_id
                                    print(
                                        "[INTRO] Greeting text ready; waiting for Cartesia playback to finish"
                                    )

                                async with cartesia_send_lock:
                                    if fb_send_text is not None:
                                        await cartesia_send_generation(
                                            cartesia_ws,
                                            ctx_id,
                                            fb_send_text,
                                            continue_flag=False,
                                            max_buffer_delay_ms=0,
                                        )
                                    else:
                                        await cartesia_send_generation(
                                            cartesia_ws,
                                            ctx_id,
                                            final_text,
                                            continue_flag=False,
                                        )

                            cartesia_ctx_by_response_id.pop(rid, None)

                            _queue_or_save_ai_text(final_text)

                            if loop.time() >= suppress_ai_farewell_until_ts:
                                norm = _normalize_for_match(final_text)
                                farewell = (NORMALIZED_FAREWELL in norm) or any(
                                    h in norm for h in AI_FAREWELL_HINTS_NORM
                                )

                                if farewell and not presence_prompt_sent and call_sid:
                                    _schedule_hangup_once(
                                        call_sid,
                                        _delay_for_text(final_text, extra=0.4),
                                        "ai_farewell",
                                    )

        except Exception as e:
            print("[OPENAI] openai_to_exotel error:", e)

    silence_task = asyncio.create_task(_silence_watcher())

    async def _openai_to_exotel_with_reconnect():
        """
        Wrapper that retries openai_to_exotel up to 2 times on disconnect.
        If OpenAI WebSocket drops mid-call, reconnects and resumes listening.
        """
        nonlocal openai_ws
        max_reconnects = 2
        attempt = 0

        while True:
            await openai_to_exotel()

            # openai_to_exotel returned — means OpenAI WS closed or errored
            if hangup_initiated:
                return

            attempt += 1
            if attempt > max_reconnects:
                print(f"[OPENAI] Max reconnect attempts ({max_reconnects}) reached")
                return

            print(f"[OPENAI] Connection lost. Reconnecting ({attempt}/{max_reconnects})...")
            await asyncio.sleep(0.5)

            try:
                openai_ws = await open_openai_session(
                    custom_instructions=_session_custom_instructions
                )
                print(f"[OPENAI] Reconnected successfully (attempt {attempt})")
            except Exception as e:
                print(f"[OPENAI] Reconnect failed: {e}")
                return

    try:
        await asyncio.gather(exotel_to_openai(), _openai_to_exotel_with_reconnect())

    finally:
        if silence_task and not silence_task.done():
            silence_task.cancel()

        if hangup_task and not hangup_task.done():
            hangup_task.cancel()

        if openai_connect_task and not openai_connect_task.done():
            openai_connect_task.cancel()
            await asyncio.gather(openai_connect_task, return_exceptions=True)

        if cartesia_rx_task and not cartesia_rx_task.done():
            cartesia_rx_task.cancel()
            await asyncio.gather(cartesia_rx_task, return_exceptions=True)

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

        # if call_sid:
        #     # Fallback: when Exotel media stream closes after an answered call,
        #     # keep DB/queue from staying stuck in active/in_progress state.
        #     # Exotel terminal webhook remains the preferred source of truth.
        #     try:
        #         update_call_status_in_db(call_sid, "completed")
        #     except Exception as e:
        #         print("[WS] fallback update_call_status_in_db failed:", e)

        #     try:
        #         update_queue_from_exotel_status(call_sid, "completed")
        #     except Exception as e:
        #         print("[WS] fallback update_queue_from_exotel_status failed:", e)
        if call_sid:
            # Mark stream closed BEFORE scheduling summary, so summary worker can
            # safely wait for the final transcript flush and then generate once.
            mark_media_stream_closed(call_sid)

            # Exotel terminal webhook is preferred, but on live it may not arrive.
            # Closing media stream means this answered call has ended, so run the
            # same terminal side effects here too: status, queue wakeup, follow-up,
            # summary generation, and recording download.
            _finalize_call_from_media_close(call_sid, "completed")

    print("[WS] Exotel media stream session finished")
