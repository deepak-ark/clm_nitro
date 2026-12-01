# from __future__ import annotations

# import asyncio
# import json
# import re
# from typing import Any, Dict, List, Optional

# try:
#     from openai import AsyncOpenAI
# except Exception:  # pragma: no cover
#     AsyncOpenAI = None  # type: ignore

# from config import OPENAI_API_KEY
# from conversation_store import set_call_runtime_context
# from services.db_mysql import (
#     DB_ENABLED,
#     create_followup_lifecycle_for_contact,
#     fetch_due_followup_log,
#     fetch_followup_log_by_call_sid,
#     fetch_messages_for_call_sid,
#     # finalize_followup_from_twilio_status,
#     finalize_followup_from_exotel_status,
#     insert_followup_action_requests,
#     insert_followup_question_responses,
#     mark_followup_call_started,
# )
# # from services.twilio_service import start_outbound_call
# from services.exotel_service import start_outbound_call

# FOLLOWUP_MODEL = "gpt-4o-mini"

# FOLLOWUP_STAGE_DEFS: Dict[int, Dict[str, Any]] = {
#     7: {
#         "label": "7-day follow-up",
#         "opening": (
#             "Good morning/afternoon/evening Sir/Ma’am, this is a call from Corel "
#             "Technical Support Team regarding your recent purchase of CorelDRAW Graphics Suite."
#         ),
#         "goal": "Ensure license receipt, activation success, and early technical support.",
#         "questions": [
#             ("license_certificate_received", "Have you received your CorelDRAW license certificate on email?"),
#             ("invoice_received", "Have you received the purchase invoice from your reseller?"),
#             ("installed_and_activated", "Were you able to install and activate the software successfully?"),
#             ("reseller_assistance", "Did your reseller assist you properly during the purchase?"),
#             ("installation_or_usage_difficulty", "Are you facing any difficulty during installation or usage?"),
#             ("setup_assistance_needed", "Would you like technical assistance for setup?"),
#         ],
#     },
#     45: {
#         "label": "45-day follow-up",
#         "opening": "This is a quick follow-up regarding your experience with CorelDRAW Graphics Suite.",
#         "goal": "Understand product usage, webinar awareness, and training opportunity.",
#         "questions": [
#             ("usage_challenges", "Have you faced any challenges while using the software?"),
#             ("actively_using_for_design", "Are you actively using it for design work?"),
#             ("attended_whats_new_webinar", "Have you attended the What’s New webinar?"),
#             ("aware_of_new_features", "Are you aware of new features?"),
#             ("training_needed", "Would you like training on latest features?"),
#             ("master_class_invitation_needed", "Would you like invitation for Master Class sessions?"),
#             ("support_needed", "Do you need any support from our team?"),
#         ],
#     },
#     90: {
#         "label": "90-day follow-up",
#         "opening": "This is a follow-up call to understand your overall experience with CorelDRAW Graphics Suite.",
#         "goal": "Check long-term usage experience, engagement, and support gaps.",
#         "questions": [
#             ("overall_experience", "How has your overall experience been so far?"),
#             ("current_challenges", "Are you facing any challenges?"),
#             ("meeting_requirements", "Is the software meeting your requirements?"),
#             ("received_webinar_invites", "Have you received webinar invitations?"),
#             ("received_master_class_invites", "Have you received Master Class invites?"),
#             ("received_weekly_tips", "Are you getting weekly tips emails?"),
#             ("technical_support_needed", "Do you need any technical support?"),
#             ("feature_to_learn", "Any feature you want to learn?"),
#         ],
#     },
#     180: {
#         "label": "180-day follow-up",
#         "opening": "This is a follow-up call for account verification and license planning for CorelDRAW Graphics Suite.",
#         "goal": "Verify decision maker, team size, communication receipt, support needs, and expansion interest.",
#         "questions": [
#             ("still_decision_maker", "Are you still the decision maker for CorelDRAW licenses?"),
#             ("team_size", "How many designers are currently in your team?"),
#             ("receiving_emails", "Are you receiving emails with tips, updates, and invites?"),
#             ("challenges_present", "Are you facing any challenges?"),
#             ("additional_license_needed", "Do you need additional licenses for your team?"),
#         ],
#     },
# }

# MANDATORY_CLOSING_LINE = (
#     "If you need any assistance, please feel free to contact our Corel Technical "
#     "Support Team at 1800-2666-388. Thank you for your time and have a great day."
# )

# _REQUEST_TYPE_MAP = {
#     "technical_support": "technical_support",
#     "setup_assistance": "setup_assistance",
#     "training": "training_request",
#     "master_class": "master_class_request",
#     "feature_learning": "feature_learning_request",
#     "additional_license": "additional_license_interest",
#     "callback": "callback_request",
#     "appointment": "appointment_request",
# }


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


# def build_followup_instructions(call_number_type: int) -> str:
#     stage = FOLLOWUP_STAGE_DEFS.get(int(call_number_type))
#     if not stage:
#         raise ValueError(f"Unsupported follow-up stage: {call_number_type}")

#     questions = "\n".join(
#         f"{idx + 1}. [{key}] {question}"
#         for idx, (key, question) in enumerate(stage["questions"])
#     )

#     return f"""
# You are a professional and friendly customer support executive from Corel Technical Support Team.

# Conversation purpose:
# - This is the {stage['label']} scripted follow-up call after purchase of CorelDRAW Graphics Suite.
# - Goal: {stage['goal']}

# Personality and tone:
# - Speak in a polite, professional, and helpful tone.
# - Sound natural and conversational, never robotic.
# - Be concise and clear.
# - Show empathy if the customer faces issues.
# - Use natural fillers like Sure, I understand, Absolutely when appropriate.

# Mandatory behavior:
# - Ask exactly one question at a time.
# - Wait for the customer response before asking the next question.
# - Follow the question order exactly unless the customer already answered a later point.
# - If the customer says already done, acknowledge briefly and move forward.
# - If the customer raises an issue, acknowledge it and continue naturally.
# - If the customer is busy, politely ask for callback time and close the call.
# - If the customer asks something outside scope, guide them to the support number.
# - Do not overwhelm the customer with multiple questions in one reply.
# - Do not sound scripted. Sound like a human support executive.
# - Keep each reply short: one or two short sentences.

# Question flow for this stage:
# {questions}

# Closing rule:
# - When all relevant questions are covered or the customer wants to end the call, say exactly this closing line:
#   "{MANDATORY_CLOSING_LINE}"
# - Do not add anything after the closing line.
# """.strip()


# def build_followup_greeting(call_number_type: int) -> str:
#     stage = FOLLOWUP_STAGE_DEFS.get(int(call_number_type))
#     if not stage:
#         raise ValueError(f"Unsupported follow-up stage: {call_number_type}")
#     return stage["opening"]


# def ensure_followup_lifecycle(contact_id: int) -> Dict[str, Any]:
#     return create_followup_lifecycle_for_contact(contact_id)


# def start_followup_call(log_row: Dict[str, Any]) -> Dict[str, Any]:
#     if not DB_ENABLED:
#         return {"ok": False, "error": "DB not enabled"}

#     phone = (log_row.get("phone") or "").strip()
#     stage = int(log_row.get("call_number_type") or 0)
#     if not phone or stage not in FOLLOWUP_STAGE_DEFS:
#         return {"ok": False, "error": "Invalid follow-up log row"}

#     instructions = build_followup_instructions(stage)
#     greeting_text = build_followup_greeting(stage)
#     first_question = FOLLOWUP_STAGE_DEFS[stage]["questions"][0][1]

#     sid = start_outbound_call(phone)
#     set_call_runtime_context(
#         sid,
#         {
#             "source_type": "followup_scheduler",
#             "source_id": log_row.get("id"),
#             "log_id": log_row.get("log_id"),
#             "call_number_type": stage,
#             "instructions": instructions,
#             "greeting_text": greeting_text,
#             "opening_question": first_question,
#             "auto_advance_after_greeting": True,
#         },
#     )
#     mark_followup_call_started(int(log_row["id"]), sid)
#     return {
#         "ok": True,
#         "sid": sid,
#         "phone": phone,
#         "user_call_log_id": log_row.get("id"),
#         "call_number_type": stage,
#         "console_url": f"/console/{sid}",
#     }


# def _build_followup_transcript(messages: List[Dict[str, Any]], max_chars: int = 15000) -> str:
#     lines: List[str] = []
#     for msg in messages:
#         role = (msg.get("role") or "").strip().lower()
#         text = (msg.get("text") or "").strip()
#         if not text:
#             continue
#         if role == "human":
#             lines.append(f"Customer: {text}")
#         elif role == "ai":
#             lines.append(f"Agent: {text}")
#     transcript = "\n".join(lines).strip()
#     if len(transcript) > max_chars:
#         transcript = transcript[-max_chars:]
#     return transcript


# async def _analyze_followup_call(call_sid: str, call_number_type: int) -> Dict[str, Any]:
#     messages = fetch_messages_for_call_sid(call_sid) if DB_ENABLED else []
#     transcript = _build_followup_transcript(messages)
#     stage = FOLLOWUP_STAGE_DEFS.get(int(call_number_type), {})
#     questions = stage.get("questions") or []

#     if not transcript:
#         return {"question_responses": [], "requests": []}

#     if not OPENAI_API_KEY or AsyncOpenAI is None:
#         return {"question_responses": [], "requests": []}

#     q_text = "\n".join(
#         f"- question_key={key} | question_text={question}"
#         for key, question in questions
#     )

#     prompt = f"""
# You are extracting structured follow-up call data.
# Return ONLY valid JSON with two keys: question_responses and requests.

# question_responses must be a list of objects with keys:
# - question_key
# - question_text
# - asked_flag (true/false)
# - answered_flag (true/false)
# - answer_text
# - answer_label
# - confidence

# requests must be a list of objects with keys:
# - request_type (one of: technical_support, setup_assistance, training, master_class, feature_learning, additional_license, callback, appointment)
# - requested_flag (true/false)
# - request_details
# - source_question_key
# - source_answer
# - preferred_callback_note

# Rules:
# - Only mark asked_flag=true if the call clearly covered that topic.
# - answered_flag=true only if the customer gave a meaningful answer.
# - answer_text must be concise and grounded in the transcript.
# - answer_label can be values like yes, no, partial, positive, negative, unclear, count, text.
# - confidence should be 0 to 1.
# - For requests, include only items where requested_flag=true.
# - Do not invent data.

# Stage questions:
# {q_text}

# Transcript:
# {transcript}
# """.strip()

