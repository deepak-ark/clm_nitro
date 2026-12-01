import os
from dotenv import load_dotenv
from typing import Optional


load_dotenv()


# ------------------------------------------------------------------
# Secure Key Decryption
# Keys are stored AES-encrypted in .env (OPENAI_API_KEY_ENC).
# ENCRYPTION_KEY is needed to decrypt them at runtime.
# Use key_encrypt_util.py to encrypt new keys.
# ------------------------------------------------------------------


def _decrypt_key(env_var_enc: str, fallback_env_var: str = "") -> str:
    """
    Decrypt an AES-encrypted value from environment.
    Falls back to plain-text env var for backward compatibility.
    """
    encrypted = (os.getenv(env_var_enc, "") or "").strip()
    enc_key = (os.getenv("ENCRYPTION_KEY", "") or "").strip()

    if encrypted and enc_key:
        try:
            from cryptography.fernet import Fernet

            f = Fernet(enc_key.encode("utf-8"))
            return f.decrypt(encrypted.encode("utf-8")).decode("utf-8")
        except Exception as e:
            print(f"[CONFIG] WARNING: Failed to decrypt {env_var_enc}: {e}")
            # Fall through to fallback

    # Backward compatibility: if no encrypted value, try plain env var
    if fallback_env_var:
        return (os.getenv(fallback_env_var, "") or "").strip()
    return ""


def _rev(s: Optional[str]) -> str:
    """Legacy reverse function - kept for Twilio keys backward compatibility."""
    return (s or "")[::-1]


# TWILIO_ACCOUNT_SID = "AC7af27b25394b214df3195d5d5fffb249"
# TWILIO_AUTH_TOKEN = "c79fb7ab55b5922a9a5d24b39a73fb8c"
# TWILIO_PHONE_NUMBER = "+13312544621"
# OPENAI_API_KEY = os.getenv("OPENAI_API_KEY", "")
TWILIO_ACCOUNT_SID = _rev(os.getenv("TWILIO_ACCOUNT_SID"))
TWILIO_AUTH_TOKEN = _rev(os.getenv("TWILIO_AUTH_TOKEN"))
TWILIO_PHONE_NUMBER = _rev(os.getenv("TWILIO_PHONE_NUMBER"))


# OpenAI API Key � decrypted from AES-encrypted value
# OPENAI_API_KEY = _decrypt_key("OPENAI_API_KEY_ENC")
OPENAI_API_KEY = _rev(os.getenv("OPENAI_API_KEY"))

# OPENAI_API_KEY rule:
# - In .env: store the key WITHOUT "sk-proj-" prefix, but reversed.
# - Here: reverse it back and then prepend "sk-proj-".
# _openai_raw = _rev(os.getenv("OPENAI_API_KEY"))
# if _openai_raw.startswith("sk-proj-"):
#    # If you accidentally included the prefix in .env, keep it valid.
#    OPENAI_API_KEY = _openai_raw
# else:
#    OPENAI_API_KEY = "sk-proj-" + _openai_raw

NGROK_URL = os.getenv("NGROK_URL", "")
MONGODB_URI = os.getenv("MONGODB_URI", "")

# MySQL settings
MYSQL_HOST = os.getenv("MYSQL_HOST", "127.0.0.1")
MYSQL_PORT = int(os.getenv("MYSQL_PORT", "3306"))
MYSQL_USER = os.getenv("MYSQL_USER", "")
MYSQL_PASSWORD = os.getenv("MYSQL_PASSWORD", "")
MYSQL_DB = os.getenv("MYSQL_DB", "")

SESSION_SECRET = os.getenv("SESSION_SECRET", "change-this-dev-secret")
PORT = int(os.getenv("PORT", "5000"))
ADMIN_USERNAME = os.getenv("ADMIN_USERNAME", "admin")
ADMIN_PASSWORD = os.getenv("ADMIN_PASSWORD", "")  # set in .env for bootstrap
SF_API_KEY = os.getenv("SF_API_KEY", "").strip().strip('"')


# Queue calling
QUEUE_MAX_ATTEMPTS = int(os.getenv("QUEUE_MAX_ATTEMPTS", "3"))

