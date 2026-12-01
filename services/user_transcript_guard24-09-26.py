import re
from typing import List

# Very common acknowledgements / filler (not meaningful turns)
_ACK_WORDS = {
    "ok", "okay", "k", "yes", "yeah", "yep", "sure", "alright", "right",
    "hmm", "uh", "um", "thanks", "thank", "you", "hello", "hi", "bye",
    "then", "go", "ahead", "tell", "me", "please",
}

# Things that indicate a real problem or a real follow-up
_MEANINGFUL_RX = re.compile(
    r"(can't|cannot|unable|error|issue|problem|invalid|wrong|failed|fail|not working|doesn't work|"
    r"login|log in|sign in|password|username|account|activation|license|serial|"
    r"crash|freeze|slow|hang|print|export|install|update|subscription|"
    r"tried|already|still|same|again|didn't work|does not work)",
    re.IGNORECASE,
)

# If we are "during AI audio" we should be MUCH stricter (echo/background hallucinations)
MIN_WORDS_DURING_AI = 8

_FOLLOWUP_NON_ANSWERS = {
    "hello",
    "hi",
    "what",
    "sorry",
    "come again",
    "please repeat",
    "repeat",
    "who is this",
    "hmm",
    "hm",
    "huh",
    "uh",
    "um",
    "oh",
    "boom",
    "noise",
    "background noise",
}

_FOLLOWUP_SHORT_ANSWERS = {
    "yes",
    "yeah",
    "yep",
    "no",
    "nope",
    "sure",
    "right",
    "correct",
    "done",
    "received",
    "good",
    "fine",
    "bad",
    "today",
    "tomorrow",
    "yesterday",
}

_BINARY_FOLLOWUP_KEYS = {
    "license_certificate_received",
    "invoice_received",
    "installed_and_activated",
    "reseller_assistance",
    "installation_or_usage_difficulty",
    "setup_assistance_needed",
    "usage_challenges",
    "actively_using_for_design",
    "attended_whats_new_webinar",
    "aware_of_new_features",
    "training_needed",
    "master_class_invitation_needed",
    "support_needed",
    "current_challenges",
    "meeting_requirements",
    "received_webinar_invites",
    "received_master_class_invites",
    "received_weekly_tips",
    "technical_support_needed",
    "still_decision_maker",
    "receiving_emails",
    "challenges_present",
    "additional_license_needed",
}

_BINARY_ANSWER_RX = re.compile(
    r"\b(yes|yeah|yep|no|nope|correct|right|done|received|not received|"
    r"have|haven't|did|didn't|able|unable|active|using|attended|aware|"
    r"need|don't need|do not need|want|don't want|facing|not facing|"
    r"haan|ha|nahi|nahin|ji)\b",
    re.IGNORECASE,
)

_NUMBER_WORD_RX = re.compile(
    r"\b(zero|one|two|three|four|five|six|seven|eight|nine|ten|"
    r"eleven|twelve|thirteen|fourteen|fifteen|twenty|thirty|forty|fifty)\b",
    re.IGNORECASE,
)


def clean_user_transcript(t: str) -> str:
    t = re.sub(r"\s+", " ", (t or "")).strip()

    # common cut-offs
    t = re.sub(r"\boka\b", "okay", t, flags=re.IGNORECASE)
    t = t.replace(" ,", ",").replace(" .", ".").replace(" !", "!").replace(" ?", "?")
    return t.strip()


def _tokens(t: str) -> List[str]:
    return re.findall(r"[A-Za-z']+", (t or "").lower())


def is_meaningful_user_transcript(t: str, *, during_ai: bool) -> bool:
    """
    True => store as real Human message + mark responded + run flags.
    False => ignore for storage (but you may still count it as 'activity').
    """
    if not t:
        return False
    if t.strip().upper() == "[NO_SPEECH]":
        return False

    words = _tokens(t)
    if not words:
        return False

    # Strong signal: contains a meaningful hint (problem/follow-up words)
    has_hint = bool(_MEANINGFUL_RX.search(t))

    # Drop "ack-only" short phrases
    if len(words) <= 6 and not has_hint and all(w in _ACK_WORDS for w in words):
        return False

    # During AI playback, most short transcripts are echo/hallucination.
    # Only keep if it contains meaningful hint OR is long enough.
    if during_ai:
        if has_hint:
            return True
        return len(words) >= MIN_WORDS_DURING_AI

    # Not during AI: accept if it has hints OR it's a reasonably long user sentence
    if has_hint:
        return True

    # If it's very short and has no hint, ignore (prevents "Go get him." / random 3-5 word strings)
    if len(words) <= 6:
        return False

    return True


def is_meaningful_followup_answer(t: str, question_key: str = "") -> bool:
    """Treat short answers as meaningful while a scripted question is pending."""
    cleaned = re.sub(r"[^a-z0-9\s']+", " ", (t or "").lower())
    cleaned = " ".join(cleaned.split())
    if not cleaned or cleaned == "no speech":
        return False
    if cleaned in _FOLLOWUP_NON_ANSWERS:
        return False

    words = cleaned.split()

    if question_key in _BINARY_FOLLOWUP_KEYS:
        return bool(_BINARY_ANSWER_RX.search(cleaned))

    if question_key == "team_size":
        return bool(re.search(r"\d", cleaned) or _NUMBER_WORD_RX.search(cleaned))

    if question_key == "overall_experience":
        return bool(
            re.search(
                r"\b(good|great|fine|okay|ok|bad|poor|excellent|working|"
                r"satisfied|not satisfied|difficult|easy)\b",
                cleaned,
            )
        )

    # Only known answer words or numeric values are trusted when Whisper emits
    # a single token. Arbitrary one-word fragments are commonly produced by
    # line noise and must not advance the CLM questionnaire.
    if len(words) == 1:
        return cleaned in _FOLLOWUP_SHORT_ANSWERS or bool(
            re.fullmatch(r"\d+(?:\.\d+)?", cleaned)
        )

    # Multi-word phrases normally carry enough context to be treated as an
    # answer. Reject phrases made entirely from hesitation/filler words.
    return not all(word in _ACK_WORDS for word in words)
