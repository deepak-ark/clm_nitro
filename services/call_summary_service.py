# # services/call_summary_service.py
# import asyncio
# import json
# import re
# from datetime import datetime
# from typing import List, Dict, Optional, Any

# from openai import AsyncOpenAI

# from config import OPENAI_API_KEY
# from services.db_mysql import (
#     DB_ENABLED,
#     fetch_messages_for_call_sid,
#     insert_message_in_db,
#     call_summary_exists,
#     demo_lead_exists,
#     insert_demo_lead_if_interested,
# )

# SUMMARY_MODEL = "gpt-4o-mini"


# def _build_transcript(messages: List[Dict], max_chars: int = 12000) -> str:
#     lines = []
#     for m in messages:
#         role = (m.get("role") or "").strip().lower()
#         text = (m.get("text") or "").strip()
#         if not text:
#             continue
#         if role == "human":
#             lines.append(f"Caller: {text}")
#         elif role == "ai":
#             lines.append(f"Agent: {text}")
#     transcript = "\n".join(lines).strip()
#     if len(transcript) > max_chars:
#         transcript = transcript[-max_chars:]
#     return transcript


# def _safe_json(text: str) -> Optional[Dict[str, Any]]:
#     if not text:
#         return None
#     text = text.strip()
#     try:
#         return json.loads(text)
#     except Exception:
#         pass
#     m = re.search(r"\{.*\}", text, flags=re.S)
#     if not m:
#         return None
#     try:
#         return json.loads(m.group(0))
#     except Exception:
#         return None


# def _heuristic_demo_interest(transcript: str) -> bool:
#     t = (transcript or "").lower()
#     negatives = [
#         "not interested", "no interest", "don't want", "do not want", "no demo",
#         "nahi chahiye", "interest nahi", "demo nahi",
#     ]
#     if any(n in t for n in negatives):
#         return False

#     positives = [
#         "demo", "demonstration", "schedule a demo", "book a demo", "demo session",
#         "meeting", "meet", "call back", "callback",
#         "डेमो", "डेमो चाहिए", "डेमो दिखाइए", "मीटिंग", "कॉल बैक",
#     ]
#     return any(p in t for p in positives)


# async def analyze_call_for_summary_and_demo(call_sid: str, outcome_hint: Optional[str] = None) -> Dict[str, Any]:
#     if not OPENAI_API_KEY:
#         base = f"Call {call_sid} ended."
#         if outcome_hint:
#             base += f" Outcome: {outcome_hint}."
#         return {
#             "summary_text": base,
#             "interested_in_demo": False,
#             "interest_level": "low",
#             "interest_score": 0,
#             "reason": "",
#             "next_step": "",
#             "follow_up_note": "",
#             "raw": {},
#         }

#     await asyncio.sleep(2.0)

#     msgs = fetch_messages_for_call_sid(call_sid) if DB_ENABLED else []
#     transcript = _build_transcript(msgs)

#     if not transcript:
#         txt = f"Outcome: {outcome_hint}. No caller conversation captured." if outcome_hint else "No caller conversation captured."
#         return {
#             "summary_text": txt,
#             "interested_in_demo": False,
#             "interest_level": "low",
#             "interest_score": 0,
#             "reason": "",
#             "next_step": "",
#             "follow_up_note": "",
#             "raw": {},
#         }

#     client = AsyncOpenAI(api_key=OPENAI_API_KEY)

#     system = (
#         "You are an expert sales-call analyst for an education/tech product. "
#         "Summarize the call and decide if the caller is interested in a demo. "
#         "Return strict JSON only. Do not invent details."
#     )

#     user = (
#         "Return ONLY valid JSON with keys:\n"
#         "summary_bullets (2-4 strings), interested_in_demo (bool), interest_level (high/medium/low), interest_score (0-100),\n"
#         "reason, next_step, follow_up_note.\n"
#     )
#     if outcome_hint:
#         user += f"\nTwilio outcome hint: {outcome_hint}\n"
#     user += f"\nTranscript:\n{transcript}"