# Office hours end (IST, "HH:MM"). No calls at/after this time; retries that
# would land later roll to the next business day 09:30 IST.
OFFICE_HOURS_END_IST = os.getenv("OFFICE_HOURS_END_IST", "18:00").strip()
try:
    OFFICE_END_HOUR_IST, OFFICE_END_MINUTE_IST = (
        int(x) for x in OFFICE_HOURS_END_IST.split(":")
    )
    if not (0 <= OFFICE_END_HOUR_IST <= 23 and 0 <= OFFICE_END_MINUTE_IST <= 59):
        raise ValueError
except ValueError:
    print(f"[CONFIG] Invalid OFFICE_HOURS_END_IST={OFFICE_HOURS_END_IST!r}, using 18:00")
    OFFICE_HOURS_END_IST, OFFICE_END_HOUR_IST, OFFICE_END_MINUTE_IST = "18:00", 18, 0
# Optional protection for cron tick endpoint
CRON_TOKEN = os.getenv("CRON_TOKEN", "")
OPENAI_REALTIME_VOICE = os.getenv("OPENAI_REALTIME_VOICE", "alloy")
OPENAI_TRANSCRIPTION_MODEL = os.getenv(
    "OPENAI_TRANSCRIPTION_MODEL", "gpt-transcribe"
).strip()
ENGLISH_ACCENT_HINT = os.getenv("ENGLISH_ACCENT_HINT", "Indian English")
TTS_PROVIDER = os.getenv("TTS_PROVIDER", "openai").strip().lower()
CARTESIA_API_KEY = os.getenv("CARTESIA_API_KEY", "")
CARTESIA_MODEL_ID = os.getenv("CARTESIA_MODEL_ID", "sonic-3")
CARTESIA_VOICE_ID = os.getenv("CARTESIA_VOICE_ID", "")
CARTESIA_LANGUAGE = os.getenv("CARTESIA_LANGUAGE", "en")
CARTESIA_VERSION = os.getenv("CARTESIA_VERSION", "2025-04-16")
CARTESIA_SAMPLE_RATE = int(os.getenv("CARTESIA_SAMPLE_RATE", "8000"))
CARTESIA_SPEED = os.getenv("CARTESIA_SPEED", "normal")
# Sonic-3 prosody (generation_config). Emotion is guidance, not strict control;
# "content" reads as calm and warm. Empty string = don't send an emotion.
CARTESIA_EMOTION = os.getenv("CARTESIA_EMOTION", "content").strip()
# Vary speed/emotion per utterance (questions, acknowledgements, apologies,
# closings) instead of one flat delivery for the whole call. 0 = flat.
CARTESIA_VARY_PROSODY = os.getenv("CARTESIA_VARY_PROSODY", "1").strip() == "1"
# Send each complete sentence of the model's reply to Cartesia as soon as it is
# written, instead of waiting for the whole reply. Cuts the silence before the
# bot starts speaking. 0 = old behaviour (one request after the full reply).
CARTESIA_STREAM_SENTENCES = os.getenv("CARTESIA_STREAM_SENTENCES", "1").strip() == "1"
SILENCE_THRESHOLD = float(os.getenv("SILENCE_THRESHOLD", "15.0"))

# DeepSeek (call-outcome / meaningful-conversation validation)
DEEPSEEK_API_KEY = os.getenv("DEEPSEEK_API_KEY", "").strip()
DEEPSEEK_API_BASE = os.getenv("DEEPSEEK_API_BASE", "https://api.deepseek.com").strip()
DEEPSEEK_MODEL = os.getenv("DEEPSEEK_MODEL", "deepseek-chat").strip()

# OpenAI VAD Settings
# OPENAI_VAD_THRESHOLD = float(os.getenv("OPENAI_VAD_THRESHOLD", "0.8"))
# OPENAI_VAD_SILENCE_MS = int(os.getenv("OPENAI_VAD_SILENCE_MS", "900"))
OPENAI_VAD_THRESHOLD = float(os.getenv("OPENAI_VAD_THRESHOLD", "0.5"))
# Silence needed before the caller's turn is considered finished. Slow or
# hesitant speakers pause mid-sentence; below ~1s they get cut off.
OPENAI_VAD_SILENCE_MS = int(os.getenv("OPENAI_VAD_SILENCE_MS", "1100"))
OPENAI_VAD_PREFIX_PADDING_MS = int(os.getenv("OPENAI_VAD_PREFIX_PADDING_MS", "500"))

