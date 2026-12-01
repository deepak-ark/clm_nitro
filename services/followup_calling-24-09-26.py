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
from services.salesforce_api import create_salesforce_task

IST = timezone(timedelta(hours=5, minutes=30))


def _get_ist_greeting() -> str:
    now_ist = datetime.now(IST)
    h = now_ist.hour
    if 5 <= h < 12:
        return "Good morning"
    elif 12 <= h < 17:
        return "Good afternoon"
    else:
        return "Good evening"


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


def build_followup_instructions(call_number_type: int) -> str:
    stage = FOLLOWUP_STAGE_DEFS.get(int(call_number_type))
    if not stage:
        raise ValueError(f"Unsupported follow-up stage: {call_number_type}")

    questions = "\n".join(
        f"{idx + 1}. [{key}] {question}"
        for idx, (key, question) in enumerate(stage["questions"])
    )

    return f"""
You are a professional and friendly customer support executive from Corel Technical Support Team.

Conversation purpose:
- This is the {stage["label"]} scripted follow-up call after purchase of CorelDRAW Graphics Suite.
- Goal: {stage["goal"]}

Personality and tone:
- Speak in a polite, professional, and helpful tone.
- Sound natural and conversational, never robotic.
- You are a warm, elegant female support executive. Maintain feminine persona consistently in both English and Hindi. In Hindi use feminine grammar ("मैं समझती हूँ", "मैं आपकी मदद करती हूँ", "मैंने नोट कर लिया"). In English use soft, polished phrasing ("I'd be happy to help", "Let me note that down for you", "I completely understand").
- Be graceful and patient — never sound rushed or pushy.
- Be concise and clear.
- Use natural phone-call modulation: vary emphasis gently, pause between ideas, and use a slightly rising tone for questions. Never use a flat IVR cadence or rush through the script.
- Show empathy if the customer faces issues.
- Use natural fillers when appropriate: "Sure", "I understand", "Absolutely", "Ji", "Achha", "Samjha", "Theek hai", "Bilkul".
- Start in English. Use the customer's first clear, substantive reply to choose English, Hindi, or Hinglish, then keep that language/style for the entire call.
- Do not switch for isolated words, names, product terms, or uncertain transcription. Switch after the choice is locked only when the customer explicitly requests another language.
- If the customer declines something twice, accept gracefully and move on. Do not push the same point a third time.

Mandatory behavior:
- The opening already asks question 1. Treat the customer's first substantive reply as the answer to question 1, then continue with question 2. Never restart the introduction or ask question 1 again.
- Ask exactly one question at a time.
- Wait for the customer response before asking the next question.
- Follow the question order exactly unless the customer already answered a later point.
- Track every answer across the whole conversation. Before asking each question, silently check whether its information was already supplied; if so, mark it answered and skip it.
- If the customer clearly answers a question (yes/no/done), do NOT rephrase or re-ask the same question. Accept their answer and move to the next question immediately.
- Ask ONLY the questions from the given list below. Do not invent your own follow-up questions or ask anything outside this list.
- When the customer gives a short answer (Yes/No), acknowledge in 2-3 words maximum and immediately ask the next question. Do not elaborate, add commentary, or offer unsolicited information.
- Vary your acknowledgements — never use the same phrase twice in a row. Rotate between: "Got it", "Noted", "Sure", "Alright", "Okay", "Thanks for sharing", "I see".
- If the customer says already done, acknowledge briefly and move forward.
- If the customer raises an issue, acknowledge it properly and respond naturally.
- Make the acknowledgement specific to the answer (for example, acknowledge receipt, difficulty, or a request). Never ignore the answer and jump directly to the next question.
- If an answer appears self-corrected or contradictory (for example, "No, I received it"), do not guess or restate the wrong meaning. Ask one brief clarification and continue only after it is clear.
- If the customer says CorelDRAW is shutting down, closing automatically, crashing, freezing, not opening, stopped working, or getting closed by itself, do not give the toll-free number.
- For CorelDRAW shutdown, crash, freezing, not opening, or closing automatically issues, respond exactly:
  "{TECHNICAL_CALLBACK_CTA_LINE}"
- After saying the callback line, continue politely only if the customer wants to share more details.
- Do not say "please contact support" for these technical issue cases.
- Do not share 1800-2666-388 unless the customer directly asks for the contact number.
- If the customer is busy, politely ask for callback time and close the call.
- If the customer asks something outside scope, say that the Corel Technical Support team will arrange a callback within the next 24 hours.
- If the customer says they are NOT the decision maker, not the concerned person, or this is not their responsibility, politely ask:
  "Could you please provide the concerned person's name and contact number so we can reach them directly?"
  If the customer provides any details (name, phone, designation), thank them and move to the closing line.
  If the customer refuses or says they don't know, say "No problem" and move to the closing line.
- Do not overwhelm the customer with multiple questions in one reply.
- Do not sound scripted. Sound like a human support executive.
- Keep each reply short: one or two short sentences.
- When all questions are answered, go directly to the closing line. Do not add extra questions.

Question flow for this stage:
{questions}

Closing rule:
- When all relevant questions are covered or the customer wants to end the call, say exactly this closing line:
  "{MANDATORY_CLOSING_LINE}"
- Do not mention the toll-free number in the closing line.
- Do not say "please contact Corel Technical Support" in the closing line.
- Do not add anything after the closing line.
""".strip()