#     resp = await client.chat.completions.create(
#         model=SUMMARY_MODEL,
#         messages=[{"role": "system", "content": system}, {"role": "user", "content": user}],
#         temperature=0.2,
#         max_tokens=350,
#     )

#     content = (resp.choices[0].message.content or "").strip()
#     data = _safe_json(content) or {}

#     bullets = data.get("summary_bullets") or []
#     if isinstance(bullets, list) and bullets:
#         summary_text = "\n".join([f"- {str(b).strip()}" for b in bullets if str(b).strip()])[:1500].strip()
#     else:
#         summary_text = content[:1500].strip() or "Summary unavailable."

#     interested = bool(data.get("interested_in_demo") is True)

#     level = str(data.get("interest_level") or "medium").strip().lower()
#     if level not in ("high", "medium", "low"):
#         level = "medium"

#     try:
#         score = int(data.get("interest_score") or (70 if interested else 20))
#     except Exception:
#         score = 70 if interested else 20
#     score = max(0, min(100, score))

#     reason = str(data.get("reason") or "").strip()[:1200]
#     next_step = str(data.get("next_step") or "").strip()[:1200]
#     follow_up_note = str(data.get("follow_up_note") or "").strip()[:255]

#     # backup: if transcript clearly contains demo intent, force interested=True
#     if (not interested) and _heuristic_demo_interest(transcript):
#         interested = True
#         score = max(score, 70)
#         if level == "low":
#             level = "medium"
#         if not reason:
#             reason = "Caller requested demo/follow-up (heuristic)."

#     return {
#         "summary_text": summary_text,
#         "interested_in_demo": interested,
#         "interest_level": level,
#         "interest_score": score,
#         "reason": reason,
#         "next_step": next_step,
#         "follow_up_note": follow_up_note,
#         "raw": data,
#     }


# async def generate_and_store_call_summary(call_sid: str, outcome_hint: Optional[str] = None) -> Dict:
#     if not DB_ENABLED or not call_sid:
#         return {"ok": False, "error": "DB not enabled or call_sid missing"}

#     summary_already = call_summary_exists(call_sid)
#     lead_already = demo_lead_exists(call_sid)

#     # Skip only if BOTH exist
#     if summary_already and lead_already:
#         return {"ok": True, "skipped": True}

#     analysis = await analyze_call_for_summary_and_demo(call_sid, outcome_hint=outcome_hint)
#     ts_iso = datetime.utcnow().isoformat() + "Z"

#     stored_summary = False
#     if not summary_already:
#         insert_message_in_db(call_sid, "ai_summary", analysis["summary_text"], ts_iso)
#         stored_summary = True

#     stored_lead = insert_demo_lead_if_interested(
#         call_sid=call_sid,
#         summary_text=analysis["summary_text"],
#         interested_in_demo=analysis["interested_in_demo"],
#         interest_level=analysis["interest_level"],
#         interest_score=analysis["interest_score"],
#         reason=analysis["reason"],
#         next_step=analysis["next_step"],
#         follow_up_note=analysis["follow_up_note"],
#         extra=analysis.get("raw") or {},
#     )

#     return {
#         "ok": True,
#         "stored_summary": stored_summary,
#         "stored_demo_lead": bool(stored_lead),
#         "summary_already": bool(summary_already),
#         "lead_already": bool(lead_already),
#         "interested_in_demo": bool(analysis.get("interested_in_demo")),
#     }


# def schedule_call_summary(call_sid: str, outcome_hint: Optional[str] = None):
#     try:
#         asyncio.get_running_loop().create_task(generate_and_store_call_summary(call_sid, outcome_hint))
#     except RuntimeError:
#         pass

# services/call_summary_service.py
import asyncio

# --- Python 3.8 compatibility: asyncio.to_thread exists only in 3.9+ ---
try:
    to_thread = asyncio.to_thread  # Python 3.9+
except AttributeError:

    async def to_thread(func, /, *args, **kwargs):
        loop = asyncio.get_running_loop()
        return await loop.run_in_executor(None, lambda: func(*args, **kwargs))