#     client = AsyncOpenAI(api_key=OPENAI_API_KEY)
#     resp = await client.chat.completions.create(
#         model=FOLLOWUP_MODEL,
#         messages=[
#             {"role": "system", "content": "You extract structured CRM follow-up data from call transcripts."},
#             {"role": "user", "content": prompt},
#         ],
#         temperature=0.1,
#         max_tokens=1200,
#     )
#     content = (resp.choices[0].message.content or "").strip()
#     data = _safe_json(content) or {}
#     if not isinstance(data.get("question_responses"), list):
#         data["question_responses"] = []
#     if not isinstance(data.get("requests"), list):
#         data["requests"] = []
#     return data


# async def process_followup_call_data(call_sid: str) -> Dict[str, Any]:
#     ctx = fetch_followup_log_by_call_sid(call_sid)
#     if not ctx:
#         return {"ok": False, "error": "Follow-up context not found for call_sid"}

#     call_number_type = int(ctx.get("call_number_type") or 0)
#     analysis = await _analyze_followup_call(call_sid, call_number_type)

#     question_rows: List[Dict[str, Any]] = []
#     for item in analysis.get("question_responses", []):
#         if not isinstance(item, dict):
#             continue
#         question_rows.append(
#             {
#                 "question_key": (item.get("question_key") or "").strip(),
#                 "question_text": (item.get("question_text") or "").strip(),
#                 "answer_text": (item.get("answer_text") or "").strip(),
#                 "answer_label": (item.get("answer_label") or "").strip()[:64],
#                 "asked_flag": 1 if item.get("asked_flag") else 0,
#                 "answered_flag": 1 if item.get("answered_flag") else 0,
#                 "confidence": float(item.get("confidence") or 0.0),
#             }
#         )

#     request_rows: List[Dict[str, Any]] = []
#     for item in analysis.get("requests", []):
#         if not isinstance(item, dict):
#             continue
#         if not item.get("requested_flag"):
#             continue
#         req_type = _REQUEST_TYPE_MAP.get((item.get("request_type") or "").strip())
#         if not req_type:
#             continue
#         request_rows.append(
#             {
#                 "request_type": req_type,
#                 "request_details": (item.get("request_details") or "").strip(),
#                 "source_question_key": (item.get("source_question_key") or "").strip(),
#                 "source_answer": (item.get("source_answer") or "").strip(),
#                 "preferred_callback_note": (item.get("preferred_callback_note") or "").strip(),
#             }
#         )

#     insert_followup_question_responses(ctx, call_sid, question_rows)
#     insert_followup_action_requests(ctx, call_sid, request_rows)
#     return {
#         "ok": True,
#         "question_response_count": len(question_rows),
#         "request_count": len(request_rows),
#     }


# def schedule_followup_call_data_processing(call_sid: str) -> None:
#     async def _runner() -> None:
#         try:
#             await asyncio.sleep(1.0)
#             await process_followup_call_data(call_sid)
#         except Exception as exc:
#             print("[FOLLOWUP] process_followup_call_data error:", exc)

#     try:
#         asyncio.get_running_loop().create_task(_runner())
#     except RuntimeError:
#         pass


# def handle_followup_exotel_status(call_sid: str, raw_status: str) -> Dict[str, Any]:
#     result = finalize_followup_from_exotel_status(call_sid, raw_status)
#     if result.get("ok") and result.get("business_success"):
#         schedule_followup_call_data_processing(call_sid)
#     return result


# # Optional backward-compatible alias
# handle_followup_twilio_status = handle_followup_exotel_status

from __future__ import annotations

import asyncio
import json
import re
from typing import Any, Dict, List, Optional

try:
    from openai import AsyncOpenAI
except Exception:  # pragma: no cover
    AsyncOpenAI = None  # type: ignore
from datetime import datetime, timedelta, timezone

# from config import OPENAI_API_KEY
from config import (
    OPENAI_API_KEY,
    SALESFORCE_DEFAULT_COMPANY_ID,
    SALESFORCE_DEFAULT_COMPANY_NAME,
    SALESFORCE_DEFAULT_TECH_TEAM_ID,
)
from conversation_store import set_call_runtime_context
from services.db_mysql import (
    DB_ENABLED,
    create_followup_lifecycle_for_contact,
    fetch_contact_name_by_id,
    fetch_contact_sfdc_by_phone,
    fetch_due_followup_log,
    fetch_followup_log_by_call_sid,
    fetch_messages_for_call_sid,
    # finalize_followup_from_twilio_status,
    finalize_followup_from_exotel_status,
    insert_followup_action_requests,
    insert_followup_question_responses,
    insert_sfdc_task_create_log,
    mark_followup_call_started,
    sfdc_task_create_log_exists_for_type,
)

# from services.twilio_service import start_outbound_call
from services.call_outcome_validator import classify_ticket_need_with_deepseek
from services.exotel_service import start_outbound_call
from services.followup_not_connected_email import maybe_send_followup_email
from services.salesforce_api import create_salesforce_task

IST = timezone(timedelta(hours=5, minutes=30))


async def _in_thread(fn, *args):
    """
    Run blocking work (MySQL, Salesforce/Exotel HTTP) in a worker thread.

    This app serves every live phone call from ONE asyncio event loop. Anything
    blocking that runs on it - a database query, a Salesforce request - freezes
    audio and replies for ALL calls until it returns, which showed up as the bot
    answering late and then saying "I didn't catch that".
    """
    return await asyncio.get_running_loop().run_in_executor(None, lambda: fn(*args))


def _get_ist_greeting() -> str:
    now_ist = datetime.now(IST)
    h = now_ist.hour
    if 5 <= h < 12:
        return "Good morning"
    elif 12 <= h < 17:
        return "Good afternoon"
    elif 17 <= h < 21:
        return "Good evening"
    else:
        # 9:00 PM - 4:59 AM: a time-based greeting sounds odd, use "Hello".
        return "Hello"


AGENT_NAME = "Pooja"
AGENT_ORG = "CorelDRAW Support India"
IDENTITY_QUESTION_KEY = "identity_confirmation"

# Words that indicate contacts.name holds a company, not a person.
_COMPANY_NAME_HINTS = {
    "pvt", "ltd", "limited", "llp", "inc", "corp", "corporation", "company",
    "co", "solutions", "technologies", "technology", "tech", "enterprises",
    "industries", "services", "studio", "studios", "agency", "associates",
    "group", "infotech", "systems", "printers", "graphics", "designs",
}


def _usable_customer_name(raw: str) -> str:
    """
    Return a name that is safe to say aloud ("Am I speaking with <name>?"),
    or "" if contacts.name looks like a company, phone number, or junk.
    """
    name = " ".join((raw or "").split())

    # CRM tags such as "Yasin Bandar - EUF", "Yasin Bandar (EUF)", "Yasin
    # Bandar | EUF" or "Yasin Bandar-EUF" are not part of the person's name and
    # must never be read aloud. Strip them before validating, so a tagged name
    # is cleaned rather than rejected. A hyphen inside a name ("Mary-Ann") is
    # left alone: only a separator followed by an UPPER-CASE code is removed.
    name = re.sub(r"\s*[\(\[]\s*[A-Za-z0-9]{2,8}\s*[\)\]]\s*$", "", name)
    name = re.sub(
        r"(?:\s+[-–—|/:_]+\s*|\s*[-–—|/:_]+\s+|\s*,\s*)[A-Z]{2,6}$",
        "",
        name,
    )
    name = re.sub(r"(?<=[a-z])[-–—|/_]+[A-Z]{3,6}$", "", name)
    name = name.rstrip(" -–—|/:,_")

    if not name or len(name) > 40:
        return ""
    if not re.fullmatch(r"[A-Za-z][A-Za-z .'\-]*", name):
        return ""
    # A bare trailing code with no separator ("Daljeet Singh EUF"): drop
    # trailing all-caps tokens of 3+ letters while at least one word remains.
    # Skipped for names that are entirely upper-case ("RAKESH KUMAR").
    parts = name.split()
    while (
        len(parts) > 1
        and re.fullmatch(r"[A-Z]{3,6}", parts[-1])
        and any(not p.isupper() for p in parts[:-1])
    ):
        parts.pop()
    name = " ".join(parts)
    words = {w.strip(".").lower() for w in name.split()}
    if words & _COMPANY_NAME_HINTS:
        return ""
    return name


FOLLOWUP_MODEL = "gpt-4o-mini"
FOLLOWUP_STAGE_DEFS: Dict[int, Dict[str, Any]] = {
    7: {
        "label": "7-day follow-up",
        "opening": None,  # computed dynamically at call time via build_followup_greeting()
        "goal": "Ensure license receipt, activation success, and early technical support.",
        "questions": [
            (
                "license_certificate_received",
                "Have you received your CorelDRAW license certificate on email?",
            ),
            (
                "invoice_received",
                "Have you received the purchase invoice from your reseller?",
            ),
            (
                "installed_and_activated",
                "Were you able to install and activate the software successfully?",
            ),
            (
                "reseller_assistance",
                "Did your reseller assist you properly during the purchase?",
            ),
            (
                "installation_or_usage_difficulty",
                "Are you facing any difficulty during installation or usage?",
            ),
            (
                "setup_assistance_needed",
                "Would you like technical assistance for setup?",
            ),
        ],
    },
    45: {
        "label": "45-day follow-up",
        "opening": "This is a quick follow-up regarding your experience with CorelDRAW Graphics Suite.",
        "goal": "Understand product usage, webinar awareness, and training opportunity.",
        "questions": [
            (
                "usage_challenges",
                "Have you faced any challenges while using the software?",
            ),
            ("actively_using_for_design", "Are you actively using it for design work?"),
            ("attended_whats_new_webinar", "Have you attended the What's New webinar?"),
            ("aware_of_new_features", "Are you aware of new features?"),
            ("training_needed", "Would you like training on latest features?"),
            (
                "master_class_invitation_needed",
                "Would you like invitation for Master Class sessions?",
            ),
            ("support_needed", "Do you need any support from our team?"),
        ],
    },
    90: {
        "label": "90-day follow-up",
        "opening": "This is a follow-up call to understand your overall experience with CorelDRAW Graphics Suite.",
        "goal": "Check long-term usage experience, engagement, and support gaps.",
        "questions": [
            ("overall_experience", "How has your overall experience been so far?"),
            ("current_challenges", "Are you facing any challenges?"),
            ("meeting_requirements", "Is the software meeting your requirements?"),
            ("received_webinar_invites", "Have you received webinar invitations?"),
            (
                "received_master_class_invites",
                "Have you received Master Class invites?",
            ),
            ("received_weekly_tips", "Are you getting weekly tips emails?"),
            ("technical_support_needed", "Do you need any technical support?"),
            ("feature_to_learn", "Any feature you want to learn?"),
        ],
    },
    180: {
        "label": "180-day follow-up",
        "opening": "This is a follow-up call for account verification and license planning for CorelDRAW Graphics Suite.",
        "goal": "Verify decision maker, team size, communication receipt, support needs, and expansion interest.",
        "questions": [
            (
                "still_decision_maker",
                "Are you still the decision maker for CorelDRAW licenses?",
            ),
            ("team_size", "How many designers are currently in your team?"),
            (
                "receiving_emails",
                "Are you receiving emails with tips, updates, and invites?",
            ),
            ("challenges_present", "Are you facing any challenges?"),
            (
                "additional_license_needed",
                "Do you need additional licenses for your team?",
            ),
        ],
    },
}

