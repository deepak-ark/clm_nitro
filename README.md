# CorelSupportExotelCalling

AI outbound calling platform built with **FastAPI**, **Exotel**, and **OpenAI Realtime** for live phone conversations.

It supports real-time AI voice calls, contact management, queued auto-calling, scheduled follow-up calls, AI summaries, dashboard views, and optional integrations like **Cartesia TTS**, **MySQL**, **Salesforce**, and **S3**.

---

## Features

- Outbound calling via **Exotel**
- Real-time AI voice agent using **OpenAI Realtime**
- Optional TTS with **OpenAI** or **Cartesia**
- Live audio bridge over WebSocket at `/media-stream`
- Contact management and bulk calling
- Queue-based auto-calling with retry logic
- Scheduled follow-up calls (7 / 45 / 90 / 180 days)
- AI summaries, lead insights, and transcript storage
- Detection of remote access and connect/callback requests
- Web dashboard with history, console, contacts, and exports
- Optional **Salesforce** and **S3** integration

---

## How it works

1. The app starts an outbound call using **Exotel**
2. Exotel connects the call to the app’s WebSocket:
   - `wss://<YOUR_PUBLIC_HOST>/media-stream`
3. The server bridges audio between:
   - **Exotel**
   - **OpenAI Realtime**
   - optionally **Cartesia**
4. The AI agent talks to the caller in real time
5. After the call, the system can store transcripts, generate summaries, download recordings, and update business workflows

---

## Tech Stack

- **Python**
- **FastAPI**
- **Uvicorn**
- **Exotel**
- **OpenAI Realtime API**
- **MySQL**
- **Jinja2**
- **WebSockets**

Optional:
- **Cartesia TTS**
- **Salesforce**
- **Amazon S3**

---

## Important Endpoints

- `POST /api/make_call` — start outbound call
- `POST /api/exotel/status` — Exotel status callback
- `GET /api/exotel/voicebot-url` — helper for Exotel voicebot config
- `WS /media-stream` — live Exotel ↔ AI audio stream

---

## Run locally

```bash
uvicorn main:app --reload