import json
import re
from datetime import datetime
from typing import List, Dict, Optional, Any

from openai import AsyncOpenAI
import os, shutil

from pathlib import Path
from services.s3_service import S3Uploader


from config import OPENAI_API_KEY
from services.db_mysql import (
    DB_ENABLED,
    fetch_messages_for_call_sid,
    insert_message_in_db,
    call_summary_exists,
    demo_lead_exists,
    insert_demo_lead_if_interested,
    is_custom_call_sid,
    update_call_status_in_db,
    update_custom_call_status_in_db,
)
from services.call_outcome_validator import validate_call_outcome_with_deepseek

# from services.twilio_service import download_call_recordings_with_retry
from services.exotel_service import download_call_recordings_with_retry

SUMMARY_MODEL = "gpt-4o-mini"
_SUMMARY_INFLIGHT = set()
_SUMMARY_DONE = set()


def _build_transcript(messages: List[Dict], max_chars: int = 12000) -> str:
    lines = []
    for m in messages:
        role = (m.get("role") or "").strip().lower()
        text = (m.get("text") or "").strip()
        if not text:
            continue
        if role == "human":
            lines.append(f"Caller: {text}")
        elif role == "ai":
            lines.append(f"Agent: {text}")
    transcript = "\n".join(lines).strip()
    if len(transcript) > max_chars:
        transcript = transcript[-max_chars:]
    return transcript


def _safe_json(text: str) -> Optional[Dict[str, Any]]:
    if not text:
        return None
    text = text.strip()
    try:
        return json.loads(text)
    except Exception:
        pass
    m = re.search(r"\{.*\}", text, flags=re.S)
    if not m:
        return None
    try:
        return json.loads(m.group(0))
    except Exception:
        return None


def _heuristic_demo_interest(transcript: str) -> bool:
    t = (transcript or "").lower()
    negatives = [
        "not interested",
        "no interest",
        "don't want",
        "do not want",
        "no demo",
        "nahi chahiye",
        "interest nahi",
        "demo nahi",
    ]
    if any(n in t for n in negatives):
        return False

    positives = [
        "demo",
        "demonstration",
        "schedule a demo",
        "book a demo",
        "demo session",
        "meeting",
        "meet",
        "call back",
        "callback",
        "डेमो",
        "डेमो चाहिए",
        "डेमो दिखाइए",
        "मीटिंग",
        "कॉल बैक",
    ]
    return any(p in t for p in positives)