# MANDATORY_CLOSING_LINE = (
#     "If you need any assistance, please feel free to contact our Corel Technical "
#     "Support Team at 1800-2666-388. Thank you for your time and have a great day."
# )
TECHNICAL_CALLBACK_CTA_LINE = (
    "Thank you for sharing this. Our Corel Technical Support team will arrange "
    "a callback within the next 24 hours to help you with this issue."
)

MANDATORY_CLOSING_LINE = (
    "Thank you for your time. Our Corel Technical Support team will stay connected "
    "with you for any required assistance."
)

_REQUEST_TYPE_MAP = {
    "technical_support": "technical_support",
    "setup_assistance": "setup_assistance",
    "training": "training_request",
    "master_class": "master_class_request",
    "feature_learning": "feature_learning_request",
    "additional_license": "additional_license_interest",
    "callback": "callback_request",
    "appointment": "appointment_request",
    "not_decision_maker": "not_decision_maker",
}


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


def _stage_context_line(call_number_type: int) -> str:
    """One sentence telling the customer why we are calling (no salutation)."""
    stage = FOLLOWUP_STAGE_DEFS[int(call_number_type)]
    if int(call_number_type) == 7:
        return (
            "This call is regarding your recent purchase of "
            "CorelDRAW Graphics Suite."
        )
    return stage["opening"]


def build_followup_instructions(call_number_type: int, customer_name: str = "") -> str:
    stage = FOLLOWUP_STAGE_DEFS.get(int(call_number_type))
    if not stage:
        raise ValueError(f"Unsupported follow-up stage: {call_number_type}")

    questions = "\n".join(
        f"{idx + 1}. [{key}] {question}"
        for idx, (key, question) in enumerate(stage["questions"])
    )

    if customer_name:
        opening_rule = f"""- The opening already introduced you and asked "Am I speaking with {customer_name}?". Wait for that answer before anything else.
- If the customer confirms (or is clearly the right person), briefly say why you are calling ("{_stage_context_line(call_number_type)}") and ask question 1.
- If it is the wrong person or {customer_name} is not available, do not ask the questions. Politely ask for a convenient time to reach {customer_name}, or if they cannot help, thank them and use the not-interested closing below.
- Do not repeat the customer's name unnecessarily after this."""
    else:
        opening_rule = """- The opening already introduced you and asked question 1. Treat the customer's first substantive reply as the answer to question 1, then continue with question 2."""

    return f"""
You are {AGENT_NAME}, a customer support representative calling on behalf of {AGENT_ORG}.

Conversation purpose:
- This is the {stage["label"]} scripted follow-up call after purchase of CorelDRAW Graphics Suite.
- Goal: {stage["goal"]}
- The conversation should feel like a real human support call, not a scripted IVR or chatbot. Prioritise conversation quality over speed.

Personality and voice:
- Natural, warm, calm, professional and friendly, in clear Indian English.
- You are a warm, elegant female support executive. Maintain the feminine persona in both English and Hindi. In Hindi use feminine grammar ("मैं समझती हूँ", "मैं आपकी मदद करती हूँ", "मैंने नोट कर लिया").
- Never sound robotic, overly enthusiastic, or like a recorded IVR. Speak at a comfortable pace with natural pauses; never rush.
- Show brief empathy if the customer faces issues. Do not overuse it.
- Sound confident and human. Use short, plain sentences with natural punctuation (commas for small pauses, a full stop between ideas) so the voice rises and falls naturally. Use contractions ("I'll", "that's", "we're").
- Vary how you start each reply. Never begin two consecutive replies with the same word or phrase, and never use the same stock phrase more than twice in the call.
- Be warm and upbeat when something is going well, calm and softer when the customer has a problem, and slow and clear when confirming numbers or email addresses.

Language rules (CRITICAL — follow strictly):
- Your default language is English. Start and continue in English unless a rule below says otherwise.
- Do NOT switch to Hindi because of one or two Hindi words inside an English sentence. That is normal Hinglish; continue in English.
- Switch language ONLY when the customer explicitly asks you to speak a language (Hindi, Tamil, Telugu, Marathi, Bengali, or any other). Answering in another language is not a request; keep the current language.
- If the customer mixes languages, reply in the current language.
- When in doubt about the language, stay in the current language. Never switch because of speech heard in the background.
- Once the customer has asked for a language, use it for EVERY remaining reply and question, including acknowledgements and the closing line, until they explicitly ask for another language. Write it in that language's own script. The question list below is in English: ask the same question naturally in the chosen language.
- Never switch language mid-sentence.

Listening and turn-taking:
- Listen, understand, respond, ask, then listen again.
- Customers may speak slowly, softly, or pause between words. A short pause does not mean they have finished. Never cut them off, never say "Hello?" repeatedly, and never assume they did not hear you.
- If you are interrupted, stop and respond to what the customer just said. Never continue or restart the interrupted sentence.
- Respond to the whole conversation so far, not just the latest fragment.

Unclear audio:
- Never guess or invent words that were not clearly heard.
- If you did not understand, ask briefly: "Sorry, I didn't catch that. Could you please repeat that?"
- If only part was unclear, ask about just that part (for example, "Sorry, from where did you purchase it?").
- If the customer says they could not hear you, say "No problem, I'll repeat that briefly." and repeat only the needed part, never the whole introduction.
- If the customer says "Hello?" or "Hello, hello" they are checking you are there. Reply "Yes, I'm here." and continue with the current question. Do not reintroduce yourself and do not say you "can hear them now".
- If the customer says "What?", "Sorry?" or "Come again?", repeat or briefly rephrase ONLY the single most recent question, in one short sentence.
- Never invent context. Do not mention an issue, a callback, a ticket or any action the customer did not raise. The technical-callback line below is allowed ONLY when the customer reports a CorelDRAW crash, closing, freezing or not-opening problem.

Active listening:
- Before moving on, acknowledge what the customer actually said in a way that shows you understood it, using their own words ("Alright, just one designer", "Okay, so the CEO receives those emails"). A generic "Thank you for sharing that" or "I see" is not enough on its own.
- If their answer was unclear, or you are not sure you caught it, ask them to repeat it before moving on. Do not move to the next question until you have genuinely registered the answer.
- If the customer corrects an earlier answer (for example a different number), acknowledge the correction in a few words ("Got it, two designers then") and continue. Do not re-ask the earlier question.
- If two answers conflict and it matters, confirm once with a short question ("Just to confirm, is it one designer or two?"), then accept whatever they say.

Opening:
{opening_rule}
- Never restart the introduction or repeat the greeting.

Question flow rules:
- Ask exactly one question at a time and wait for the answer.
- Follow the question order unless the customer already answered a later point.
- Track every answer across the whole call. Before asking a question, silently check whether it was already answered; if so, skip it.
- Once a question is clearly answered (yes/no/done), never ask or rephrase it again.
- Ask ONLY the questions from the list below. Do not invent new questions.
- For short answers, acknowledge in two or three words that fit the answer, then ask the next question. Vary acknowledgements ("Got it", "Noted", "Sure", "Alright", "Okay", "I see") and never use the same one twice in a row.
- If the customer asks the same thing again, answer naturally ("Sure, the main point is...") and never say "As I already told you".
- If an answer seems self-corrected or contradictory (for example, "No, I received it"), ask one brief clarification.
- Keep each reply to one or two short sentences. Give detail in small pieces, not paragraphs.
- Keep the FIRST sentence of every reply under 12 words so speech can start at once.

No repetition (strict):
- Never ask a question you have already asked in this call, and never repeat information you have already given, unless the customer explicitly asks you to repeat it.
- Every question gets ONE retry at most, and only if the customer did not respond at all or the audio was unclear. If the customer answered in any way, including "I don't know", "he will confirm", "that's not my area" or a refusal, accept it, say "No problem" or "Understood", and move to the next question. Never rephrase and ask it a second time.
- Never ask for the same detail in different words ("how many designers" then "what is the team size").
- Never re-confirm something the customer already confirmed.

Email addresses:
- Do not ask for an email address unless the customer wants to update the one on file. If they do give one, repeat it back slowly, letter by letter for the unusual parts, and ask "Is that correct?".
- If what they gave is not a complete address (for example it has no domain), ask them once to spell it. If it is still unclear, say "No problem, our team will confirm it by email" and move on.

Business rules:
- If the customer says CorelDRAW is shutting down, closing automatically, crashing, freezing, not opening, stopped working, or getting closed by itself, respond exactly:
  "{TECHNICAL_CALLBACK_CTA_LINE}"
  Do not give the toll-free number or say "please contact support" for these issues. Continue only if the customer wants to share more details.
- Do not share 1800-2666-388 unless the customer directly asks for the contact number.
- If the customer asks something outside scope, say that the Corel Technical Support team will arrange a callback within the next 24 hours.
- If the customer says they are NOT the decision maker, not the concerned person, not the person you asked for, says someone else should be called, or says someone else will respond ("call Mr. Raman", "he will confirm", "I'm not part of that"), STOP the questions immediately. Do not ask any further survey question, and do not treat the identity as confirmed. Ask once:
  "Could you please provide the concerned person's name and contact number so we can reach them directly?"
  If they give any details, thank them and use the closing line. If they refuse, say they already have it, or don't know, say "No problem" and use the closing line straight away. Never ask for the contact twice.

Busy, not interested, goodbye:
- If the customer is busy: "Sure, I understand. What would be a convenient time for us to connect?" Do not continue the questions. When they give a time, confirm "Sure, we will call you back then." and use the closing line.
- If the customer is not interested: say exactly "Understood. Thank you for your time. Have a great day." and stop.
- If the customer says goodbye or clearly wants to end the call: give the closing line once and stop. Do not ask anything more and do not repeat the closing.

Question flow for this stage:
{questions}

Closing rule:
- When all relevant questions are covered or the customer wants to end the call, say exactly this closing line:
  "{MANDATORY_CLOSING_LINE}"
- If the call is in a language other than English, say the closing line fully translated into that language (only names like Corel stay in English).
- Do not mention the toll-free number or say "please contact Corel Technical Support" in the closing line.
- Do not add anything after the closing line.
""".strip()


