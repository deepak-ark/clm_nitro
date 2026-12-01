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