async def analyze_call_for_summary_and_demo(
    call_sid: str, outcome_hint: Optional[str] = None
) -> Dict[str, Any]:
    if not OPENAI_API_KEY:
        base = f"Call {call_sid} ended."
        if outcome_hint:
            base += f" Outcome: {outcome_hint}."
        return {
            "summary_text": base,
            "interested_in_demo": False,
            "interest_level": "low",
            "interest_score": 0,
            "reason": "",
            "next_step": "",
            "follow_up_note": "",
            "raw": {},
        }

    await asyncio.sleep(2.0)

    msgs = fetch_messages_for_call_sid(call_sid) if DB_ENABLED else []
    transcript = _build_transcript(msgs)

    if not transcript:
        txt = (
            f"Outcome: {outcome_hint}. No caller conversation captured."
            if outcome_hint
            else "No caller conversation captured."
        )
        return {
            "summary_text": txt,
            "interested_in_demo": False,
            "interest_level": "low",
            "interest_score": 0,
            "reason": "",
            "next_step": "",
            "follow_up_note": "",
            "raw": {},
        }

    client = AsyncOpenAI(api_key=OPENAI_API_KEY)

    system = (
        "You are an expert sales-call analyst for an education/tech product. "
        "Summarize the call and decide if the caller is interested in a demo. "
        "Return strict JSON only. Do not invent details."
    )

    user = (
        "Return ONLY valid JSON with keys:\n"
        "summary_bullets (2-4 strings), interested_in_demo (bool), interest_level (high/medium/low), interest_score (0-100),\n"
        "reason, next_step, follow_up_note.\n"
    )
    if outcome_hint:
        user += f"\nExotel outcome hint: {outcome_hint}\n"
    user += f"\nTranscript:\n{transcript}"

    resp = await client.chat.completions.create(
        model=SUMMARY_MODEL,
        messages=[
            {"role": "system", "content": system},
            {"role": "user", "content": user},
        ],
        temperature=0.2,
        max_tokens=350,
    )

    content = (resp.choices[0].message.content or "").strip()
    data = _safe_json(content) or {}

    bullets = data.get("summary_bullets") or []
    if isinstance(bullets, list) and bullets:
        summary_text = "\n".join(
            [f"- {str(b).strip()}" for b in bullets if str(b).strip()]
        )[:1500].strip()
    else:
        summary_text = content[:1500].strip() or "Summary unavailable."

    interested = bool(data.get("interested_in_demo") is True)

    level = str(data.get("interest_level") or "medium").strip().lower()
    if level not in ("high", "medium", "low"):
        level = "medium"

    try:
        score = int(data.get("interest_score") or (70 if interested else 20))
    except Exception:
        score = 70 if interested else 20
    score = max(0, min(100, score))

    reason = str(data.get("reason") or "").strip()[:1200]
    next_step = str(data.get("next_step") or "").strip()[:1200]
    follow_up_note = str(data.get("follow_up_note") or "").strip()[:255]

    if (not interested) and _heuristic_demo_interest(transcript):
        interested = True
        score = max(score, 70)
        if level == "low":
            level = "medium"
        if not reason:
            reason = "Caller requested demo/follow-up (heuristic)."

    return {
        "summary_text": summary_text,
        "interested_in_demo": interested,
        "interest_level": level,
        "interest_score": score,
        "reason": reason,
        "next_step": next_step,
        "follow_up_note": follow_up_note,
        "raw": data,
    }


# --- add these globals anywhere near the bottom of the file (module-level) ---
# --- summary scheduling guards ---
_SUMMARY_INFLIGHT = set()
_SUMMARY_DONE = set()

# These sets prevent ai_summary from being written while /media-stream is still
# receiving/saving transcript messages for the same call.
_MEDIA_STREAM_ACTIVE = set()
_MEDIA_STREAM_CLOSED = set()

# After media closes, wait until transcript rows stop changing before summarizing.
SUMMARY_TRANSCRIPT_STABLE_SECONDS = 8.0
SUMMARY_WAIT_MAX_SECONDS = 300.0
SUMMARY_POLL_SECONDS = 1.0


def mark_media_stream_active(call_sid: str):
    """Called by /media-stream when Exotel connects the live audio stream."""
    if not call_sid:
        return
    _MEDIA_STREAM_ACTIVE.add(call_sid)
    _MEDIA_STREAM_CLOSED.discard(call_sid)


def mark_media_stream_closed(call_sid: str):
    """Called by /media-stream finalizer after Exotel stream is closed."""
    if not call_sid:
        return
    _MEDIA_STREAM_ACTIVE.discard(call_sid)
    _MEDIA_STREAM_CLOSED.add(call_sid)


def _transcript_signature(call_sid: str):
    """
    Returns a lightweight signature of the saved transcript.
    ai_summary is ignored so summary insertion itself does not affect stability.
    """
    msgs = fetch_messages_for_call_sid(call_sid) if DB_ENABLED else []
    rows = []

    for m in msgs:
        role = (m.get("role") or "").strip().lower()
        if role not in {"human", "ai"}:
            continue

        rows.append(
            (
                role,
                m.get("ts") or "",
                len((m.get("text") or "").strip()),
            )
        )

    if not rows:
        return (0, "", "")

    last_role, last_ts, last_len = rows[-1]
    return (len(rows), last_ts, f"{last_role}:{last_len}")


