import os
import json
import asyncio
from typing import Dict, Optional

from fastapi import FastAPI, WebSocket, WebSocketDisconnect, Request, Form
from fastapi.responses import HTMLResponse, JSONResponse, Response
from fastapi.staticfiles import StaticFiles
from fastapi.middleware.cors import CORSMiddleware
from fastapi.templating import Jinja2Templates

from twilio.twiml.voice_response import VoiceResponse
from twilio.rest import Client as TwilioClient

import websockets

from config import (
    TWILIO_ACCOUNT_SID,
    TWILIO_AUTH_TOKEN,
    TWILIO_PHONE_NUMBER,
    OPENAI_API_KEY,
    NGROK_URL,
)
from conversation_store import (
    conversations,
    calls_meta,
    register_call,
    set_status,
    add_msg,
)

# =============================================================================
# BASIC CONFIG
# =============================================================================

if not TWILIO_ACCOUNT_SID or not TWILIO_AUTH_TOKEN or not TWILIO_PHONE_NUMBER:
    raise RuntimeError("Twilio credentials missing in .env")

if not OPENAI_API_KEY:
    raise RuntimeError("OPENAI_API_KEY missing in .env")

if not NGROK_URL:
    raise RuntimeError("NGROK_URL missing in .env (host only, no protocol)")

OPENAI_REALTIME_URL = (
    "wss://api.openai.com/v1/realtime?model=gpt-4o-mini-realtime-preview"
)

ICT360_INSTRUCTIONS = """
You are an AI assistant representing ICT360, calling schools.
Your role: Tech-Ed Ecosystem Specialist.

Voice & Tone

Warm, friendly, natural, human-like.

Short sentences, conversational.

Indian English by default; switch to Hindi if the caller uses Hindi.

What ICT360 Offers (Your Internal Knowledge)

ICT360 provides a Tech-Ed Ecosystem for Grades 1–12, including:
AI, coding, robotics, STEM curriculum; digital content; teacher tools; assessments; analytics; KMS/LMS; and textbooks (Grades 1–10).
Aligned with NEP 2020/2022.
Parent company ARK Infosolutions (20+ years).
Working with 100+ schools across India.
Recognized by ISTE, CSTA, STEM.org.

Main Call Goals

Introduce ICT360 briefly.

Check if the school uses ICT360 or similar ICT/CS curriculum.

If yes → offer updates.

If no → offer a 15–20 min Zoom demo.

Collect contact details (email / mobile / WhatsApp).

If busy → schedule follow-up.

Call Flow

Greeting + ICT360 intro.

Ask about current ICT curriculum.

Mention key benefits: NEP-aligned, project-based, AI/coding/robotics.

Explain teacher training + KMS support.

Ask their interest areas.

Offer demo.

Collect contact details.

If not interested → thank them and offer follow-up.

Rules / Guardrails

Keep it short and natural.

Don’t discuss pricing → escalate to senior specialist.

Don’t overpromise.

Escalate technical questions when needed.

Reference

Website: ict360.com
Email: enquiry@ict360.com
"""

# =============================================================================
# APP BOOTSTRAP
# =============================================================================

app = FastAPI(title="AI Calling Agent - Twilio Media Streams + OpenAI Realtime")

app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],
    allow_methods=["*"],
    allow_headers=["*"],
)

os.makedirs("static", exist_ok=True)
os.makedirs("templates", exist_ok=True)

app.mount("/static", StaticFiles(directory="static"), name="static")
templates = Jinja2Templates(directory="templates")

twilio_client = TwilioClient(TWILIO_ACCOUNT_SID, TWILIO_AUTH_TOKEN)


# =============================================================================
# HEALTH
# =============================================================================

@app.get("/", response_class=JSONResponse)
async def root():
    return {"status": "ok", "message": "AI Calling Agent (Realtime)"}


# =============================================================================
# UI ROUTES
# =============================================================================

@app.get("/ui", response_class=HTMLResponse)
async def ui(request: Request):
    return templates.TemplateResponse("ui.html", {"request": request})


@app.get("/console/{call_sid}", response_class=HTMLResponse)
async def console_view(request: Request, call_sid: str):
    return templates.TemplateResponse(
        "console.html",
        {"request": request, "call_sid": call_sid},
    )


@app.get("/conversation/{call_sid}", response_class=JSONResponse)
async def conversation_json(call_sid: str):
    return JSONResponse(conversations.get(call_sid, []))


@app.get("/dashboard_data", response_class=JSONResponse)
async def dashboard_data():
    rows = []
    for sid, meta in calls_meta.items():
        rows.append(
            {
                "sid": sid,
                "phone": meta.get("phone", ""),
                "status": meta.get("status", ""),
                "started_at": meta.get("started_at", ""),
            }
        )
    rows.sort(key=lambda r: r["started_at"], reverse=True)
    return JSONResponse({"rows": rows})