# How OpenAI decides the caller has finished speaking. This follows the working
# D:\\realtime project:
#   semantic_vad  OpenAI judges whether the caller finished a THOUGHT: a complete
#                 "Yes." ends the turn at once, an unfinished sentence ("I am working
#                 myself,") is waited for. No fixed pause, so fast answers are faster
#                 and slow speakers are not cut in two.
#   server_vad    the old fixed pause (OPENAI_VAD_SILENCE_MS).
# If OpenAI rejects semantic_vad the call falls back to server_vad by itself.
OPENAI_TURN_DETECTION = (
    os.getenv("OPENAI_TURN_DETECTION", "semantic_vad").strip().lower()
)
# semantic_vad eagerness for follow-up survey calls: low | medium | high | auto.
# "high" ends the turn as soon as the answer sounds complete (survey answers are short).
OPENAI_SEMANTIC_EAGERNESS = (
    os.getenv("OPENAI_SEMANTIC_EAGERNESS", "high").strip().lower()
)
# Ordinary (non-survey) calls: let OpenAI start the reply by itself the moment the
# caller's turn ends, in parallel with transcription, instead of waiting for the
# transcript first (saves 0.4-1.4s per turn). This is how D:\\realtime works.
# Survey calls always stay transcript-driven: their question order must stay exact.
OPENAI_AUTO_RESPONSE = os.getenv("OPENAI_AUTO_RESPONSE", "1").strip() == "1"
# semantic_vad needs to HEAR silence to decide a turn is over, so the audio stream must
# be continuous: frames the noise gate rejects are sent as silence, not dropped.
CONTINUOUS_AUDIO = OPENAI_TURN_DETECTION == "semantic_vad"

# OpenAI Realtime server-side input noise reduction (audio.input.noise_reduction),
# applied BEFORE transcription/VAD — unlike our client-side RMS gate (which only
# blocks noise-only packets), this cleans noise mixed into real speech, which is
# what causes Whisper to output garbled/random words for something the caller
# actually said. "far_field" is OpenAI's telephony/speakerphone-distance preset
# (vs "near_field" for a close headset mic). Set to "" to disable if it ever
# causes a session.update error for your account/model.
OPENAI_NOISE_REDUCTION_TYPE = os.getenv(
    "OPENAI_NOISE_REDUCTION_TYPE", "far_field"
).strip()

# Call recording (Twilio -> download after summary)
ENABLE_CALL_RECORDING = os.getenv("ENABLE_CALL_RECORDING", "1").strip() == "1"
RECORDINGS_DIR = os.getenv("RECORDINGS_DIR", "recordings").strip()
RECORDING_FORMAT = os.getenv("RECORDING_FORMAT", "mp3").strip().lower()  # mp3 or wav
RECORDING_MAX_RETRIES = int(os.getenv("RECORDING_MAX_RETRIES", "12"))
RECORDING_RETRY_DELAY = int(os.getenv("RECORDING_RETRY_DELAY", "3"))

SF_API_KEY = os.getenv("SF_API_KEY", "").strip().strip('"')

# Call recording (Twilio -> download after summary)
ENABLE_CALL_RECORDING = os.getenv("ENABLE_CALL_RECORDING", "1").strip() == "1"
RECORDINGS_DIR = os.getenv("RECORDINGS_DIR", "recordings").strip()
RECORDING_FORMAT = os.getenv("RECORDING_FORMAT", "mp3").strip().lower()  # mp3 or wav
RECORDING_MAX_RETRIES = int(os.getenv("RECORDING_MAX_RETRIES", "12"))
RECORDING_RETRY_DELAY = int(os.getenv("RECORDING_RETRY_DELAY", "3"))
# Noise gate: packets with RMS energy below this are treated as background
# noise (fan/AC/traffic hum) and never forwarded to OpenAI's VAD. This was
# previously defaulted to 0 (disabled), which let all background noise
# through and caused false speech-detection interruptions/disconnects.
ULAW_RMS_GATE = int(os.getenv("ULAW_RMS_GATE", "250"))

# While the AI is speaking, caller sound must last this long before it counts
# as an interruption. Shorter bursts (horn, door, TV, a cough) are ignored so
# background noise no longer cuts the agent off mid-sentence. 0 = interrupt
# immediately (old behaviour).
BARGE_IN_CONFIRM_MS = max(0, int(os.getenv("BARGE_IN_CONFIRM_MS", "500")))