async def _wait_until_summary_safe(call_sid: str):
    """
    Block summary generation until the live media stream has ended and the
    transcript has remained unchanged for SUMMARY_TRANSCRIPT_STABLE_SECONDS.
    This prevents ai_summary from appearing in the middle of long calls.
    """
    started = asyncio.get_running_loop().time()

    # If the media stream is still active in this process, never summarize yet.
    # No timeout here: a long but valid call must not be summarized mid-conversation.
    while call_sid in _MEDIA_STREAM_ACTIVE:
        await asyncio.sleep(SUMMARY_POLL_SECONDS)

    last_sig = None
    stable_since = None

    while True:
        now = asyncio.get_running_loop().time()

        if now - started >= SUMMARY_WAIT_MAX_SECONDS:
            print(
                f"[SUMMARY] transcript stability timeout for {call_sid}; continuing cautiously"
            )
            return

        sig = _transcript_signature(call_sid)

        if sig == last_sig:
            if stable_since is None:
                stable_since = now

            if now - stable_since >= SUMMARY_TRANSCRIPT_STABLE_SECONDS:
                return
        else:
            last_sig = sig
            stable_since = now

        await asyncio.sleep(SUMMARY_POLL_SECONDS)


async def generate_and_store_call_summary(
    call_sid: str, outcome_hint: Optional[str] = None
) -> Dict:
    if not DB_ENABLED or not call_sid:
        return {"ok": False, "error": "DB not enabled or call_sid missing"}

    # ✅ Hard idempotency: if summary already exists, don't generate/store again
    if call_summary_exists(call_sid):
        return {"ok": True, "skipped": True, "summary_already": True}

    # ✅ Do not summarize while the call stream is still active or while
    # transcript rows are still being inserted.
    await _wait_until_summary_safe(call_sid)

    # Re-check after waiting because another callback/process may have stored it.
    if call_summary_exists(call_sid):
        return {"ok": True, "skipped": True, "summary_already": True}

    is_custom_call = is_custom_call_sid(call_sid)
    lead_already = False if is_custom_call else demo_lead_exists(call_sid)

    # Only call OpenAI once
    analysis = await analyze_call_for_summary_and_demo(
        call_sid, outcome_hint=outcome_hint
    )
    ts_iso = datetime.utcnow().isoformat() + "Z"

    # ✅ AI validation: Exotel's "completed" only means the phone leg stayed
    # connected — it says nothing about whether a real, meaningful
    # conversation happened (background noise/echo can produce a transcript
    # of near-empty fragments). Before trusting "completed", ask DeepSeek to
    # judge the actual transcript and correct the stored status if needed.
    corrected_status = None
    validation_reason = ""
    if (outcome_hint or "").strip().lower() == "completed":
        try:
            validation_msgs = fetch_messages_for_call_sid(call_sid) if DB_ENABLED else []
            validation_transcript = _build_transcript(validation_msgs)
            verdict = await validate_call_outcome_with_deepseek(
                call_sid, transcript=validation_transcript, outcome_hint=outcome_hint
            )
            v_status = (verdict.get("status") or "").strip().lower()
            validation_reason = verdict.get("reason") or ""
            if v_status and v_status != "completed":
                corrected_status = v_status
            print(
                f"[DEEPSEEK] {call_sid}: outcome={v_status or 'completed'} "
                f"skipped={verdict.get('skipped')} reason={validation_reason}"
            )
        except Exception as e:
            print(f"[DEEPSEEK] outcome validation errored for {call_sid}: {e}")

    if corrected_status:
        try:
            if is_custom_call:
                update_custom_call_status_in_db(call_sid, corrected_status)
            else:
                update_call_status_in_db(call_sid, corrected_status)
            print(
                f"[DEEPSEEK] {call_sid}: overrode status 'completed' -> "
                f"'{corrected_status}' ({validation_reason})"
            )
        except Exception as e:
            print(f"[DEEPSEEK] failed to apply corrected status for {call_sid}: {e}")

    stored_summary = False
    stored_lead = False

    # Store summary exactly once
    insert_message_in_db(call_sid, "ai_summary", analysis["summary_text"], ts_iso)
    stored_summary = True

    # Store lead only if interested (function handles “not interested” safely)
    if (not is_custom_call) and (not lead_already):
        stored_lead = insert_demo_lead_if_interested(
            call_sid=call_sid,
            summary_text=analysis["summary_text"],
            interested_in_demo=analysis["interested_in_demo"],
            interest_level=analysis["interest_level"],
            interest_score=analysis["interest_score"],
            reason=analysis["reason"],
            next_step=analysis["next_step"],
            follow_up_note=analysis["follow_up_note"],
            extra=analysis.get("raw") or {},
        )

    # ✅ Download recordings ONLY after summary write attempt is complete
    recordings = []
    try:
        if stored_summary:
            recordings = await to_thread(download_call_recordings_with_retry, call_sid)
            if recordings:
                print(f"[RECORDING] Saved {len(recordings)} WAV file(s) for {call_sid}")
            else:
                print(f"[RECORDING] No recordings found (yet) for {call_sid}")
    except Exception as e:
        print(f"[RECORDING] Error while downloading recordings for {call_sid}: {e}")

    # ✅ Upload recordings to S3 (keep local unchanged)
    recording_s3_urls = []
    try:
        uploader = S3Uploader()
        if uploader.enabled and recordings:
            for local_path in recordings:
                key = uploader.build_key(call_sid, Path(local_path).name)
                url = await to_thread(uploader.upload_file, local_path, key)
                recording_s3_urls.append(url)
            if recording_s3_urls:
                print(
                    f"[S3] Uploaded {len(recording_s3_urls)} recording(s) for {call_sid}"
                )
                print("deleting file from local file system")
                # delete file from local file system
                folder_path = os.path.dirname(local_path)
                try:
                    # Deletes the folder and all files inside it
                    await to_thread(shutil.rmtree, folder_path)
                    print(f"Folder {folder_path} and its contents deleted")
                except Exception as e:
                    print(f"[S3] Error while deleting folder {folder_path}: {e}")
    except Exception as e:
        print(f"[S3] Upload failed for {call_sid}: {e}")

    # Optional: also return public URLs (since files are under /static)
    recording_urls = []
    try:
        for p in recordings:
            p_norm = p.replace("\\", "/")
            if p_norm.startswith("static/"):
                recording_urls.append("/" + p_norm)
    except Exception:
        recording_urls = []

    return {
        "ok": True,
        "stored_summary": stored_summary,
        "stored_demo_lead": bool(stored_lead),
        "summary_already": False,
        "lead_already": bool(lead_already),
        "interested_in_demo": bool(analysis.get("interested_in_demo")),
        "recordings_saved": len(recordings),
        "recording_paths": recordings,
        "recording_urls": recording_urls,
        "recording_s3_urls": recording_s3_urls,
    }


