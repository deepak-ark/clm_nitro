# routes/queue_routes.py
from fastapi import APIRouter, Query
from fastapi.responses import JSONResponse
from starlette.concurrency import run_in_threadpool

from services.queue_service import tick_queue

router = APIRouter()


@router.post("/api/queue/tick", response_class=JSONResponse)
async def api_queue_tick(max_calls: int = Query(default=1, ge=1, le=10)):
    """
    Trigger one queue tick (cron/ngrok/manual).
    Runs in a worker thread so it doesn't block the async event loop.
    """
    out = await run_in_threadpool(tick_queue, max_calls)
    return JSONResponse(out)


# Optional: allow GET for quick browser testing
@router.get("/api/queue/tick", response_class=JSONResponse)
async def api_queue_tick_get(max_calls: int = Query(default=1, ge=1, le=10)):
    out = await run_in_threadpool(tick_queue, max_calls)
    return JSONResponse(out)