# Callers often say "Hello?" when the agent is slow to answer, and the agent's
# reply then starts at the same moment. For this long after a reply starts
# playing, caller sound must keep going until the window ends before it counts
# as an interruption, so a short "Hello?" no longer chops the reply mid-word.
AI_BARGE_IN_GRACE_MS = max(0, int(os.getenv("AI_BARGE_IN_GRACE_MS", "1500")))

# If the caller interrupts while the agent is still generating a question, or
# with at least this much of it unplayed, the question is treated as not heard
# and is asked again instead of being marked as answered.
QUESTION_CUTOFF_UNPLAYED_MS = max(
    0, int(os.getenv("QUESTION_CUTOFF_UNPLAYED_MS", "1200"))
)

# A live caller may be saying "hello" while a transient stream/VAD gap keeps
# the application from receiving a usable transcript. Give the caller more
# than one audible recovery opportunity before closing the media stream.
SILENCE_PRESENCE_MAX_ATTEMPTS = max(
    1, int(os.getenv("SILENCE_PRESENCE_MAX_ATTEMPTS", "2"))
)
SILENCE_PRESENCE_WAIT_SECONDS = max(
    5.0, float(os.getenv("SILENCE_PRESENCE_WAIT_SECONDS", "12"))
)
# Hysteresis around the RMS gate so a single noisy packet can't trigger a
# false "speech started" (barge-in) and so a real utterance isn't clipped by
# a brief mid-word dip below the gate.
# - Audio must stay above ULAW_RMS_GATE for this long before we start
#   forwarding it (rejects short random bursts: door slam, cough, click).
# 80ms still rejects clicks/coughs but no longer swallows very short answers
# ("No", "Yes") from soft-spoken callers.
NOISE_GATE_ATTACK_MS = int(os.getenv("NOISE_GATE_ATTACK_MS", "80"))
# A quiet gap shorter than this inside a possible word does not restart the
# attack timer (speech dips between syllables).
NOISE_GATE_GRACE_MS = int(os.getenv("NOISE_GATE_GRACE_MS", "120"))
# Quiet audio just before speech is kept and sent with it, so a soft first
# sound is not clipped.
NOISE_GATE_PREROLL_MS = int(os.getenv("NOISE_GATE_PREROLL_MS", "160"))
# Adaptive threshold. A fixed volume cutoff cannot suit every phone line: a quiet
# caller on a clean line can sit entirely under it, so the bot never hears them
# (while the recording clearly has their voice). The gate now learns each call's
# background level from the audio it rejects and, on a clean line, lowers its
# cutoff to  noise_floor*3 + 40  (never below NOISE_GATE_MIN_RMS and never above
# ULAW_RMS_GATE / ULAW_RMS_GATE_DURING_AI). Noisy lines keep the configured level.
NOISE_GATE_ADAPTIVE = os.getenv("NOISE_GATE_ADAPTIVE", "1").strip() == "1"
NOISE_GATE_MIN_RMS = int(os.getenv("NOISE_GATE_MIN_RMS", "90"))
# - Once forwarding, audio must stay below ULAW_RMS_GATE for this long
#   before we stop (avoids cutting off real speech during brief pauses).
#   IMPORTANT: this must stay >= OPENAI_VAD_SILENCE_MS + a safety margin.
#   OpenAI's server-side VAD can only measure elapsed silence from audio it
#   is still receiving — if our gate closes (stops forwarding entirely)
#   before OpenAI has seen enough trailing silence to conclude the turn is
#   over, the model doesn't get to fire "speech_stopped" and the bot's
#   response is delayed until the next speech burst reopens the gate. The
#   media_stream_routes.py gate logic clamps to this floor at runtime too,
#   so a stale/mismatched .env value can't silently reintroduce the delay.
NOISE_GATE_RELEASE_MS = max(
    int(os.getenv("NOISE_GATE_RELEASE_MS", "300")),
    OPENAI_VAD_SILENCE_MS + 200,
)
# - While the AI is actively speaking, require a higher energy level before
#   treating incoming audio as a real user interruption. This reduces false
#   barge-ins caused by the AI's own voice echoing back on noisy phone lines.
# 1.5x (was 2x): a 2x bar also blocked quiet callers answering just as the bot
# finished speaking. Echo of the bot's own voice is still caught by the text
# echo filter and the barge-in confirmation window.
ULAW_RMS_GATE_DURING_AI = int(
    os.getenv(
        "ULAW_RMS_GATE_DURING_AI",
        str(int(ULAW_RMS_GATE * 1.5) if ULAW_RMS_GATE else 375),
    )
)