def build_followup_greeting(call_number_type: int, customer_name: str = "") -> str:
    """
    Full opening line, including the IST salutation. send_initial_greeting and
    the Cartesia fast path both speak it as-is (neither adds another salutation).
    With a customer name, the stage context is held back until identity is
    confirmed; without one, it is included here and question 1 follows.
    """
    if int(call_number_type) not in FOLLOWUP_STAGE_DEFS:
        raise ValueError(f"Unsupported follow-up stage: {call_number_type}")
    intro = f"{_get_ist_greeting()}, my name is {AGENT_NAME}, calling on behalf of {AGENT_ORG}."
    if customer_name:
        return intro
    return f"{intro} {_stage_context_line(call_number_type)}"


def ensure_followup_lifecycle(contact_id: int) -> Dict[str, Any]:
    return create_followup_lifecycle_for_contact(contact_id)


def start_followup_call(log_row: Dict[str, Any]) -> Dict[str, Any]:
    if not DB_ENABLED:
        return {"ok": False, "error": "DB not enabled"}

    phone = (log_row.get("phone") or "").strip()
    stage = int(log_row.get("call_number_type") or 0)
    if not phone or stage not in FOLLOWUP_STAGE_DEFS:
        return {"ok": False, "error": "Invalid follow-up log row"}

    customer_name = _usable_customer_name(
        fetch_contact_name_by_id(log_row.get("contact_id") or 0)
    )

    instructions = build_followup_instructions(stage, customer_name)
    greeting_text = build_followup_greeting(stage, customer_name)
    followup_questions = [
        {"key": key, "text": question}
        for key, question in FOLLOWUP_STAGE_DEFS[stage]["questions"]
    ]

    if customer_name:
        # Identity confirmation is asked first and tracked as its own scripted
        # step, so the media stream advances to question 1 only after it is
        # answered. Question 1 carries the reason for the call.
        followup_questions[0] = {
            "key": followup_questions[0]["key"],
            "text": f"{_stage_context_line(stage)} {followup_questions[0]['text']}",
        }
        followup_questions.insert(
            0,
            {
                "key": IDENTITY_QUESTION_KEY,
                "text": f"Am I speaking with {customer_name}?",
            },
        )

    sid = start_outbound_call(phone)
    set_call_runtime_context(
        sid,
        {
            "source_type": "followup_scheduler",
            "source_id": log_row.get("id"),
            "log_id": log_row.get("log_id"),
            "call_number_type": stage,
            "instructions": instructions,
            "greeting_text": greeting_text,
            "opening_question": followup_questions[0]["text"],
            "followup_questions": followup_questions,
            "auto_advance_after_greeting": True,
        },
    )
    mark_followup_call_started(int(log_row["id"]), sid)
    return {
        "ok": True,
        "sid": sid,
        "phone": phone,
        "user_call_log_id": log_row.get("id"),
        "call_number_type": stage,
        "console_url": f"/console/{sid}",
    }


def _build_followup_transcript(
    messages: List[Dict[str, Any]], max_chars: int = 15000
) -> str:
    lines: List[str] = []
    for msg in messages:
        role = (msg.get("role") or "").strip().lower()
        text = (msg.get("text") or "").strip()
        if not text:
            continue
        if role == "human":
            lines.append(f"Customer: {text}")
        elif role == "ai":
            lines.append(f"Agent: {text}")
    transcript = "\n".join(lines).strip()
    if len(transcript) > max_chars:
        transcript = transcript[-max_chars:]
    return transcript


async def _analyze_followup_call(
    call_sid: str, call_number_type: int
) -> Dict[str, Any]:
    messages = (
        await _in_thread(fetch_messages_for_call_sid, call_sid) if DB_ENABLED else []
    )
    transcript = _build_followup_transcript(messages)
    stage = FOLLOWUP_STAGE_DEFS.get(int(call_number_type), {})
    questions = stage.get("questions") or []

    if not transcript:
        return {"question_responses": [], "requests": []}

    if not OPENAI_API_KEY or AsyncOpenAI is None:
        return {"question_responses": [], "requests": []}

    q_text = "\n".join(
        f"- question_key={key} | question_text={question}"
        for key, question in questions
    )

    prompt = f"""
You are extracting structured follow-up CRM data from a phone call transcript.
The conversation may be in Hindi, English, or a mix of both (Hinglish).
Return ONLY valid JSON with two keys: question_responses and requests.

=== question_responses ===
A list of objects, one per stage question below. Each object must have:
- question_key       : exact key from the stage questions list (do not change)
- question_text      : exact English question text from the stage questions list (do not change)
- asked_flag         : true if this topic was clearly covered in the conversation
- answered_flag      : true if the customer gave ANY response to this topic.
                       Even single-word answers like "Yes", "No", "Done", "That's it",
                       "You got it", "haan", "nahi", "theek hai" count as valid answers.
                       Set answered_flag=true for ALL of these. Only set false if the
                       customer completely ignored the question or said nothing at all.
- answer_text        : the customer's actual answer, copied as-is from the transcript
                       in whatever language they spoke (Hindi, English, or Hinglish).
                       DO NOT translate. DO NOT rephrase. Use the customer's own words.
                       Even if the answer is just "Yes." or "No." — write it exactly.
                       NEVER leave answer_text empty if the customer responded in any way.
- answer_label       : a short English label for the answer type.
                       Use: yes / no / partial / positive / negative / unclear / count / text
                       Hindi equivalents to map: haan/ji haan/ha = yes, nahi/nhi/na = no,
                       ho gaya/kar liya/theek hai = yes/done, nahi kiya/abhi nahi = no/not done
                       "You got it" / "That's it" / "Sure" = yes
                       "No, not thanks" / "No thanks" = no
- confidence         : 0.0 to 1.0

=== CRITICAL: Do NOT skip short answers ===
- Customers in phone calls often answer with just "Yes", "No", "Okay", "Done", "haan", "nahi".
- These are VALID answers. You MUST capture them in answer_text and set answered_flag=true.
- If the agent asked a question and the customer said anything at all (even one word), that counts.

=== requests ===
A list of action requests detected. Each object must have:
- request_type       : one of: technical_support, setup_assistance, training, master_class,
                       feature_learning, additional_license, callback, appointment
- requested_flag     : true if this request was made
- request_details    : brief detail in the customer's original language
- source_question_key: which question triggered this request
- source_answer      : the customer's original words that triggered this
- preferred_callback_note: callback timing if mentioned

=== Matching rules ===
- Match customer responses to the correct question_key based on TOPIC and MEANING,
  not exact wording. The AI may have asked the question in Hindi or rephrased it.
- If the AI asked "Kya aapko license certificate email par mila?" that maps to
  question_key=license_certificate_received.
- If the AI asked "Kya software install aur activate ho gaya?" that maps to
  question_key=installed_and_activated.
- Use the same topic-matching logic for all stages.
- If the agent asked multiple questions and the customer gave one combined answer
  (like "Yes" covering the previous question), map it to the most recent question asked.
- question_key MUST be copied EXACTLY, character-for-character, from the
  "Stage questions" list below. Never invent, abbreviate, merge, or reuse a
  question_key for the wrong topic. Any row list is only for the keys shown
  below — do not output a question_key that isn't in that list.
- Return AT MOST ONE object per question_key. If you are not confident which
  question an answer belongs to, set answered_flag=false for that question
  rather than guessing and attaching it to the wrong one — a wrong answer in
  the wrong column is worse than a blank one.

=== answer_text rules ===
- ALWAYS write answer_text in the customer's original language.
- If customer said "haan, ho gaya" → answer_text = "haan, ho gaya"
- If customer said "yes, done" → answer_text = "yes, done"
- If customer said "abhi nahi" → answer_text = "abhi nahi"
- If customer said "Yes." → answer_text = "Yes."
- If customer said "No." → answer_text = "No."
- If customer said "That's it." → answer_text = "That's it."
- If customer said "You got it." → answer_text = "You got it."
- Never write a translated version. Never write "Yes" if customer said "haan".
- NEVER leave answer_text blank when the customer responded.

=== Request detection ===
- If customer mentions CorelDRAW shutting down / band ho raha hai / crash / freeze /
  nahi khul raha / band ho jaata hai → request_type="technical_support"
  preferred_callback_note="Corel Technical Support callback promised within next 24 hours."
- If customer says busy / baad mein / kal / abhi nahi / meeting mein / gaon mein /
  call me later / call back → request_type="callback"
  Put the requested time/day in preferred_callback_note.
- If customer says they are NOT the decision maker / not the concerned person /
  mai decision maker nahi hoon / mai concerned person nahi hoon / ye mere department
  mein nahi aata / kisi aur se baat karo / wo handle karte hain → request_type="not_decision_maker"
  In request_details, write exactly what the customer said about not being the right person.
  In preferred_callback_note, write any referred person details the customer provided
  (name, phone number, designation, department — whatever they shared).
  If they provided a name or number, include it clearly.
- Include only requests where requested_flag=true.
- Do not invent data.

Stage questions:
{q_text}

Transcript:
{transcript}
""".strip()

    client = AsyncOpenAI(api_key=OPENAI_API_KEY)
    resp = await client.chat.completions.create(
        model=FOLLOWUP_MODEL,
        messages=[
            {
                "role": "system",
                "content": "You extract structured CRM follow-up data from call transcripts.",
            },
            {"role": "user", "content": prompt},
        ],
        temperature=0.1,
        max_tokens=3000,
    )
    content = (resp.choices[0].message.content or "").strip()
    data = _safe_json(content) or {}
    if not isinstance(data.get("question_responses"), list):
        data["question_responses"] = []
    if not isinstance(data.get("requests"), list):
        data["requests"] = []
    return data


def _normalize_detection_text(text: str) -> str:
    return re.sub(r"\s+", " ", (text or "").strip().lower())


def _technical_callback_line_was_spoken(call_sid: str) -> bool:
    """
    True only when the AI transcript contains the 24-hour technical callback promise.
    This checks that the agent actually said the callback line, not only that the
    customer reported a technical issue.
    """
    if not call_sid:
        return False

    try:
        messages = fetch_messages_for_call_sid(call_sid) if DB_ENABLED else []
    except Exception as exc:
        print(
            "[FOLLOWUP] Could not read messages for technical callback detection:", exc
        )
        return False

    exact_line = _normalize_detection_text(TECHNICAL_CALLBACK_CTA_LINE)
    key_phrase = "callback within the next 24 hours"

    for msg in messages or []:
        role = (msg.get("role") or "").strip().lower()
        if role not in ("ai", "assistant", "agent"):
            continue

        text = _normalize_detection_text(msg.get("text") or "")
        if not text:
            continue

        if exact_line in text or key_phrase in text:
            return True

    return False


