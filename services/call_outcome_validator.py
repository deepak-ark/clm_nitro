# services/call_outcome_validator.py
"""
DeepSeek-based validation of whether a call that Exotel reported as
"completed" actually contained a real, meaningful conversation.

Exotel's status only reflects the telephony leg (did the phone connect and
stay connected). It says nothing about whether the caller and the AI agent
actually exchanged anything meaningful — background noise, echo, or a call
that connected but went silent can still be reported as "completed" by
Exotel. This module re-checks the transcript with DeepSeek and returns the
status that should actually be stored.
"""
import json
import re
from typing import Any, Dict, Optional

from openai import AsyncOpenAI

from config import DEEPSEEK_API_BASE, DEEPSEEK_API_KEY, DEEPSEEK_MODEL

VALID_STATUSES = {"completed", "no-answer", "callback", "failed"}

_CALLBACK_HINTS = (
    "call back",
    "callback",
    "call me later",
    "call me back",
    "reschedule",
    "call after",
    "busy right now",
    "not a good time",
    "another time",
    "बाद में कॉल",
    "कॉल बैक",
    "फिर से कॉल",
)


def _tokens(t: str):
    return re.findall(r"[A-Za-z']+", (t or "").lower())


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


def _heuristic_status(transcript: str) -> Dict[str, str]:
    """
    Fallback used when DeepSeek is not configured or the call fails.
    Errs toward keeping "completed" unless the transcript clearly shows
    no real exchange, so an outage never silently mass-flags calls.
    """
    t = (transcript or "").strip()
    human_words = len(_tokens(t)) if t else 0

    if not t or human_words < 5:
        return {
            "status": "no-answer",
            "reason": "No meaningful caller speech captured (heuristic fallback).",
        }

    low = t.lower()
    if any(hint in low for hint in _CALLBACK_HINTS):
        return {
            "status": "callback",
            "reason": "Caller asked for a callback/reschedule (heuristic fallback).",
        }

    return {
        "status": "completed",
        "reason": "Transcript has a sufficient exchange (heuristic fallback).",
    }


async def validate_call_outcome_with_deepseek(
    call_sid: str, transcript: str, outcome_hint: Optional[str] = None
) -> Dict[str, Any]:
    """
    Classify what actually happened on a call, independent of the raw
    telephony status.

    Returns {"status": ..., "reason": ..., "skipped": bool, "raw": {...}} where
    status is one of:
      - "completed": a genuine, meaningful conversation took place.
      - "no-answer": no real conversation happened (silence, noise/echo only,
        immediate hangup, or only meaningless filler).
      - "callback": caller asked to be called back / reschedule.
      - "failed": call connected and caller tried to engage, but hit a real
        problem (audio breaking up, call dropped mid-issue) worth a human
        review instead of being closed out as completed.
    """
    if not transcript or not transcript.strip():
        return {
            "status": "no-answer",
            "reason": "No transcript captured for this call.",
            "skipped": False,
            "raw": {},
        }

    if not DEEPSEEK_API_KEY:
        result = _heuristic_status(transcript)
        result["skipped"] = True
        result["raw"] = {}
        return result

    system = (
        "You are a strict call-quality auditor for a customer support voicebot. "
        "You will be given a transcript between an AI Agent and a Caller. "
        "Decide the true outcome of the call. Do not be fooled by short "
        "acknowledgements, background noise, or echoed fragments in the "
        "transcript — only count it as a real conversation if the caller "
        "actually engaged with a question, issue, or request. "
        "Return strict JSON only. Do not invent details."
    )

    user = (
        "Classify this call into exactly one status:\n"
        '- "completed": a genuine, meaningful conversation happened (the caller '
        "engaged, described something, or the agent addressed a request).\n"
        '- "no-answer": no real conversation happened at all (silence, noise/echo '
        "only, immediate hangup, or only meaningless filler like 'hello'/'ok').\n"
        '- "callback": the caller asked to be called back later, was busy, or asked '
        "to reschedule.\n"
        '- "failed": the call connected and the caller tried to engage, but there '
        "was a real problem (audio breaking up, caller couldn't be understood, "
        "call dropped mid-issue) that needs human review.\n\n"
        "Return ONLY valid JSON with keys: status (one of the four values above), "
        "reason (short one-sentence explanation).\n"
    )
    if outcome_hint:
        user += f"\nTelephony outcome reported by the phone carrier: {outcome_hint}\n"
    user += f"\nTranscript:\n{transcript}"

    try:
        client = AsyncOpenAI(api_key=DEEPSEEK_API_KEY, base_url=DEEPSEEK_API_BASE)
        resp = await client.chat.completions.create(
            model=DEEPSEEK_MODEL,
            messages=[
                {"role": "system", "content": system},
                {"role": "user", "content": user},
            ],
            temperature=0.0,
            max_tokens=200,
            timeout=20,
        )
        content = (resp.choices[0].message.content or "").strip()
        data = _safe_json(content) or {}

        status = str(data.get("status") or "").strip().lower()
        if status not in VALID_STATUSES:
            fallback = _heuristic_status(transcript)
            fallback["reason"] = (
                f"DeepSeek returned an unrecognized status ({status!r}); "
                f"used heuristic fallback."
            )
            fallback["skipped"] = False
            fallback["raw"] = data
            return fallback

        reason = str(data.get("reason") or "").strip()[:500]
        return {"status": status, "reason": reason, "skipped": False, "raw": data}

    except Exception as e:
        print(f"[DEEPSEEK] validation failed for {call_sid}: {e}")
        fallback = _heuristic_status(transcript)
        fallback["reason"] = f"{fallback['reason']} (DeepSeek call failed: {e})"
        fallback["skipped"] = False
        fallback["raw"] = {}
        return fallback


