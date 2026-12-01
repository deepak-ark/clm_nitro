# # main.py
# import os
# from contextlib import asynccontextmanager

# from fastapi import FastAPI
# from fastapi.middleware.cors import CORSMiddleware
# from fastapi.staticfiles import StaticFiles
# from fastapi.responses import JSONResponse
# from starlette.middleware.sessions import SessionMiddleware

# from config import SESSION_SECRET, PORT
# from services.queue_runner import start_queue_runner, stop_queue_runner

# from routes.ui_routes import router as ui_router
# from routes.call_routes import router as call_router
# from routes.media_stream_routes import router as media_stream_router
# from routes.contact_routes import router as contact_router
# from routes.contact_upsert_api import router as contact_upsert_router
# from routes.auth_routes import router as auth_router
# from routes.user_routes import router as user_router
# from routes.queue_routes import router as queue_router


# @asynccontextmanager
# async def lifespan(app: FastAPI):
#     # ---- startup ----
#     await start_queue_runner()
#     yield
#     # ---- shutdown ----
#     await stop_queue_runner()


# app = FastAPI(
#     title="AI Calling Agent - Exotel Media Streams + OpenAI Realtime",
#     lifespan=lifespan,
# )

# app.add_middleware(
#     CORSMiddleware,
#     allow_origins=["*"],
#     allow_methods=["*"],
#     allow_headers=["*"],
# )

# app.add_middleware(
#     SessionMiddleware,
#     secret_key=SESSION_SECRET,
#     same_site="lax",
#     https_only=False,  # set True in production behind HTTPS
# )

# # Ensure folders exist
# os.makedirs("static", exist_ok=True)
# os.makedirs("templates", exist_ok=True)

# # Static files
# app.mount("/static", StaticFiles(directory="static"), name="static")


# @app.get("/", response_class=JSONResponse)
# async def root():
#     return {"status": "ok", "message": "AI Calling Agent (Realtime)"}


# # Attach routes
# app.include_router(ui_router)
# app.include_router(call_router)
# app.include_router(media_stream_router)
# app.include_router(contact_router)
# app.include_router(contact_upsert_router)
# app.include_router(auth_router)
# app.include_router(user_router)
# app.include_router(queue_router)

# if __name__ == "__main__":
#     import uvicorn
#     uvicorn.run("main:app", host="0.0.0.0", port=PORT, reload=True)

# main.py
import os
import asyncio
from contextlib import asynccontextmanager

from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware
from fastapi.staticfiles import StaticFiles
from fastapi.responses import JSONResponse
from starlette.middleware.sessions import SessionMiddleware

from config import SESSION_SECRET, PORT
from services.queue_runner import start_queue_runner, stop_queue_runner
from services.followup_runner import start_followup_runner, stop_followup_runner
from services.followup_email_reporter import start_email_reporter, stop_email_reporter
from services.followup_calling import start_auto_reprocess, stop_auto_reprocess

from routes.ui_routes import router as ui_router
from routes.call_routes import router as call_router
from routes.media_stream_routes import router as media_stream_router
from routes.contact_routes import router as contact_router
from routes.contact_upsert_api import router as contact_upsert_router
from routes.auth_routes import router as auth_router
from routes.user_routes import router as user_router
from routes.queue_routes import router as queue_router
from routes.custom_call_api import router as custom_call_router
from services.contact_auto_inactivator import contact_auto_inactivator_runner
from services.scheduled_calls_updater import (
    start_scheduled_calls_updater,
    stop_scheduled_calls_updater,
)


@asynccontextmanager
async def lifespan(app: FastAPI):
    await start_queue_runner()
    await start_followup_runner()
    await start_email_reporter()
    await start_auto_reprocess()
    await start_scheduled_calls_updater()

    contact_auto_inactivator_task = asyncio.create_task(
        contact_auto_inactivator_runner()
    )

    try:
        yield
    finally:
        contact_auto_inactivator_task.cancel()
        await stop_scheduled_calls_updater()
        await stop_auto_reprocess()
        await stop_email_reporter()
        await stop_followup_runner()
        await stop_queue_runner()


app = FastAPI(
    title="AI Calling Agent - Exotel Media Streams + OpenAI Realtime",
    lifespan=lifespan,
)

app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],
    allow_methods=["*"],
    allow_headers=["*"],
)

app.add_middleware(
    SessionMiddleware,
    secret_key=SESSION_SECRET,
    same_site="lax",
    https_only=False,
)

os.makedirs("static", exist_ok=True)
os.makedirs("templates", exist_ok=True)

app.mount("/static", StaticFiles(directory="static"), name="static")


@app.get("/", response_class=JSONResponse)
async def root():
    return {"status": "ok", "message": "AI Calling Agent (Realtime)"}


app.include_router(ui_router)
app.include_router(call_router)
app.include_router(media_stream_router)
app.include_router(contact_router)
app.include_router(contact_upsert_router)
app.include_router(auth_router)
app.include_router(user_router)
app.include_router(queue_router)
app.include_router(custom_call_router)

if __name__ == "__main__":
    import uvicorn

    uvicorn.run("main:app", host="0.0.0.0", port=PORT, reload=True)