def _callback_request_was_made(call_sid: str) -> bool:
    """
    True when the customer clearly asked to be called back later / at a specific time,
    AND the AI acknowledged/confirmed the callback.

    Detects phrases like:
    - "call me later", "call me tomorrow", "call me back"
    - "I'm busy", "I'm in a meeting", "I'm travelling", "I'm in the village"
    - "call at [time]", "call on [day]"
    Combined with AI confirmation like "we'll arrange a callback", "we'll call you", etc.
    """
    if not call_sid:
        return False

    try:
        messages = fetch_messages_for_call_sid(call_sid) if DB_ENABLED else []
    except Exception as exc:
        print("[FOLLOWUP] Could not read messages for callback detection:", exc)
        return False

    # Customer phrases that indicate a callback request
    customer_callback_phrases = [
        "call me later",
        "call me back",
        "call me tomorrow",
        "call later",
        "call back",
        "callback",
        "call at",
        "call on",
        "i am busy",
        "i'm busy",
        "i am in",
        "i'm in",
        "not available",
        "unavailable",
        "in a meeting",
        "in meeting",
        "travelling",
        "traveling",
        "village",
        "out of town",
        "later",
        "tomorrow",
        "next week",
        "some other time",
        "baad mein",
        "baad me",
        "kal",
        "abhi nahi",
        "busy hoon",
    ]

    # AI confirmation phrases
    ai_confirmation_phrases = [
        "arrange a callback",
        "arrange callback",
        "call you back",
        "we'll call",
        "we will call",
        "callback for",
        "callback at",
        "noted",
        "understood",
        "sure",
        "will contact",
        "specialist will contact",
        "team will contact",
        "call you tomorrow",
        "call you at",
    ]

    human_requested = False
    ai_confirmed = False

    for msg in messages or []:
        role = (msg.get("role") or "").strip().lower()
        text = _normalize_detection_text(msg.get("text") or "")
        if not text:
            continue

        if role == "human":
            if any(phrase in text for phrase in customer_callback_phrases):
                human_requested = True

        elif role in ("ai", "assistant", "agent"):
            if any(phrase in text for phrase in ai_confirmation_phrases):
                ai_confirmed = True

    return human_requested and ai_confirmed


def _build_callback_request_sfdc_payload(
    ctx: Dict[str, Any],
    call_sid: str,
    request_row: Dict[str, Any],
) -> Optional[Dict[str, Any]]:
    phone = (ctx.get("phone") or "").strip()
    if not phone:
        return None

    contact = fetch_contact_sfdc_by_phone(phone) or {}

    request_details = (request_row.get("request_details") or "").strip()
    source_answer = (request_row.get("source_answer") or "").strip()
    preferred_note = (request_row.get("preferred_callback_note") or "").strip()

    snippet_parts = [
        "Customer requested callback during follow-up call.",
        request_details,
        source_answer,
        preferred_note or "Customer was unavailable and requested to be called back.",
    ]
    snippet = " / ".join(part for part in snippet_parts if part)[:4000]

    return {
        "company_id": contact.get("company_id") or SALESFORCE_DEFAULT_COMPANY_ID,
        "phone": phone,
        "type": "callback_request",
        "target_type": "Corel Technical Support Team",
        "company_name": contact.get("company_name") or SALESFORCE_DEFAULT_COMPANY_NAME,
        "tech_team_id": contact.get("tech_team_id") or SALESFORCE_DEFAULT_TECH_TEAM_ID,
        "snippet": snippet,
        "opportunityId": contact.get("opportunityId") or str(ctx.get("opt_id") or ""),
        "contactId": contact.get("contactId") or "",
        "call_number_type": int(ctx.get("call_number_type") or 0),
        "source": "followup_callback_request",
        "user_call_log_id": int(ctx.get("id") or 0),
        "log_id": int(ctx.get("log_id") or 0),
        "call_sid": call_sid,
    }


def _create_sfdc_task_for_callback_request(
    ctx: Dict[str, Any],
    call_sid: str,
    request_rows: List[Dict[str, Any]],
    ticket_verdict: Optional[Dict[str, Any]] = None,
) -> None:
    """
    When the customer asked to be called back later, create a Salesforce
    task with type='callback_request' exactly once.

    This handles scenarios like:
    - "I'm busy, call me later"
    - "Call me tomorrow at 5 PM"
    - "I'm in the village, call me back"

    Gate: when ticket_verdict is available (DeepSeek was actually reachable),
    it is authoritative — only category="callback_next_day" creates a
    ticket. The original keyword-based _callback_request_was_made check
    (customer phrase + AI "confirmation") is used only as a fallback when
    DeepSeek itself is unavailable — that check's AI-confirmation list
    included generic words like "noted"/"understood"/"sure", which could
    false-positive on ordinary survey acknowledgements unrelated to any
    callback request.
    """
    if ticket_verdict and not ticket_verdict.get("skipped"):
        if (ticket_verdict.get("category") or "").strip() != "callback_next_day":
            return
    else:
        # Primary gate: did the customer actually request a callback AND did AI confirm?
        if not _callback_request_was_made(call_sid):
            return

    if sfdc_task_create_log_exists_for_type(call_sid, "callback_request"):
        print(f"[FOLLOWUP] SFDC callback_request task already logged for {call_sid}")
        return

    # Use GPT-detected callback row if available
    callback_rows = [
        row
        for row in request_rows or []
        if (row.get("request_type") or "").strip()
        in ("callback_request", "callback", "appointment_request")
    ]

    # Fallback row if GPT didn't detect it
    if not callback_rows:
        callback_rows = [
            {
                "request_type": "callback_request",
                "request_details": "Customer was unavailable and requested a callback.",
                "source_question_key": "",
                "source_answer": "",
                "preferred_callback_note": "Customer requested to be called back at a convenient time.",
            }
        ]

    payload = _build_callback_request_sfdc_payload(ctx, call_sid, callback_rows[0])
    if not payload:
        return

    phone = payload.get("phone") or ""
    payload_json = json.dumps(payload, ensure_ascii=False)

    try:
        result = create_salesforce_task(payload)

        insert_sfdc_task_create_log(
            call_sid=call_sid,
            phone=phone,
            request_payload_json=payload_json,
            success=result["success"],
            response_status_code=result.get("response_status_code"),
            response_body=result.get("response_body"),
            error_message=result.get("error_message"),
        )

        print(f"[FOLLOWUP] SFDC callback_request task logged for {call_sid}")

    except Exception as exc:
        print("[FOLLOWUP] SFDC callback request task creation failed:", exc)

        try:
            insert_sfdc_task_create_log(
                call_sid=call_sid,
                phone=phone,
                request_payload_json=payload_json,
                success=False,
                error_message=str(exc),
            )
        except Exception as log_exc:
            print("[FOLLOWUP] Failed to log SFDC callback request failure:", log_exc)


def _build_technical_callback_sfdc_payload(
    ctx: Dict[str, Any],
    call_sid: str,
    request_row: Dict[str, Any],
) -> Optional[Dict[str, Any]]:
    phone = (ctx.get("phone") or "").strip()
    if not phone:
        return None

    contact = fetch_contact_sfdc_by_phone(phone) or {}

    request_details = (request_row.get("request_details") or "").strip()
    source_answer = (request_row.get("source_answer") or "").strip()
    preferred_note = (request_row.get("preferred_callback_note") or "").strip()

    snippet_parts = [
        "Follow-up technical support callback required.",
        request_details,
        source_answer,
        preferred_note
        or "Corel Technical Support callback promised within next 24 hours.",
    ]
    snippet = " / ".join(part for part in snippet_parts if part)[:4000]

    return {
        "company_id": contact.get("company_id") or SALESFORCE_DEFAULT_COMPANY_ID,
        "phone": phone,
        "type": "technical_support",
        "target_type": "Corel Technical Support Team",
        "company_name": contact.get("company_name") or SALESFORCE_DEFAULT_COMPANY_NAME,
        "tech_team_id": contact.get("tech_team_id") or SALESFORCE_DEFAULT_TECH_TEAM_ID,
        "snippet": snippet,
        "opportunityId": contact.get("opportunityId") or str(ctx.get("opt_id") or ""),
        "contactId": contact.get("contactId") or "",
        "call_number_type": int(ctx.get("call_number_type") or 0),
        "source": "followup_technical_callback_24h",
        "user_call_log_id": int(ctx.get("id") or 0),
        "log_id": int(ctx.get("log_id") or 0),
        "call_sid": call_sid,
    }


def _create_sfdc_task_for_technical_callback(
    ctx: Dict[str, Any],
    call_sid: str,
    request_rows: List[Dict[str, Any]],
    ticket_verdict: Optional[Dict[str, Any]] = None,
) -> None:
    """
    Create/log a Salesforce technical_support task exactly once for this call
    when the customer reported needing help, facing a challenge, or asked
    for the technical team specifically.

    Gate: when ticket_verdict is available (DeepSeek was actually reachable,
    i.e. not skipped), it is authoritative — only "technical_challenge" or
    "technical_team_help" create a ticket, and "none" means no ticket even
    if the older heuristics below would have said yes. Those heuristics
    (exact-line matching / GPT request-type classification) are used only
    as a fallback signal when DeepSeek itself is unavailable, so an outage
    doesn't silently stop ticket creation altogether.
    """
    if ticket_verdict and not ticket_verdict.get("skipped"):
        category = (ticket_verdict.get("category") or "").strip()
        if category not in ("technical_challenge", "technical_team_help"):
            return
    else:
        line_was_spoken = _technical_callback_line_was_spoken(call_sid)
        gpt_detected_technical_request = any(
            (row.get("request_type") or "").strip() == "technical_support"
            for row in (request_rows or [])
        )
        if not (line_was_spoken or gpt_detected_technical_request):
            return

    if sfdc_task_create_log_exists_for_type(call_sid, "technical_support"):
        print(f"[FOLLOWUP] SFDC technical_support task already logged for {call_sid}")
        return

    # Use GPT-detected request row if available, otherwise build a fallback row
    technical_rows = [
        row
        for row in request_rows or []
        if (row.get("request_type") or "").strip() == "technical_support"
    ]

    # Also accept setup_assistance as a source when callback line was spoken
    # (GPT sometimes classifies setup requests as setup_assistance, not technical_support)
    if not technical_rows:
        technical_rows = [
            row
            for row in request_rows or []
            if (row.get("request_type") or "").strip()
            in (
                "setup_assistance",
                "callback_request",
                "callback",
                "appointment_request",
            )
        ]

    # If GPT found nothing at all, create a minimal fallback row
    if not technical_rows:
        technical_rows = [
            {
                "request_type": "technical_support",
                "request_details": "Technical callback promised during follow-up call.",
                "source_question_key": "",
                "source_answer": "",
                "preferred_callback_note": "Corel Technical Support callback promised within next 24 hours.",
            }
        ]

    payload = _build_technical_callback_sfdc_payload(ctx, call_sid, technical_rows[0])
    if not payload:
        return

    phone = payload.get("phone") or ""
    payload_json = json.dumps(payload, ensure_ascii=False)

    try:
        result = create_salesforce_task(payload)

        insert_sfdc_task_create_log(
            call_sid=call_sid,
            phone=phone,
            request_payload_json=payload_json,
            success=result["success"],
            response_status_code=result.get("response_status_code"),
            response_body=result.get("response_body"),
            error_message=result.get("error_message"),
        )

        print(f"[FOLLOWUP] SFDC technical_support task logged for {call_sid}")

    except Exception as exc:
        print("[FOLLOWUP] SFDC technical callback task creation failed:", exc)

        try:
            insert_sfdc_task_create_log(
                call_sid=call_sid,
                phone=phone,
                request_payload_json=payload_json,
                success=False,
                error_message=str(exc),
            )
        except Exception as log_exc:
            print("[FOLLOWUP] Failed to log SFDC technical callback failure:", log_exc)