# -----------------------------------------------------------------------
# Salesforce ticket-need classification
# -----------------------------------------------------------------------
#
# followup_calling.py's technical_support / callback_request Salesforce
# tickets were previously gated on brittle exact-phrase matching (an
# English-only hardcoded sentence, and a keyword list broad enough to
# include words like "noted"/"understood"/"sure" as "confirmation"). That
# missed real cases (e.g. the agent making the same promise in Hindi) and
# risked false positives on generic acknowledgements. This classifier is
# the authoritative gate when DeepSeek is available: only create a ticket
# for one of the categories below; heuristics remain as the fallback signal
# used only when DeepSeek itself is unavailable/fails.

TICKET_CATEGORIES = {
    "technical_challenge",
    "callback_next_day",
    "technical_team_help",
    "certificate_not_received",
    "not_decision_maker",
    "none",
}

_CHALLENGE_HINTS = (
    "facing a challenge",
    "facing an issue",
    "having an issue",
    "having a problem",
    "not working",
    "doesn't work",
    "does not work",
    "need help",
    "i need assistance",
    "समस्या",
    "मदद चाहिए",
)

_NEXT_DAY_HINTS = (
    "call me tomorrow",
    "call me next day",
    "call me on monday",
    "call me on tuesday",
    "call me on wednesday",
    "call me on thursday",
    "call me on friday",
    "call me on saturday",
    "call me on sunday",
    "call back tomorrow",
    "call me later",
    "call me back",
    "कल कॉल",
    "कॉल बैक",
)

_TECH_TEAM_HINTS = (
    "technical team",
    "technical support team",
    "tech team",
    "speak to an engineer",
    "technical person",
    "टेक्निकल टीम",
)

_CERTIFICATE_HINTS = (
    "not received my certificate",
    "haven't received my certificate",
    "have not received my certificate",
    "no certificate",
    "didn't get my certificate",
    "did not get my certificate",
    "certificate email",
    "certificate nahi mila",
    "certificate nahi aaya",
    "सर्टिफिकेट नहीं मिला",
)

_NOT_DECISION_MAKER_HINTS = (
    "not the decision maker",
    "not the concerned person",
    "wrong person",
    "not my department",
    "talk to someone else",
    "मैं डिसीजन मेकर नहीं",
    "मेरा डिपार्टमेंट नहीं",
)


def _heuristic_ticket_category(transcript: str) -> Dict[str, str]:
    """
    Fallback used only when DeepSeek is not configured or the call fails.
    Deliberately conservative — defaults to "none" so an outage never
    causes tickets to be created (or missed) silently at scale; it only
    fires on strong, unambiguous keyword matches.
    """
    t = (transcript or "").lower()

    if any(p in t for p in _TECH_TEAM_HINTS):
        return {
            "category": "technical_team_help",
            "reason": "Customer asked for the technical team (heuristic fallback).",
        }

    if any(p in t for p in _CERTIFICATE_HINTS):
        return {
            "category": "certificate_not_received",
            "reason": "Customer reported not receiving their license certificate (heuristic fallback).",
        }

    if any(p in t for p in _NOT_DECISION_MAKER_HINTS):
        return {
            "category": "not_decision_maker",
            "reason": "Customer said they are not the right/concerned person (heuristic fallback).",
        }

    if any(p in t for p in _NEXT_DAY_HINTS):
        return {
            "category": "callback_next_day",
            "reason": "Explicit callback/next-day request (heuristic fallback).",
        }

    if any(p in t for p in _CHALLENGE_HINTS):
        return {
            "category": "technical_challenge",
            "reason": "Customer reported a challenge/issue (heuristic fallback).",
        }

    return {
        "category": "none",
        "reason": "No ticket-worthy request detected (heuristic fallback).",
    }