def schedule_call_summary(call_sid: str, outcome_hint: Optional[str] = None):
    """
    Ensure summary generation runs only once per call, even if Twilio sends terminal status twice.
    """
    if not call_sid or not DB_ENABLED:
        return

    # ✅ in-process guard (prevents duplicates from repeated status callbacks)
    if call_sid in _SUMMARY_INFLIGHT or call_sid in _SUMMARY_DONE:
        return

    # ✅ DB guard (prevents duplicates across restarts / multi-callbacks)
    if call_summary_exists(call_sid):
        _SUMMARY_DONE.add(call_sid)
        return

    try:
        loop = asyncio.get_running_loop()
    except RuntimeError:
        return

    _SUMMARY_INFLIGHT.add(call_sid)

    async def _runner():
        try:
            result = await generate_and_store_call_summary(call_sid, outcome_hint)
            if result.get("ok"):
                _SUMMARY_DONE.add(call_sid)
            else:
                print(f"[SUMMARY] generation did not complete for {call_sid}: {result}")
        except Exception as e:
            # Do not mark as done on failure; allow a later webhook/repair/status poll to retry.
            print(f"[SUMMARY] generation failed for {call_sid}: {e}")
        finally:
            _SUMMARY_INFLIGHT.discard(call_sid)

    loop.create_task(_runner())