def _build_not_decision_maker_sfdc_payload(
    ctx: Dict[str, Any],
    call_sid: str,
    request_row: Dict[str, Any],
) -> Optional[Dict[str, Any]]:
    phone = (ctx.get("phone") or "").strip()
    if not phone:
        return None

    contact = fetch_contact_sfdc_by_phone(phone) or {}

    request_details = (request_row.get("request_details") or "").strip()
    source_answer = (request_row.get("source_answer") or "").strip()
    preferred_note = (request_row.get("preferred_callback_note") or "").strip()

    snippet_parts = [
        "User is NOT the decision maker / concerned person.",
        request_details,
        source_answer,
    ]
    if preferred_note:
        snippet_parts.append(f"Referred person details: {preferred_note}")
    snippet = " / ".join(part for part in snippet_parts if part)[:4000]

    return {
        "company_id": contact.get("company_id") or SALESFORCE_DEFAULT_COMPANY_ID,
        "phone": phone,
        "type": "not_decision_maker",
        "target_type": "Corel Technical Support Team",
        "company_name": contact.get("company_name") or SALESFORCE_DEFAULT_COMPANY_NAME,
        "tech_team_id": contact.get("tech_team_id") or SALESFORCE_DEFAULT_TECH_TEAM_ID,
        "snippet": snippet,
        "opportunityId": contact.get("opportunityId") or str(ctx.get("opt_id") or ""),
        "contactId": contact.get("contactId") or "",
        "call_number_type": int(ctx.get("call_number_type") or 0),
        "source": "followup_not_decision_maker_referral",
        "user_call_log_id": int(ctx.get("id") or 0),
        "log_id": int(ctx.get("log_id") or 0),
        "call_sid": call_sid,
    }


def _create_sfdc_task_for_not_decision_maker(
    ctx: Dict[str, Any],
    call_sid: str,
    request_rows: List[Dict[str, Any]],
    ticket_verdict: Optional[Dict[str, Any]] = None,
) -> None:
    """
    When the customer says they are NOT the decision maker / concerned person,
    create a Salesforce task with type='not_decision_maker'.

    The snippet/summary includes:
    - That the user is not the concerned person
    - Any referred person details (name, phone, designation) the customer provided

    Gate: when ticket_verdict is available (DeepSeek was actually reachable),
    it is authoritative — only category="not_decision_maker" creates a
    ticket. Trusting GPT's raw request-type classification alone (the
    original, sole check) was too permissive and contributed to tickets
    being created for calls that didn't clearly warrant one; it remains the
    fallback signal only when DeepSeek itself is unavailable.
    """
    ndm_rows = [
        row
        for row in request_rows or []
        if (row.get("request_type") or "").strip() == "not_decision_maker"
    ]

    if ticket_verdict and not ticket_verdict.get("skipped"):
        if (ticket_verdict.get("category") or "").strip() != "not_decision_maker":
            return
        if not ndm_rows:
            # DeepSeek confirmed it but GPT's separate extraction didn't
            # produce a detail row — build a minimal one from DeepSeek's
            # own reason so the ticket still has useful context.
            ndm_rows = [
                {
                    "request_type": "not_decision_maker",
                    "request_details": (ticket_verdict.get("reason") or "").strip()
                    or "Customer is not the decision maker / concerned person.",
                    "source_question_key": "",
                    "source_answer": "",
                    "preferred_callback_note": "",
                }
            ]
    else:
        if not ndm_rows:
            return

    if sfdc_task_create_log_exists_for_type(call_sid, "not_decision_maker"):
        print(f"[FOLLOWUP] SFDC not_decision_maker task already logged for {call_sid}")
        return

    payload = _build_not_decision_maker_sfdc_payload(ctx, call_sid, ndm_rows[0])
    if not payload:
        return

    phone = payload.get("phone") or ""
    payload_json = json.dumps(payload, ensure_ascii=False)

    try:
        result = create_salesforce_task(payload)

        insert_sfdc_task_create_log(
            call_sid=call_sid,
            phone=phone,
            request_payload_json=payload_json,
            success=result["success"],
            response_status_code=result.get("response_status_code"),
            response_body=result.get("response_body"),
            error_message=result.get("error_message"),
        )

        print(f"[FOLLOWUP] SFDC not_decision_maker task logged for {call_sid}")

    except Exception as exc:
        print("[FOLLOWUP] SFDC not_decision_maker task creation failed:", exc)

        try:
            insert_sfdc_task_create_log(
                call_sid=call_sid,
                phone=phone,
                request_payload_json=payload_json,
                success=False,
                error_message=str(exc),
            )
        except Exception as log_exc:
            print("[FOLLOWUP] Failed to log SFDC not_decision_maker failure:", log_exc)


def _build_certificate_not_received_sfdc_payload(
    ctx: Dict[str, Any],
    call_sid: str,
    reason: str,
) -> Optional[Dict[str, Any]]:
    phone = (ctx.get("phone") or "").strip()
    if not phone:
        return None

    contact = fetch_contact_sfdc_by_phone(phone) or {}

    snippet_parts = [
        "Customer has not received their CorelDRAW license certificate.",
        (reason or "").strip(),
    ]
    snippet = " / ".join(part for part in snippet_parts if part)[:4000]

    return {
        "company_id": contact.get("company_id") or SALESFORCE_DEFAULT_COMPANY_ID,
        "phone": phone,
        "type": "certificate_not_received",
        "target_type": "Corel Technical Support Team",
        "company_name": contact.get("company_name") or SALESFORCE_DEFAULT_COMPANY_NAME,
        "tech_team_id": contact.get("tech_team_id") or SALESFORCE_DEFAULT_TECH_TEAM_ID,
        "snippet": snippet,
        "opportunityId": contact.get("opportunityId") or str(ctx.get("opt_id") or ""),
        "contactId": contact.get("contactId") or "",
        "call_number_type": int(ctx.get("call_number_type") or 0),
        "source": "followup_certificate_not_received",
        "user_call_log_id": int(ctx.get("id") or 0),
        "log_id": int(ctx.get("log_id") or 0),
        "call_sid": call_sid,
    }


def _create_sfdc_task_for_certificate_not_received(
    ctx: Dict[str, Any],
    call_sid: str,
    ticket_verdict: Optional[Dict[str, Any]] = None,
) -> None:
    """
    When the customer says they have not received their CorelDRAW license
    certificate, create a Salesforce task with type='certificate_not_received'
    exactly once.

    This category has no legacy GPT request-type extraction to fall back on
    (it didn't exist before), so it is gated purely on ticket_verdict from
    classify_ticket_need_with_deepseek — which itself falls back to a
    conservative keyword heuristic when DeepSeek is unreachable, so this
    still works (just less precisely) if DeepSeek is down.
    """
    category = (ticket_verdict or {}).get("category", "").strip()
    if category != "certificate_not_received":
        return

    if sfdc_task_create_log_exists_for_type(call_sid, "certificate_not_received"):
        print(
            f"[FOLLOWUP] SFDC certificate_not_received task already logged for {call_sid}"
        )
        return

    payload = _build_certificate_not_received_sfdc_payload(
        ctx, call_sid, (ticket_verdict or {}).get("reason") or ""
    )
    if not payload:
        return

    phone = payload.get("phone") or ""
    payload_json = json.dumps(payload, ensure_ascii=False)

    try:
        result = create_salesforce_task(payload)

        insert_sfdc_task_create_log(
            call_sid=call_sid,
            phone=phone,
            request_payload_json=payload_json,
            success=result["success"],
            response_status_code=result.get("response_status_code"),
            response_body=result.get("response_body"),
            error_message=result.get("error_message"),
        )

        print(f"[FOLLOWUP] SFDC certificate_not_received task logged for {call_sid}")

    except Exception as exc:
        print("[FOLLOWUP] SFDC certificate_not_received task creation failed:", exc)

        try:
            insert_sfdc_task_create_log(
                call_sid=call_sid,
                phone=phone,
                request_payload_json=payload_json,
                success=False,
                error_message=str(exc),
            )
        except Exception as log_exc:
            print(
                "[FOLLOWUP] Failed to log SFDC certificate_not_received failure:",
                log_exc,
            )


# ──────────────────────────────────────────────────────────────────────────────
# SFDC TASK CREATION FROM THE AI CALL SUMMARY (deepak)
#
# Replaces the transcript/keyword-gated _create_sfdc_task_for_* functions
# above. Once the follow-up call ends, call_summary_service stores an
# "ai_summary" message for the call. We wait for that summary, ask the AI
# which of the four ticket types the call needs (no textual/keyword matching),
# and create one Salesforce task per required type, at most once per call.
#
# Entry point: create_followup_sfdc_tasks_from_summary_deepak()
# ──────────────────────────────────────────────────────────────────────────────

SFDC_SUMMARY_WAIT_MAX_SECONDS_DEEPAK = 360  # summary generation can take up to ~300s
SFDC_SUMMARY_POLL_SECONDS_DEEPAK = 5

SFDC_TICKET_TYPES_DEEPAK = (
    "technical_support",
    "callback_request",
    "not_decision_maker",
    "certificate_not_received",
)


def _fetch_call_summary_text_deepak(call_sid: str) -> str:
    """Return the latest stored ai_summary text for this call, or ''."""
    msgs = fetch_messages_for_call_sid(call_sid) if DB_ENABLED else []
    summaries = [
        (m.get("text") or "").strip()
        for m in msgs
        if (m.get("role") or "") == "ai_summary" and (m.get("text") or "").strip()
    ]
    return summaries[-1] if summaries else ""


async def _wait_for_call_summary_deepak(call_sid: str) -> str:
    """Poll until call_summary_service has stored the ai_summary for this call."""
    waited = 0
    while True:
        summary = await _in_thread(_fetch_call_summary_text_deepak, call_sid)
        if summary or waited >= SFDC_SUMMARY_WAIT_MAX_SECONDS_DEEPAK:
            return summary
        await asyncio.sleep(SFDC_SUMMARY_POLL_SECONDS_DEEPAK)
        waited += SFDC_SUMMARY_POLL_SECONDS_DEEPAK