# Callers often answer "Am I speaking with X?" while the bot is still saying
# its last words, and that answer used to be thrown away (the bot then waited
# and asked again). Caller audio from the last INTRO_ANSWER_WINDOW_MS of the
# greeting is now held and handed to the model the moment the greeting ends, so
# it cannot cut the greeting off yet is not lost. 0 = old behaviour (discard).
INTRO_ANSWER_WINDOW_MS = max(0, int(os.getenv("INTRO_ANSWER_WINDOW_MS", "3500")))

# Say a short acknowledgement ("Okay.", "Got it.", "Yes, I'm here.") the moment the
# caller's answer is recognised, while the model is still writing the rest of the
# reply. The pause before the bot's first sound drops by roughly the model's
# thinking time (~0.4-0.5s). 0 = wait for the full reply as before.
QUICK_ACK_ENABLED = os.getenv("QUICK_ACK_ENABLED", "1").strip() == "1"

# Survey calls: when the caller gives a short, clear answer ("Yes.", "No, not yet."),
# speak "<acknowledgement> <next question>" straight through the voice service
# instead of waiting for the model to write the next question (about 1s). Longer,
# unusual, problem-reporting or "I don't know" answers still go through the model so
# it can respond to what was actually said. 0 = always use the model.
SCRIPTED_FAST_PATH = os.getenv("SCRIPTED_FAST_PATH", "1").strip() == "1"

# Slow speakers pause mid-sentence. When what was heard looks unfinished (ends
# in "and"/"my"/a comma, or is one or two odd words), wait this long for the
# rest, join the pieces and answer once. Callers who keep pausing get a longer
# wait automatically (x1.5, x2). Complete answers ("Yes.", "Two designers.")
# are never delayed. 0 = answer every fragment immediately.
TURN_MERGE_WAIT_MS = max(0, int(os.getenv("TURN_MERGE_WAIT_MS", "900")))

# Salesforce (task creation)
SALESFORCE_TOKEN_URL = os.getenv(
    "SALESFORCE_TOKEN_URL", "https://test.salesforce.com/services/oauth2/token"
)
SALESFORCE_CLIENT_ID = os.getenv("SALESFORCE_CLIENT_ID", "")
SALESFORCE_CLIENT_SECRET = os.getenv("SALESFORCE_CLIENT_SECRET", "")
SALESFORCE_USERNAME = os.getenv("SALESFORCE_USERNAME", "")
SALESFORCE_PASSWORD = os.getenv("SALESFORCE_PASSWORD", "")
SALESFORCE_TASK_API_URL = os.getenv(
    "SALESFORCE_TASK_API_URL",
    "https://arkinfo--pcopy1.sandbox.my.salesforce.com/services/apexrest/api/aiTaskCreation",
)
# Default payload fields (override via .env if needed)
SALESFORCE_DEFAULT_COMPANY_ID = os.getenv("SALESFORCE_DEFAULT_COMPANY_ID", "COMP-100")
SALESFORCE_DEFAULT_COMPANY_NAME = os.getenv("SALESFORCE_DEFAULT_COMPANY_NAME", "Corel")
SALESFORCE_DEFAULT_TECH_TEAM_ID = os.getenv("SALESFORCE_DEFAULT_TECH_TEAM_ID", "TECH-5")
SALESFORCE_DEFAULT_TYPE = os.getenv(
    "SALESFORCE_DEFAULT_TYPE", "Remote-access / Connect-Requests"
)
SALESFORCE_DEFAULT_TARGET_TYPE = os.getenv(
    "SALESFORCE_DEFAULT_TARGET_TYPE", "department / person"
)

# Exotel outbound calling configuration
EXOTEL_ACCOUNT_SID = os.getenv("EXOTEL_ACCOUNT_SID", "")
EXOTEL_API_KEY = os.getenv("EXOTEL_API_KEY", "")
EXOTEL_API_TOKEN = os.getenv("EXOTEL_API_TOKEN", "")
EXOTEL_CALLER_ID = os.getenv("EXOTEL_CALLER_ID", "")
EXOTEL_APP_ID = os.getenv("EXOTEL_APP_ID", "")

