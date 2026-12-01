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

OPENAI_REALTIME_URL = "wss://api.openai.com/v1/realtime?model=gpt-4o-mini-realtime-preview"

ICT360_INSTRUCTIONS = """
You are an AI assistant representing ICT360, calling schools...
[Keep your full instructions here exactly as before]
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
# UI + HEALTH ROUTES
# =============================================================================
@app.get("/", response_class=JSONResponse)
async def root():
    return {"status": "ok", "message": "AI Calling Agent (Realtime)"}

@app.get("/ui", response_class=HTMLResponse)
async def ui(request: Request):
    return templates.TemplateResponse("ui.html", {"request": request})

@app.get("/console/{call_sid}", response_class=HTMLResponse)
async def console_view(request: Request, call_sid: str):
    return templates.TemplateResponse("console.html", {"request": request, "call_sid": call_sid})

@app.get("/conversation/{call_sid}", response_class=JSONResponse)
async def conversation_json(call_sid: str):
    return JSONResponse(conversations.get(call_sid, []))

@app.get("/dashboard_data", response_class=JSONResponse)
async def dashboard_data():
    rows = [
        {"sid": sid, "phone": meta.get("phone", ""), "status": meta.get("status", ""), "started_at": meta.get("started_at", "")}
        for sid, meta in calls_meta.items()
    ]
    rows.sort(key=lambda r: r["started_at"], reverse=True)
    return JSONResponse({"rows": rows})

@app.get("/calls", response_class=JSONResponse)
async def list_calls():
    rows = [
        {"sid": sid, "phone": meta.get("phone", ""), "status": meta.get("status", ""), "started_at": meta.get("started_at", "")}
        for sid, meta in calls_meta.items()
    ]
    rows.sort(key=lambda r: r["started_at"], reverse=True)
    return JSONResponse({"active_calls": rows})

# =============================================================================
# OUTBOUND CALL INIT
# =============================================================================

@app.post("/api/make_call", response_class=JSONResponse)
async def api_make_call(phone: str = Form(...)):
    phone = phone.strip()
    if not phone.startswith("+"):
        return JSONResponse({"ok": False, "error": "Use E.164 format like +918700000000"}, status_code=400)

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
    return JSONResponse({"ok": True, "sid": call.sid, "phone": phone, "console_url": f"/console/{call.sid}"})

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
# TWILIO VOICE WEBHOOK
# =============================================================================

@app.post("/twilio-voice")
async def twilio_voice(request: Request):
    form = await request.form()
    call_sid = form.get("CallSid", "")
    from_number = form.get("From", "")
    to_number = form.get("To", "")
    print(f"[TWILIO VOICE] Answered callSid={call_sid}")

    if call_sid and call_sid not in calls_meta:
        register_call(call_sid, to_number or from_number, status="answered")

    resp = VoiceResponse()
    resp.say("Hi, Connecting?", language="en-IN", voice="Polly.Raveena")
    resp.play(digits="9")

    with resp.connect() as connect:
        connect.stream(url=f"wss://{NGROK_URL}/media-stream")
    return Response(str(resp), media_type="text/xml")

# =============================================================================
# OPENAI REALTIME
# =============================================================================

async def open_openai_session():
    headers = {"Authorization": f"Bearer {OPENAI_API_KEY}", "OpenAI-Beta": "realtime=v1"}
    ws = await websockets.connect(OPENAI_REALTIME_URL, extra_headers=headers)
    try:
        raw = await ws.recv()
        evt = json.loads(raw)
        print(f"[OPENAI] First event: {evt.get('type')}")
    except Exception:
        pass
    session_update = {
        "type": "session.update",
        "session": {"modalities": ["audio","text"], "input_audio_format":"g711_ulaw","output_audio_format":"g711_ulaw","voice":"alloy","instructions":ICT360_INSTRUCTIONS,"turn_detection":{"type":"server_vad"},"input_audio_transcription":{"model":"whisper-1"}}
    }
    await ws.send(json.dumps(session_update))
    return ws

async def send_initial_greeting(openai_ws):
    user_msg = {"type":"conversation.item.create","item":{"type":"message","role":"user","content":[{"type":"input_text","text":"Greet caller in 1-2 short sentences as ICT360 assistant"}]}}
    await openai_ws.send(json.dumps(user_msg))
    await openai_ws.send(json.dumps({"type":"response.create"}))

# =============================================================================
# MEDIA STREAM (PATCHED)
# =============================================================================

@app.websocket("/media-stream")
async def media_stream(ws: WebSocket):
    await ws.accept()
    openai_ws: Optional[websockets.WebSocketClientProtocol] = None
    call_sid: Optional[str] = None
    stream_sid: Optional[str] = None
    ai_speaking = False
    user_speaking = False
    response_text_buffers: Dict[str,str] = {}

    disconnect_phrases = ["not interested","don't want","no need","stop calling","call later","busy","bye","thank you"]

    async def twilio_to_openai():
        nonlocal openai_ws, call_sid, stream_sid, ai_speaking, user_speaking
        try:
            while True:
                msg = await ws.receive_text()
                data = json.loads(msg)
                event = data.get("event")

                if event=="start":
                    start = data.get("start",{})
                    call_sid = start.get("callSid")
                    stream_sid = start.get("streamSid")
                    if call_sid and call_sid not in calls_meta:
                        register_call(call_sid, start.get("to") or start.get("from") or "", "answered")
                    openai_ws = await open_openai_session()
                    await send_initial_greeting(openai_ws)

                elif event=="media" and openai_ws:
                    payload = data.get("media",{}).get("payload")
                    if payload:
                        if ai_speaking:
                            # Interrupt AI first
                            try:
                                await openai_ws.send(json.dumps({"type":"response.cancel"}))
                                await openai_ws.send(json.dumps({"type":"input_audio_buffer.commit"}))
                            except: pass
                            ai_speaking=False
                        await openai_ws.send(json.dumps({"type":"input_audio_buffer.append","audio":payload}))

                elif event=="stop":
                    print("[WS] Received stop event — completing gracefully")
                    break

        except WebSocketDisconnect:
            print("[WS] Twilio disconnected (twilio_to_openai)")
        except Exception as e:
            print("[WS ERROR]", e)

        try: 
            if openai_ws: await openai_ws.close()
        except: pass
        if call_sid: set_status(call_sid,"completed")

    async def openai_to_twilio():
        nonlocal openai_ws, call_sid, stream_sid, ai_speaking, user_speaking, response_text_buffers
        while openai_ws is None:
            await asyncio.sleep(0.01)
        try:
            async for raw in openai_ws:
                try: evt=json.loads(raw)
                except: continue
                etype=evt.get("type")

                if etype=="input_audio_buffer.speech_started": user_speaking=True
                elif etype=="input_audio_buffer.speech_stopped": user_speaking=False

                elif etype=="response.audio.delta":
                    ai_speaking=True
                    delta=evt.get("delta")
                    if delta and stream_sid:
                        try: await ws.send_text(json.dumps({"event":"media","streamSid":stream_sid,"media":{"payload":delta}}))
                        except: pass
                elif etype=="response.completed": ai_speaking=False

                elif etype=="conversation.item.input_audio_transcription.completed":
                    transcript=(evt.get("transcript") or "").lower()
                    if transcript and call_sid:
                        add_msg(call_sid,"human",transcript)
                        if any(p in transcript for p in disconnect_phrases):
                            try: twilio_client.calls(call_sid).update(status="completed")
                            except: pass
                            await ws.close()
                            return

                elif etype=="response.audio_transcript.delta":
                    rid=evt.get("response_id")
                    delta=evt.get("delta","")
                    if rid and delta: response_text_buffers[rid]=response_text_buffers.get(rid,"")+delta
                elif etype=="response.audio_transcript.done":
                    rid=evt.get("response_id")
                    full=evt.get("transcript") or response_text_buffers.pop(rid,"")
                    if full and call_sid: add_msg(call_sid,"ai",full)

        except Exception as e: print("[OPENAI->TWILIO ERROR]", e)
        try: await ws.close()
        except: pass

    await asyncio.gather(twilio_to_openai(), openai_to_twilio())
    print("[WS] Media stream finished")

# =============================================================================
# RUN SERVER
# =============================================================================

if __name__=="__main__":
    import uvicorn
    uvicorn.run("main:app", host="0.0.0.0", port=8080, reload=True)