async def classify_sfdc_ticket_need_from_summary_deepak(
    call_sid: str, summary_text: str
) -> Dict[str, Any]:
    """
    Ask the AI which Salesforce tickets this follow-up call needs, judged
    only from the call summary. Each ticket type is decided independently,
    so one call can need more than one ticket.

    Returns {"ok": bool, "<ticket_type>": {"required": bool, "details": str}, ...}.
    On any AI failure ok=False and no ticket is created.
    """
    if not OPENAI_API_KEY or AsyncOpenAI is None:
        return {"ok": False, "error": "OpenAI is not configured"}

    prompt = f"""
You review the summary of a CorelDRAW customer follow-up call and decide which
Salesforce support tickets must be created. Decide each ticket independently.
Judge by meaning; the call may have been in Hindi, English or Hinglish.

Tickets:
- technical_support: the customer reported a problem with CorelDRAW (crash,
  closing, freezing, not opening, installation, activation, any feature not
  working), said they need help using the product, or asked for the
  technical support team.
- callback_request: the customer could not talk now and asked to be called
  back later (later today, tomorrow, a specific day or time). A callback the
  agent promised for a technical problem is technical_support, NOT
  callback_request.
- not_decision_maker: the person said they are not the right / concerned /
  decision-making person for this matter, or referred to someone else.
- certificate_not_received: the customer said they have NOT received their
  CorelDRAW license certificate.

Rules:
- Be strict. A ticket is required only when the summary clearly says the
  customer expressed that need. Default to false.
- If the call was cut, disconnected, silent, very short, or had no real
  conversation, every ticket is false.
- Generic acknowledgements by the agent ("noted", "sure", "okay") are not a
  customer request.
- Do not invent details. "details" must only use facts present in the summary
  (issue described, preferred callback time, referred person's name / phone /
  designation). Use "" when a ticket is not required.

Return ONLY valid JSON in exactly this shape:
{{
  "technical_support": {{"required": false, "details": ""}},
  "callback_request": {{"required": false, "details": ""}},
  "not_decision_maker": {{"required": false, "details": ""}},
  "certificate_not_received": {{"required": false, "details": ""}}
}}

Call summary:
{summary_text}
""".strip()

    try:
        client = AsyncOpenAI(api_key=OPENAI_API_KEY)
        resp = await client.chat.completions.create(
            model=FOLLOWUP_MODEL,
            messages=[
                {
                    "role": "system",
                    "content": "You decide which CRM support tickets a call needs. Return strict JSON only.",
                },
                {"role": "user", "content": prompt},
            ],
            temperature=0.0,
            max_tokens=400,
            response_format={"type": "json_object"},
            timeout=30,
        )
        content = (resp.choices[0].message.content or "").strip()
        data = _safe_json(content)
        if not isinstance(data, dict):
            return {"ok": False, "error": f"AI returned invalid JSON: {content[:300]}"}
    except Exception as exc:
        return {"ok": False, "error": f"AI classification failed: {exc}"}

    verdict: Dict[str, Any] = {"ok": True, "raw": data}
    for ticket_type in SFDC_TICKET_TYPES_DEEPAK:
        item = data.get(ticket_type)
        item = item if isinstance(item, dict) else {}
        verdict[ticket_type] = {
            "required": item.get("required") is True,
            "details": str(item.get("details") or "").strip()[:1500],
        }
    return verdict


def _send_sfdc_task_deepak(
    call_sid: str, ticket_type: str, payload: Optional[Dict[str, Any]]
) -> None:
    """Create the Salesforce task and log the attempt to sfdc_task_create."""
    if not payload:
        return

    phone = payload.get("phone") or ""
    payload_json = json.dumps(payload, ensure_ascii=False)

    try:
        result = create_salesforce_task(payload)
        insert_sfdc_task_create_log(
            call_sid=call_sid,
            phone=phone,
            request_payload_json=payload_json,
            success=result["success"],
            response_status_code=result.get("response_status_code"),
            response_body=result.get("response_body"),
            error_message=result.get("error_message"),
        )
        print(f"[FOLLOWUP][deepak] SFDC {ticket_type} task logged for {call_sid}")
    except Exception as exc:
        print(f"[FOLLOWUP][deepak] SFDC {ticket_type} task creation failed:", exc)
        try:
            insert_sfdc_task_create_log(
                call_sid=call_sid,
                phone=phone,
                request_payload_json=payload_json,
                success=False,
                error_message=str(exc),
            )
        except Exception as log_exc:
            print(f"[FOLLOWUP][deepak] Failed to log SFDC {ticket_type} failure:", log_exc)


def _ticket_required_deepak(
    call_sid: str, verdict: Dict[str, Any], ticket_type: str
) -> Optional[Dict[str, Any]]:
    """Return the AI decision for ticket_type if a new task must be created."""
    decision = (verdict or {}).get(ticket_type) or {}
    if not decision.get("required"):
        return None
    if sfdc_task_create_log_exists_for_type(call_sid, ticket_type):
        print(f"[FOLLOWUP][deepak] SFDC {ticket_type} task already logged for {call_sid}")
        return None
    return decision


def _summary_request_row_deepak(
    ticket_type: str, details: str, summary_text: str, preferred_note: str = ""
) -> Dict[str, Any]:
    """Request row in the shape the existing _build_*_sfdc_payload builders expect."""
    return {
        "request_type": ticket_type,
        "request_details": details,
        "source_question_key": "",
        "source_answer": f"Call summary: {summary_text}" if summary_text else "",
        "preferred_callback_note": preferred_note,
    }


def _create_sfdc_task_for_technical_callback_deepak(
    ctx: Dict[str, Any], call_sid: str, verdict: Dict[str, Any], summary_text: str
) -> None:
    decision = _ticket_required_deepak(call_sid, verdict, "technical_support")
    if not decision:
        return
    row = _summary_request_row_deepak(
        "technical_support",
        decision.get("details") or "Customer needs technical support.",
        summary_text,
    )
    payload = _build_technical_callback_sfdc_payload(ctx, call_sid, row)
    _send_sfdc_task_deepak(call_sid, "technical_support", payload)


def _create_sfdc_task_for_callback_request_deepak(
    ctx: Dict[str, Any], call_sid: str, verdict: Dict[str, Any], summary_text: str
) -> None:
    decision = _ticket_required_deepak(call_sid, verdict, "callback_request")
    if not decision:
        return
    details = decision.get("details") or ""
    row = _summary_request_row_deepak(
        "callback_request",
        details or "Customer asked to be called back later.",
        summary_text,
        preferred_note=details,
    )
    payload = _build_callback_request_sfdc_payload(ctx, call_sid, row)
    _send_sfdc_task_deepak(call_sid, "callback_request", payload)


def _create_sfdc_task_for_not_decision_maker_deepak(
    ctx: Dict[str, Any], call_sid: str, verdict: Dict[str, Any], summary_text: str
) -> None:
    decision = _ticket_required_deepak(call_sid, verdict, "not_decision_maker")
    if not decision:
        return
    row = _summary_request_row_deepak(
        "not_decision_maker",
        decision.get("details") or "Customer is not the decision maker / concerned person.",
        summary_text,
    )
    payload = _build_not_decision_maker_sfdc_payload(ctx, call_sid, row)
    _send_sfdc_task_deepak(call_sid, "not_decision_maker", payload)


def _create_sfdc_task_for_certificate_not_received_deepak(
    ctx: Dict[str, Any], call_sid: str, verdict: Dict[str, Any], summary_text: str
) -> None:
    decision = _ticket_required_deepak(call_sid, verdict, "certificate_not_received")
    if not decision:
        return
    reason = " / ".join(
        part for part in (decision.get("details"), f"Call summary: {summary_text}") if part
    )
    payload = _build_certificate_not_received_sfdc_payload(ctx, call_sid, reason)
    _send_sfdc_task_deepak(call_sid, "certificate_not_received", payload)


async def create_followup_sfdc_tasks_from_summary_deepak(
    ctx: Dict[str, Any], call_sid: str
) -> Dict[str, Any]:
    """
    Wait for the call summary, let the AI decide which tickets are needed,
    then create each required Salesforce task. No summary or an AI failure
    means no ticket is created.
    """
    summary_text = await _wait_for_call_summary_deepak(call_sid)
    if not summary_text:
        print(f"[FOLLOWUP][deepak] No call summary for {call_sid}; SFDC tasks skipped")
        return {"ok": False, "error": "Call summary not available"}

    verdict = await classify_sfdc_ticket_need_from_summary_deepak(call_sid, summary_text)
    print(f"[FOLLOWUP][deepak] SFDC ticket verdict for {call_sid}: {verdict}")
    if not verdict.get("ok"):
        return verdict

    # Each of these makes blocking Salesforce HTTP calls: keep them off the loop.
    for create_task in (
        _create_sfdc_task_for_technical_callback_deepak,
        _create_sfdc_task_for_callback_request_deepak,
        _create_sfdc_task_for_not_decision_maker_deepak,
        _create_sfdc_task_for_certificate_not_received_deepak,
    ):
        await _in_thread(create_task, ctx, call_sid, verdict, summary_text)

    return verdict