# Only for POST /api/custom-call
EXOTEL_CUSTOM_CALLER_ID = os.getenv("EXOTEL_CUSTOM_CALLER_ID", "").strip()
EXOTEL_CUSTOM_APP_ID = os.getenv("EXOTEL_CUSTOM_APP_ID", "").strip()

EXOTEL_SUBDOMAIN = os.getenv("EXOTEL_SUBDOMAIN", "api.exotel.com")
PUBLIC_BASE_URL = os.getenv("PUBLIC_BASE_URL", "").strip()

EXOTEL_TEST_MODE = os.getenv("EXOTEL_TEST_MODE", "0").strip() == "1"
EXOTEL_TEST_NUMBERS = [
    num.strip()
    for num in os.getenv("EXOTEL_TEST_NUMBERS", "").split(",")
    if num.strip()
]

print("[CONFIG] TTS_PROVIDER =", TTS_PROVIDER)


# -- Daily follow-up report email ----------------------------------------------
REPORT_EMAIL_ENABLED = os.getenv("REPORT_EMAIL_ENABLED", "1").strip() == "1"
REPORT_EMAIL_SMTP_HOST = os.getenv("REPORT_EMAIL_SMTP_HOST", "smtp.gmail.com").strip()
REPORT_EMAIL_SMTP_PORT = int(os.getenv("REPORT_EMAIL_SMTP_PORT", "587"))
REPORT_EMAIL_USE_TLS = os.getenv("REPORT_EMAIL_USE_TLS", "1").strip() == "1"
REPORT_EMAIL_USERNAME = os.getenv("REPORT_EMAIL_USERNAME", "").strip()
REPORT_EMAIL_PASSWORD = os.getenv("REPORT_EMAIL_PASSWORD", "").strip()
REPORT_EMAIL_FROM = os.getenv("REPORT_EMAIL_FROM", "").strip()

_sg_key_raw = _decrypt_key(
    "REPORT_EMAIL_SENDGRID_API_KEY_ENC", "REPORT_EMAIL_SENDGRID_API_KEY"
)

REPORT_EMAIL_SENDGRID_API_KEY = "SG." + _sg_key_raw[::-1]
REPORT_EMAIL_SENDGRID_FROM_EMAIL = os.getenv(
    "REPORT_EMAIL_SENDGRID_FROM_EMAIL", ""
).strip()

AWS_SES_ACCESS_KEY_ID = os.getenv("AWS_SES_ACCESS_KEY_ID", "").strip()
AWS_SES_SECRET_ACCESS_KEY = _decrypt_key(
    "AWS_SES_SECRET_ACCESS_KEY_ENC", "AWS_SES_SECRET_ACCESS_KEY"
)
AWS_SES_REGION = os.getenv("AWS_SES_REGION", "").strip()
AWS_SES_FROM_EMAIL = os.getenv("AWS_SES_FROM_EMAIL", "").strip()
# Comma-separated list of recipient emails
REPORT_EMAIL_TO = [
    e.strip() for e in os.getenv("REPORT_EMAIL_TO", "").split(",") if e.strip()
]
# Comma-separated list of CC recipient emails
REPORT_EMAIL_CC = [
    e.strip() for e in os.getenv("REPORT_EMAIL_CC", "").split(",") if e.strip()
]
# IST hour to send the report (default 8 = 8:00 AM IST, before 9:30 AM calls start)
REPORT_EMAIL_SEND_HOUR_IST = int(os.getenv("REPORT_EMAIL_SEND_HOUR_IST", "8"))
REPORT_EMAIL_SEND_MINUTES_IST = int(os.getenv("REPORT_EMAIL_SEND_MINUTES_IST", "0"))

# Scheduled calls update cron settings (default 06:15 PM IST / 18:15 IST)
SCHEDULE_UPDATE_CRON_ENABLED = os.getenv(
    "SCHEDULE_UPDATE_CRON_ENABLED", "1"
).strip().lower() not in {"0", "false", "no", "off"}
SCHEDULE_UPDATE_CRON_HOUR_IST = int(os.getenv("SCHEDULE_UPDATE_CRON_HOUR_IST", "18"))
SCHEDULE_UPDATE_CRON_MINUTE_IST = int(
    os.getenv("SCHEDULE_UPDATE_CRON_MINUTE_IST", "15")
)