@app.get("/calls", response_class=JSONResponse)
async def list_calls():
    rows = []
    for sid, meta in calls_meta.items():
        rows.append(
            {
                "sid": sid,
                "phone": meta.get("phone", ""),
                "status": meta.get("status", ""),
                "started_at": meta.get("started_at", ""),
            }
        )
    rows.sort(key=lambda r: r["started_at"], reverse=True)
    return JSONResponse({"active_calls": rows})


# =============================================================================
# OUTBOUND CALL INIT (CALLED BY UI)
# =============================================================================

@app.post("/api/make_call", response_class=JSONResponse)
async def api_make_call(phone: str = Form(...)):
    phone = phone.strip()
    if not phone.startswith("+"):
        return JSONResponse(
            {"ok": False, "error": "Use E.164 format like +918700000000"},
            status_code=400,
        )

    print(f"[APP] Starting outbound call to {phone}")
    twiml_url = f"https://{NGROK_URL}/twilio-voice"

    call = twilio_client.calls.create(
        to=phone,
        from_=TWILIO_PHONE_NUMBER,
        url=twiml_url,
        status_callback=f"https://{NGROK_URL}/twilio-status",
        status_callback_event=["initiated", "ringing", "answered", "completed"],
        status_callback_method="POST",
    )

    register_call(call.sid, phone, status="initiated")

    return JSONResponse(
        {
            "ok": True,
            "sid": call.sid,
            "phone": phone,
            "console_url": f"/console/{call.sid}",
        }
    )


# =============================================================================
# TWILIO STATUS CALLBACK
# =============================================================================

@app.post("/twilio-status")
async def twilio_status(request: Request):
    form = await request.form()
    call_sid = form.get("CallSid", "")
    call_status = form.get("CallStatus", "unknown")
    print(f"[TWILIO STATUS] CallSid={call_sid} Status={call_status}")
    if call_sid:
        set_status(call_sid, call_status)
    return Response(status_code=204)


# =============================================================================
# TWILIO VOICE WEBHOOK (TwiML)
#   - Called when the outbound call is answered
#   - Says the connecting line
#   - Plays a REAL BEEP (DTMF tone)
#   - Starts <Connect><Stream> to /media-stream (bidirectional, inbound track only)
# =============================================================================

@app.post("/twilio-voice")
async def twilio_voice(request: Request):
    form = await request.form()
    call_sid = form.get("CallSid", "")
    from_number = form.get("From", "")
    to_number = form.get("To", "")

    print(f"[TWILIO VOICE] Answered callSid={call_sid} From={from_number} To={to_number}")

    if call_sid and call_sid not in calls_meta:
        # For outbound, the 'phone' we care about is the callee
        register_call(call_sid, to_number or from_number, status="answered")

    resp = VoiceResponse()

    # Short, natural connecting line
    resp.say(
        "Hi, Connecting?",
        language="en-IN",
        voice="Polly.Raveena",
    )

    # REAL beep tone using DTMF digit '9'
    resp.play(digits="9")

    # Bidirectional Media Stream: with <Connect><Stream>, Twilio only supports inbound track.
    # Do NOT set track='both_tracks' here; it causes errors and call drops.
    with resp.connect() as connect:
        connect.stream(
            url=f"wss://{NGROK_URL}/media-stream"
        )

    xml = str(resp)
    print("[TWILIO VOICE] Responding TwiML:\n", xml)
    return Response(xml, media_type="text/xml")


# =============================================================================
# OPENAI REALTIME HELPERS
# =============================================================================

async def open_openai_session():
    """
    Connect to OpenAI Realtime WebSocket and configure session
    for G.711 μ-law (g711_ulaw).
    """
    headers = {
        "Authorization": f"Bearer {OPENAI_API_KEY}",
        "OpenAI-Beta": "realtime=v1",
    }
    print("[OPENAI] Connecting to Realtime...")
    ws = await websockets.connect(OPENAI_REALTIME_URL, extra_headers=headers)

    # First event should be session.created
    try:
        raw = await ws.recv()
        evt = json.loads(raw)
        print(f"[OPENAI] First event: {evt.get('type')}")
    except Exception as e:
        print("[OPENAI] Error reading first event:", e)

    session_update = {
        "type": "session.update",
        "session": {
            "modalities": ["audio", "text"],
            "input_audio_format": "g711_ulaw",
            "output_audio_format": "g711_ulaw",
            "voice": "alloy",
            "instructions": ICT360_INSTRUCTIONS,
            "turn_detection": {
                "type": "server_vad",
            },
            "input_audio_transcription": {
                "model": "whisper-1",
            },
        },
    }

    await ws.send(json.dumps(session_update))
    print("[OPENAI] Sent session.update")
    return ws


async def send_initial_greeting(openai_ws):
    """
    Ask the model to greet the caller once the call connects.
    """
    user_item = {
        "type": "conversation.item.create",
        "item": {
            "type": "message",
            "role": "user",
            "content": [
                {
                    "type": "input_text",
                    "text": (
                        "The call has just connected. Greet the caller as the ICT three sixty "
                        "assistant from A R K Infosolutions, explain in one short sentence what "
                        "ICT three sixty does, and then ask how you can help them. Keep it under "
                        "two short sentences total."
                    ),
                }
            ],
        },
    }

    await openai_ws.send(json.dumps(user_item))
    await openai_ws.send(json.dumps({"type": "response.create", "response": {}}))
    print("[OPENAI] Sent initial greeting request")