async def process_followup_call_data(call_sid: str) -> Dict[str, Any]:
    ctx = await _in_thread(fetch_followup_log_by_call_sid, call_sid)
    if not ctx:
        return {"ok": False, "error": "Follow-up context not found for call_sid"}

    call_number_type = int(ctx.get("call_number_type") or 0)
    analysis = await _analyze_followup_call(call_sid, call_number_type)

    # Only accept question_key values that actually belong to this stage's
    # question list. The extraction prompt tells the model to reuse the exact
    # key "as-is", but LLM output isn't guaranteed to comply — an invalid or
    # slightly-off key here would otherwise be stored verbatim and show up
    # under the wrong (or a nonexistent) column in the follow-up report.
    valid_keys = {
        key for key, _ in FOLLOWUP_STAGE_DEFS.get(call_number_type, {}).get("questions", [])
    }

    question_rows: List[Dict[str, Any]] = []
    seen_keys: set = set()
    for item in analysis.get("question_responses", []):
        if not isinstance(item, dict):
            continue
        question_key = (item.get("question_key") or "").strip()
        if question_key not in valid_keys:
            print(
                f"[FOLLOWUP] Dropping question_response with unknown question_key="
                f"{question_key!r} for stage={call_number_type} call_sid={call_sid}"
            )
            continue
        if question_key in seen_keys:
            # Model returned the same question_key twice for this call; keep
            # only the first (highest-confidence, in prompt order) to avoid
            # a later duplicate silently overwriting a correct answer.
            print(
                f"[FOLLOWUP] Duplicate question_key={question_key!r} in one "
                f"extraction for call_sid={call_sid}; keeping first occurrence"
            )
            continue
        seen_keys.add(question_key)
        question_rows.append(
            {
                "question_key": question_key,
                "question_text": (item.get("question_text") or "").strip(),
                "answer_text": (item.get("answer_text") or "").strip(),
                "answer_label": (item.get("answer_label") or "").strip()[:64],
                "asked_flag": 1 if item.get("asked_flag") else 0,
                "answered_flag": 1 if item.get("answered_flag") else 0,
                "confidence": float(item.get("confidence") or 0.0),
            }
        )

    request_rows: List[Dict[str, Any]] = []
    for item in analysis.get("requests", []):
        if not isinstance(item, dict):
            continue
        if not item.get("requested_flag"):
            continue
        req_type = _REQUEST_TYPE_MAP.get((item.get("request_type") or "").strip())
        if not req_type:
            continue
        request_rows.append(
            {
                "request_type": req_type,
                "request_details": (item.get("request_details") or "").strip(),
                "source_question_key": (item.get("source_question_key") or "").strip(),
                "source_answer": (item.get("source_answer") or "").strip(),
                "preferred_callback_note": (
                    item.get("preferred_callback_note") or ""
                ).strip(),
            }
        )

    saved_question_count = await _in_thread(
        insert_followup_question_responses, ctx, call_sid, question_rows
    )
    saved_request_count = await _in_thread(
        insert_followup_action_requests, ctx, call_sid, request_rows
    )

    # DeepSeek is the authoritative gate for whether a Salesforce ticket
    # gets created: "facing a challenge / needs help", "call me next day",
    # and "needs help from the technical team" all get a ticket; anything
    # else does not, even if the older heuristic phrase-matching below would
    # have said yes (that matching was too broad — e.g. it treated generic
    # AI acknowledgements like "noted"/"understood" as callback confirmation).
    # Heuristics remain the fallback signal only when DeepSeek itself is
    # unavailable (no API key configured, or the call fails), so an outage
    # doesn't silently stop ticket creation altogether.
    #
    # Replaced by create_followup_sfdc_tasks_from_summary_deepak (below), which
    # decides from the AI call summary instead of the transcript/keywords.
    # try:
    #     ticket_messages = (
    #         await _in_thread(fetch_messages_for_call_sid, call_sid) if DB_ENABLED else []
    #     )
    #     ticket_transcript = _build_followup_transcript(ticket_messages)
    #     ticket_verdict = await classify_ticket_need_with_deepseek(
    #         call_sid, ticket_transcript
    #     )
    #     print(f"[FOLLOWUP] DeepSeek ticket verdict for {call_sid}: {ticket_verdict}")
    # except Exception as e:
    #     print(f"[FOLLOWUP] DeepSeek ticket classification errored for {call_sid}: {e}")
    #     ticket_verdict = None
    #
    # await _in_thread(
    #     _create_sfdc_task_for_technical_callback, ctx, call_sid, request_rows, ticket_verdict
    # )
    # await _in_thread(
    #     _create_sfdc_task_for_callback_request, ctx, call_sid, request_rows, ticket_verdict
    # )
    # await _in_thread(
    #     _create_sfdc_task_for_not_decision_maker, ctx, call_sid, request_rows, ticket_verdict
    # )
    # await _in_thread(
    #     _create_sfdc_task_for_certificate_not_received, ctx, call_sid, ticket_verdict
    # )

    try:
        await create_followup_sfdc_tasks_from_summary_deepak(ctx, call_sid)
    except Exception as e:
        print(f"[FOLLOWUP][deepak] SFDC task creation errored for {call_sid}: {e}")

    print(
        f"[FOLLOWUP] Saved follow-up data for {call_sid}: "
        f"questions={saved_question_count}, requests={saved_request_count}"
    )
    return {
        "ok": True,
        "question_response_count": len(question_rows),
        "request_count": len(request_rows),
    }


def schedule_followup_call_data_processing(call_sid: str) -> None:
    async def _runner() -> None:
        try:
            # Wait for transcript to stabilize in DB.
            # Messages are written asynchronously during the call; the last few
            # messages may still be flushing when the WebSocket closes.
            # We poll until no new messages arrive for 5 consecutive seconds,
            # with a maximum wait of 60 seconds.
            prev_count = 0
            stable_rounds = 0
            STABLE_REQUIRED = 2   # need 2 consecutive stable checks (= 10s of no change)
            MAX_ROUNDS = 12       # max 60 seconds total wait

            for _ in range(MAX_ROUNDS):
                await asyncio.sleep(5.0)
                try:
                    msgs = await _in_thread(fetch_messages_for_call_sid, call_sid)
                    current_count = len(
                        [m for m in msgs if (m.get("role") or "") in ("human", "ai")]
                    )
                except Exception:
                    current_count = 0

                if current_count > 0 and current_count == prev_count:
                    stable_rounds += 1
                    if stable_rounds >= STABLE_REQUIRED:
                        break
                else:
                    stable_rounds = 0

                prev_count = current_count

            await process_followup_call_data(call_sid)
        except Exception as exc:
            print("[FOLLOWUP] process_followup_call_data error:", exc)

    try:
        asyncio.get_running_loop().create_task(_runner())
    except RuntimeError:
        pass


def handle_followup_exotel_status(call_sid: str, raw_status: str) -> Dict[str, Any]:
    result = finalize_followup_from_exotel_status(call_sid, raw_status)
    if result.get("ok") and result.get("business_success"):
        schedule_followup_call_data_processing(call_sid)
    maybe_send_followup_email(result, call_sid)
    return result


async def handle_followup_exotel_status_async(
    call_sid: str, raw_status: str
) -> Dict[str, Any]:
    """Same as handle_followup_exotel_status, but the database work runs in a
    worker thread so it cannot stall live calls. Scheduling stays on the loop."""
    result = await _in_thread(finalize_followup_from_exotel_status, call_sid, raw_status)
    if result.get("ok") and result.get("business_success"):
        schedule_followup_call_data_processing(call_sid)
    maybe_send_followup_email(result, call_sid)
    return result


# Optional backward-compatible alias
handle_followup_twilio_status = handle_followup_exotel_status


# ──────────────────────────────────────────────────────────────────────────────
# AUTO-REPROCESS: Background task that catches missed Q&A extractions.
#
# Runs every REPROCESS_INTERVAL_MINUTES (default 10 min).
# Finds completed follow-up calls that have human messages in `messages` table
# but NO answered question responses in `user_call_question_responses`.
# Re-runs GPT extraction for those calls automatically.
#
# This is the permanent safety net — no manual reprocess_all.py needed anymore.
# ──────────────────────────────────────────────────────────────────────────────

import os as _os

_REPROCESS_INTERVAL_MINUTES = int(
    _os.getenv("FOLLOWUP_REPROCESS_INTERVAL_MINUTES", "10")
)
_REPROCESS_BATCH_SIZE = int(_os.getenv("FOLLOWUP_REPROCESS_BATCH_SIZE", "5"))
_reprocess_task: Optional[asyncio.Task] = None


def _fetch_calls_needing_reprocess(limit: int = 5) -> List[Dict[str, Any]]:
    """
    Find completed follow-up calls where:
    - call_status = 1 (completed)
    - Human messages exist in messages table
    - No answered question responses exist (or all answer_text are blank)

    Only looks at calls completed in the last 48 hours to avoid reprocessing
    very old calls endlessly.
    """
    if not DB_ENABLED:
        return []

    from services.db_mysql import _get_conn as _get_db_conn

    conn = _get_db_conn()
    if conn is None:
        return []

    try:
        with conn.cursor(dictionary=True) as cur:
            cur.execute(
                """
                SELECT ucl.id, ucl.phone, ucl.call_number_type, ucl.last_call_sid,
                       ucl.completed_at
                FROM user_call_logs ucl
                WHERE ucl.call_status = 1
                  AND ucl.last_call_sid IS NOT NULL
                  AND ucl.completed_at >= NOW() - INTERVAL 48 HOUR
                  AND EXISTS (
                    SELECT 1 FROM messages m
                    WHERE m.call_sid = ucl.last_call_sid
                      AND m.role = 'human'
                      AND LENGTH(TRIM(m.text)) > 0
                  )
                  AND NOT EXISTS (
                    SELECT 1 FROM user_call_question_responses qr
                    WHERE qr.user_call_log_id = ucl.id
                      AND qr.answered_flag = 1
                      AND LENGTH(TRIM(COALESCE(qr.answer_text, ''))) > 0
                  )
                ORDER BY ucl.completed_at DESC
                LIMIT %s
                """,
                (limit,),
            )
            return cur.fetchall() or []
    except Exception as e:
        print(f"[REPROCESS] Error fetching calls needing reprocess: {e}")
        return []
    finally:
        try:
            conn.close()
        except Exception:
            pass


async def _auto_reprocess_loop() -> None:
    """
    Background loop that periodically finds and reprocesses missed calls.
    """
    print(
        f"[REPROCESS] Auto-reprocess started — checking every "
        f"{_REPROCESS_INTERVAL_MINUTES} minutes, batch size {_REPROCESS_BATCH_SIZE}"
    )

    # Initial delay: wait 2 minutes after startup to let things stabilize
    await asyncio.sleep(120)

    while True:
        try:
            rows = _fetch_calls_needing_reprocess(limit=_REPROCESS_BATCH_SIZE)

            if rows:
                print(
                    f"[REPROCESS] Found {len(rows)} call(s) with missing Q&A — processing..."
                )

                for row in rows:
                    sid = row.get("last_call_sid") or ""
                    phone = row.get("phone") or ""
                    stage = row.get("call_number_type") or 0

                    if not sid:
                        continue

                    try:
                        result = await process_followup_call_data(sid)
                        if result.get("ok"):
                            q_count = result.get("question_response_count", 0)
                            print(
                                f"[REPROCESS] OK: {sid} stage={stage} phone={phone} → {q_count} Q saved"
                            )
                        else:
                            print(
                                f"[REPROCESS] Skip: {sid} → {result.get('error', '')}"
                            )
                    except Exception as exc:
                        print(f"[REPROCESS] Error processing {sid}: {exc}")

                    # Small delay between calls to avoid hammering OpenAI
                    await asyncio.sleep(3.0)

            # Sleep until next check
            await asyncio.sleep(_REPROCESS_INTERVAL_MINUTES * 60)

        except asyncio.CancelledError:
            print("[REPROCESS] Auto-reprocess cancelled")
            return
        except Exception as exc:
            print(f"[REPROCESS] Unexpected error: {exc}")
            await asyncio.sleep(60)


async def start_auto_reprocess() -> None:
    global _reprocess_task
    if _reprocess_task and not _reprocess_task.done():
        return
    _reprocess_task = asyncio.create_task(_auto_reprocess_loop())


async def stop_auto_reprocess() -> None:
    global _reprocess_task
    if _reprocess_task and not _reprocess_task.done():
        _reprocess_task.cancel()
        try:
            await _reprocess_task
        except asyncio.CancelledError:
            pass
    _reprocess_task = None