async def classify_ticket_need_with_deepseek(
    call_sid: str, transcript: str
) -> Dict[str, Any]:
    """
    Decide whether a follow-up call should generate a Salesforce ticket, and
    if so, which category. A ticket should be created for any category
    other than "none".

    Returns {"category": ..., "reason": ..., "skipped": bool, "raw": {...}}
    where category is one of:
      - "technical_challenge": customer said they're facing a challenge,
        issue, or problem with the product, or otherwise needs help using it.
      - "callback_next_day": customer explicitly asked to be called back
        later (tomorrow, a specific day, "call me later", etc.).
      - "technical_team_help": customer explicitly asked for help from the
        technical support team specifically.
      - "certificate_not_received": customer said they have not received
        their CorelDRAW license certificate.
      - "not_decision_maker": customer said they are not the right/concerned
        person and referred to someone else.
      - "none": general survey answers, no real request, or a generic
        acknowledgement ("noted", "understood", "sure", "okay") that does
        NOT reflect an actual request from the customer.
    """
    if not transcript or not transcript.strip():
        return {
            "category": "none",
            "reason": "No transcript captured for this call.",
            "skipped": False,
            "raw": {},
        }

    if not DEEPSEEK_API_KEY:
        result = _heuristic_ticket_category(transcript)
        result["skipped"] = True
        result["raw"] = {}
        return result

    system = (
        "You are auditing customer support follow-up calls to decide whether "
        "a Salesforce support ticket should be created. Be conservative: only "
        "recommend a ticket when the customer clearly, unambiguously "
        "expressed one of the listed needs. The conversation may be in "
        "Hindi, English, or Hinglish, and the agent's own promise/acknowledgement "
        "may be spoken in either language — judge by meaning, not exact wording. "
        "Return strict JSON only. Do not invent details."
    )

    user = (
        "Classify this call into exactly one category:\n"
        '- "technical_challenge": the customer said they are facing a challenge, '
        "issue, or problem with the product, or otherwise needs help using it.\n"
        '- "callback_next_day": the customer explicitly asked to be called back '
        "at a later time (tomorrow, a specific day, 'call me later', etc.).\n"
        '- "technical_team_help": the customer explicitly asked for help from '
        "the technical support team specifically.\n"
        '- "certificate_not_received": the customer said they have NOT received '
        "their CorelDRAW license certificate (e.g. by email).\n"
        '- "not_decision_maker": the customer said they are not the right/concerned '
        "person for this call and referred to someone else.\n"
        '- "none": none of the above — general survey answers, no real request, '
        'or a generic acknowledgement ("noted", "understood", "sure", "okay") '
        "that does NOT reflect an actual request from the customer. Be strict: "
        "the DEFAULT should be \"none\" unless the customer clearly, "
        "unambiguously expressed one of the five needs above.\n\n"
        "If more than one applies, pick the most specific one (technical_team_help, "
        "callback_next_day, certificate_not_received, or not_decision_maker over "
        "the more general technical_challenge).\n\n"
        "Return ONLY valid JSON with keys: category (one of the six values "
        "above), reason (short one-sentence explanation).\n"
        f"\nTranscript:\n{transcript}"
    )

    try:
        client = AsyncOpenAI(api_key=DEEPSEEK_API_KEY, base_url=DEEPSEEK_API_BASE)
        resp = await client.chat.completions.create(
            model=DEEPSEEK_MODEL,
            messages=[
                {"role": "system", "content": system},
                {"role": "user", "content": user},
            ],
            temperature=0.0,
            max_tokens=150,
            timeout=20,
        )
        content = (resp.choices[0].message.content or "").strip()
        data = _safe_json(content) or {}

        category = str(data.get("category") or "").strip().lower()
        if category not in TICKET_CATEGORIES:
            fallback = _heuristic_ticket_category(transcript)
            fallback["reason"] = (
                f"DeepSeek returned an unrecognized category ({category!r}); "
                f"used heuristic fallback."
            )
            fallback["skipped"] = False
            fallback["raw"] = data
            return fallback

        reason = str(data.get("reason") or "").strip()[:500]
        return {"category": category, "reason": reason, "skipped": False, "raw": data}

    except Exception as e:
        print(f"[DEEPSEEK] ticket-need classification failed for {call_sid}: {e}")
        fallback = _heuristic_ticket_category(transcript)
        fallback["reason"] = f"{fallback['reason']} (DeepSeek call failed: {e})"
        fallback["skipped"] = False
        fallback["raw"] = {}
        return fallback