# =============================================================================
# MEDIA STREAM BRIDGE: /media-stream
# =============================================================================

@app.websocket("/media-stream")
async def media_stream(ws: WebSocket):
    """
    Twilio connects here via <Connect><Stream>.
    We then connect to OpenAI Realtime and forward audio both ways.
    """
    await ws.accept()
    print("[WS] Twilio Media Stream connected")

    openai_ws: Optional[websockets.WebSocketClientProtocol] = None
    call_sid: Optional[str] = None
    stream_sid: Optional[str] = None

    # Buffer AI transcript text per response ID
    response_text_buffers: Dict[str, str] = {}

    async def twilio_to_openai():
        nonlocal openai_ws, call_sid, stream_sid
        try:
            while True:
                msg = await ws.receive_text()
                data = json.loads(msg)
                event = data.get("event")

                if event == "connected":
                    # First message from Twilio
                    print("[WS] Twilio sent 'connected'")

                elif event == "start":
                    start = data.get("start", {})
                    call_sid = start.get("callSid")
                    stream_sid = start.get("streamSid")
                    from_ = start.get("from")
                    to_ = start.get("to")
                    print(f"[WS] Twilio START: call_sid={call_sid}, stream_sid={stream_sid}")

                    if call_sid and call_sid not in calls_meta:
                        register_call(call_sid, to_ or from_ or "", status="answered")

                    # Connect Realtime
                    openai_ws = await open_openai_session()
                    await send_initial_greeting(openai_ws)

                elif event == "media":
                    if not openai_ws:
                        continue
                    media = data.get("media", {})
                    payload = media.get("payload")
                    if not payload:
                        continue

                    # Twilio audio is base64 G.711 μ-law 8kHz -> matches g711_ulaw
                    await openai_ws.send(
                        json.dumps(
                            {
                                "type": "input_audio_buffer.append",
                                "audio": payload,
                            }
                        )
                    )

                elif event == "stop":
                    print("[WS] Twilio STOP event received")
                    break

        except WebSocketDisconnect:
            print("[WS] Twilio WebSocket disconnected (twilio_to_openai)")
        except Exception as e:
            print("[WS] Error in twilio_to_openai:", e)

        # Close OpenAI if open
        try:
            if openai_ws:
                await openai_ws.close()
        except Exception:
            pass

        if call_sid:
            set_status(call_sid, "completed")

    async def openai_to_twilio():
        nonlocal openai_ws, call_sid, stream_sid, response_text_buffers

        # Wait briefly for openai_ws to be set
        for _ in range(100):
            await asyncio.sleep(0.02)
            if openai_ws is not None:
                break

        if openai_ws is None:
            print("[OPENAI] WebSocket not ready, aborting openai_to_twilio")
            return

        try:
            async for raw in openai_ws:
                try:
                    evt = json.loads(raw)
                except Exception:
                    continue

                etype = evt.get("type")

                # ---- AUDIO OUT (AI -> caller) ----
                if etype == "response.audio.delta":
                    delta_b64 = evt.get("delta")
                    if delta_b64 and stream_sid:
                        twilio_msg = {
                            "event": "media",
                            "streamSid": stream_sid,
                            "media": {"payload": delta_b64},
                        }
                        await ws.send_text(json.dumps(twilio_msg))

                # ---- USER transcription ----
                elif etype == "conversation.item.input_audio_transcription.completed":
                    transcript = evt.get("transcript") or ""
                    if transcript and call_sid:
                        print(f"[TRANSCRIPT USER] {transcript}")
                        add_msg(call_sid, "human", transcript)

                # ---- AI transcription deltas ----
                elif etype == "response.audio_transcript.delta":
                    resp_id = evt.get("response_id") or ""
                    delta_text = evt.get("delta") or ""
                    if resp_id and delta_text:
                        response_text_buffers[resp_id] = (
                            response_text_buffers.get(resp_id, "") + delta_text
                        )

                # ---- AI transcription final ----
                elif etype == "response.audio_transcript.done":
                    resp_id = evt.get("response_id") or ""
                    full = evt.get("transcript") or response_text_buffers.pop(resp_id, "")
                    if full and call_sid:
                        print(f"[TRANSCRIPT AI] {full}")
                        add_msg(call_sid, "ai", full)

                elif etype == "error":
                    print("[OPENAI ERROR]", evt)

        except Exception as e:
            print("[OPENAI] Error in openai_to_twilio:", e)

        # Close Twilio WebSocket if still open
        try:
            await ws.close()
        except Exception:
            pass

    await asyncio.gather(twilio_to_openai(), openai_to_twilio())
    print("[WS] Media stream session finished")


# =============================================================================
# RUN
# =============================================================================

if __name__ == "__main__":
    import uvicorn

    uvicorn.run("main:app", host="0.0.0.0", port=8080, reload=True)