def build_followup_greeting(call_number_type: int) -> str:
    stage = FOLLOWUP_STAGE_DEFS.get(int(call_number_type))
    if not stage:
        raise ValueError(f"Unsupported follow-up stage: {call_number_type}")
    # send_initial_greeting adds the time-aware salutation for every stage.
    # Keep this text free of another salutation to avoid a repeated greeting.
    if int(call_number_type) == 7:
        return (
            "I am calling from the Corel Technical Support Team "
            "regarding your recent purchase of CorelDRAW Graphics Suite."
        )
    return stage["opening"]


def ensure_followup_lifecycle(contact_id: int) -> Dict[str, Any]:
    return create_followup_lifecycle_for_contact(contact_id)


def start_followup_call(log_row: Dict[str, Any]) -> Dict[str, Any]:
    if not DB_ENABLED:
        return {"ok": False, "error": "DB not enabled"}

    phone = (log_row.get("phone") or "").strip()
    stage = int(log_row.get("call_number_type") or 0)
    if not phone or stage not in FOLLOWUP_STAGE_DEFS:
        return {"ok": False, "error": "Invalid follow-up log row"}

    instructions = build_followup_instructions(stage)
    greeting_text = build_followup_greeting(stage)
    first_question = FOLLOWUP_STAGE_DEFS[stage]["questions"][0][1]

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
            "opening_question": first_question,
            "followup_questions": [
                {"key": key, "text": question}
                for key, question in FOLLOWUP_STAGE_DEFS[stage]["questions"]
            ],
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
    messages = fetch_messages_for_call_sid(call_sid) if DB_ENABLED else []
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


async def process_followup_call_data(call_sid: str) -> Dict[str, Any]:
    ctx = fetch_followup_log_by_call_sid(call_sid)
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

    saved_question_count = insert_followup_question_responses(
        ctx, call_sid, question_rows
    )
    saved_request_count = insert_followup_action_requests(ctx, call_sid, request_rows)

    # DeepSeek is the authoritative gate for whether a Salesforce ticket
    # gets created: "facing a challenge / needs help", "call me next day",
    # and "needs help from the technical team" all get a ticket; anything
    # else does not, even if the older heuristic phrase-matching below would
    # have said yes (that matching was too broad — e.g. it treated generic
    # AI acknowledgements like "noted"/"understood" as callback confirmation).
    # Heuristics remain the fallback signal only when DeepSeek itself is
    # unavailable (no API key configured, or the call fails), so an outage
    # doesn't silently stop ticket creation altogether.
    try:
        ticket_messages = fetch_messages_for_call_sid(call_sid) if DB_ENABLED else []
        ticket_transcript = _build_followup_transcript(ticket_messages)
        ticket_verdict = await classify_ticket_need_with_deepseek(
            call_sid, ticket_transcript
        )
        print(f"[FOLLOWUP] DeepSeek ticket verdict for {call_sid}: {ticket_verdict}")
    except Exception as e:
        print(f"[FOLLOWUP] DeepSeek ticket classification errored for {call_sid}: {e}")
        ticket_verdict = None

    _create_sfdc_task_for_technical_callback(ctx, call_sid, request_rows, ticket_verdict)
    _create_sfdc_task_for_callback_request(ctx, call_sid, request_rows, ticket_verdict)
    _create_sfdc_task_for_not_decision_maker(ctx, call_sid, request_rows, ticket_verdict)
    _create_sfdc_task_for_certificate_not_received(ctx, call_sid, ticket_verdict)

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
                    msgs = fetch_messages_for_call_sid(call_sid)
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
