import re
from typing import List

# Hindi (Devanagari) letters, excluding the danda punctuation marks.
_DEVANAGARI = "\u0900-\u0963\u0966-\u097F"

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
    r"tried|already|still|same|again|didn't work|does not work|"
    r"समस्या|दिक्कत|परेशानी|बंद|नहीं चल|काम नहीं|एरर|लाइसेंस|इंस्टॉल|"
    r"एक्टिवेट|क्रैश|पासवर्ड|लॉगिन)",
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
    "हेलो",
    "हैलो",
    "क्या",
    "हम्म",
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
    "हाँ",
    "हां",
    "हा",
    "जी",
    "नहीं",
    "नही",
    "ना",
    "ठीक",
    "सही",
    "बिल्कुल",
    "मिला",
    "हाँजी",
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

# Hindi yes/no/received/done answers. Devanagari vowel signs are not regex
# word characters, so match on whitespace boundaries instead of \b.
_HINDI_BINARY_ANSWER_RX = re.compile(
    r"(?<!\S)(हाँ|हां|हा|जी|नहीं|नही|ना|मिल गया|मिल गई|मिला|मिली|नहीं मिला|"
    r"हो गया|हो गई|कर लिया|किया|नहीं किया|चाहिए|नहीं चाहिए|है|नहीं है|"
    r"ठीक|सही|बिल्कुल)(?!\S)"
)

_HINDI_NUMBER_RX = re.compile(
    r"(?<!\S)(एक|दो|तीन|चार|पाँच|पांच|छह|छः|सात|आठ|नौ|दस|ग्यारह|बारह|"
    r"पंद्रह|बीस|तीस|चालीस|पचास)(?!\S)|[०-९]"
)

_NUMBER_WORD_RX = re.compile(
    r"\b(zero|one|two|three|four|five|six|seven|eight|nine|ten|"
    r"eleven|twelve|thirteen|fourteen|fifteen|twenty|thirty|forty|fifty)\b",
    re.IGNORECASE,
)


# Team-size answers that carry no digit/number word: "only single person",
# "myself only", "just me", "alone". Missing these made the agent treat a
# real answer as noise and ask the question again.
_TEAM_SIZE_WORD_RX = re.compile(
    r"\b(single|alone|myself|only me|just me|only one|solo|nobody|no one|none|"
    r"couple|few|several|many|team of|members?|people|persons?|designers?)\b",
    re.IGNORECASE,
)
_HINDI_TEAM_SIZE_RX = re.compile(r"(अकेला|अकेली|खुद|सिर्फ|केवल|कोई नहीं)")

# The caller can't or won't answer. This IS an answer for flow purposes: accept
# it once and move on instead of re-asking the same question.
_DECLINE_RX = re.compile(
    r"(i\s*(do\s*not|don't|dont)\s*know|\b(dont|don't|do not)\s*know\b|not\s+sure|"
    r"no\s+idea|can't\s+say|cannot\s+say|can\s+not\s+say|not\s+aware|"
    r"don't\s+(want|wish)\s+to\s+(say|share|tell)|do\s+not\s+(want|wish)\s+to\s+(say|share|tell)|"
    r"no\s+comment|not\s+telling|i\s+am\s+not\s+the\s+right\s+person\s+to\s+say|"
    r"पता\s*नहीं|मालूम\s*नहीं|\bpata\s+nahi\b|\bnahi\s+pata\b|\bmalum\s+nahi\b)",
    re.IGNORECASE,
)

# The caller says someone else is the right contact. Matched against the
# normalised transcript (lower-case, punctuation stripped except apostrophes).
_REDIRECT_RX = re.compile(
    r"("
    r"\b(call|contact|talk to|speak to|speak with|ask|reach|connect (?:to|with)|phone)\s+"
    r"(mr|mrs|ms|miss|sir|madam|him|her|someone|somebody|"
    r"(?:my|our)\s+(?:boss|manager|colleague|partner|husband|wife|brother|father|son|friend|director|owner|team\s*lead)|"
    r"[a-z]+\s+(?:sir|madam|ji))\b"
    r"|\b(he|she)\s+(will|would|can)\s+(confirm|coordinate|tell|answer|call|contact|talk|handle|speak|"
    r"explain|respond|reply|get\s+back|help|revert|let\s+you\s+know|share)\b"
    r"|\b(he|she)\s+(only|handles?|knows?|speaks?|manages|looks\s+after|takes\s+care)\b"
    r"|\b(he|she)\s+is\s+(the\s+|my\s+|our\s+)?(owner|boss|manager|director|head|in\s*charge|part\s+of|"
    r"decision\s+maker|concerned|responsible)\b"
    r"|\b(he|she)\s+(is\s+)?not\s+(here|available|in|around|present)\b"
    r"|\bnot\s+(the\s+)?(right|concerned|correct|relevant)\s+person\b"
    r"|\bwrong\s+(number|person)\b"
    r"|\bi\s*(am|'m)\s+not\s+(him|her|the\s+(one|person|owner|decision)|(?:the\s+)?part\s+of|responsible|"
    r"looking\s+after|handling|the\s+concerned|related|from\s+that)\b"
    r"|\b(this|that)\s+is\s+not\s+my\s+(work|department|area|job|responsibility)\b"
    r"|\b(his|her)\s+number\s+(you|is|i)\b"
    r"|\bi\s+(gave|have\s+given|will\s+give)\s+your\s+number\b"
    r")",
    re.IGNORECASE,
)
_HINDI_REDIRECT_RX = re.compile(
    r"(उनसे|उन्हें|उनको|उन से|किसी\s*और|दूसरे\s*(व्यक्ति|आदमी)|वो\s*नहीं\s*हैं|"
    r"\bunse\b|\bunko\b|\bunhe\b|\bunhen\b|\bwo\s+nahi\b|\bwoh\s+nahi\b)"
)

# Short checks that the line is alive, not answers: "Hello?", "Hello, please
# tell me", "Hi", "Yes tell me".
_PRESENCE_RX = re.compile(
    r"^(hello|hallo|hullo|hi|hey|helo|हेलो|हैलो)(\s+(hello|hi|hey|madam|ma'am|sir|ji|please|"
    r"tell\s+me|yes|haan|ha|boliye|bolo|bolein|go\s+ahead|speak|are\s+you\s+there|can\s+you\s+hear\s+me))*"
    r"(\s+(hello|hi))?$"
)
_REPEAT_REQUEST_RX = re.compile(
    r"^(what|sorry|pardon|come\s+again|please\s+repeat|repeat|say\s+again|once\s+again|"
    r"say\s+that\s+again|can\s+you\s+repeat(\s+that)?|could\s+you\s+repeat(\s+that)?|"
    r"i\s+(did\s*n[o']?t|could\s*n[o']?t|can't)\s+(hear|catch|get|understand)(\s+(you|that))?|"
    r"क्या|फिर\s*से|दोबारा|kya(\s+hai)?|kaun(\s+hai)?|kya\s+bola|phir\s+se|dobara|ek\s+baar\s+phir)"
    r"(\s+(sorry|please|madam|sir|ji|again|what|you\s+said|that))*$"
)


# Answers to "Am I speaking with <name>?". "Yes, tell me", "Speaking", "Haan
# boliye" are answers even though every word is a filler word.
_IDENTITY_ANSWER_RX = re.compile(
    r"\b(yes|yeah|yep|yup|ya|haan\w*|han|hanji|ha|ji|jee|speaking|this is|it'?s me|"
    r"that'?s me|i am|i'?m|here|tell me|go ahead|correct|right|no|nope|nahi|nahin|wrong|"
    r"boliye|bolie|bolo|bataiye|batayiye|batao|kahiye|kahiyega|bol raha|bol rahi|"
    r"bilkul|theek|thik|okay|ok|sure|sir|madam|ma'?am)\b"
)
# One-word replies that answer the identity question (anything else single-word
# is more likely line noise than an answer).
_IDENTITY_SINGLE_WORD_ANSWERS = {
    "yes", "yeah", "yep", "ya", "haan", "haanji", "hanji", "ji", "jee", "speaking",
    "correct", "right", "okay", "ok", "sure", "bilkul", "theek", "thik", "bataiye",
    "boliye", "bolo", "batao", "kahiye", "no", "nope", "nahi", "nahin", "tell",
}
# Words that carry no answer on their own in a longer phrase.
_IDENTITY_FILLERS = {"tell", "please", "go", "ahead", "hello", "hi", "hmm", "uh", "um"}
_HINDI_IDENTITY_ANSWER_RX = re.compile(r"(हाँ|हां|जी|नहीं|नही|बोलिए|बोलिये|बोल)")

# Unambiguous "how many designers" statements, used to spot a team-size answer
# volunteered before we ask for it (so we do not ask it later).
_VOLUNTEER_TEAM_RX = re.compile(
    r"(\b(single|only)\s+(one\s+)?(person|designer)\b|\bjust\s+me\b|\bonly\s+me\b|\balone\b|"
    r"\bmyself\s+only\b|\bonly\s+(one|1)\b|"
    r"\b(\d+|zero|one|two|three|four|five|six|seven|eight|nine|ten|eleven|twelve|fifteen|twenty)\s+"
    r"(designers?|people|persons?|members?)\b)"
)


def has_explicit_yes_no(t: str) -> bool:
    """True when the reply contains a clear yes/no/done/received style word."""
    n = _normalize_loose(t)
    return bool(_BINARY_ANSWER_RX.search(n) or _HINDI_BINARY_ANSWER_RX.search(n))


def volunteers_team_size(t: str) -> bool:
    return bool(_VOLUNTEER_TEAM_RX.search(_normalize_loose(t)))


def _normalize_loose(t: str) -> str:
    cleaned = re.sub(rf"[^a-z0-9\s'{_DEVANAGARI}]+", " ", (t or "").lower())
    return " ".join(cleaned.split())


def is_decline_answer(t: str) -> bool:
    """Caller says they don't know / can't say / won't share."""
    return bool(_DECLINE_RX.search(_normalize_loose(t)))


def detect_redirect_intent(t: str) -> bool:
    """
    Caller says the right person is someone else ("call Mr. Raman", "I'm not
    the decision maker", "wrong number"). The survey must stop and ask for the
    concerned person's contact instead of re-asking the pending question.
    """
    n = _normalize_loose(t)
    if not n:
        return False
    return bool(_REDIRECT_RX.search(n) or _HINDI_REDIRECT_RX.search(n))


# The caller asks something back ("Who is this?", "Do you have a website?",
# "Is it free?", "Which company?"). That is not an answer: the agent should reply
# briefly and then ask its question again. Two words ("What?", "Kya?") are
# handled as "repeat" instead.
_CALLER_QUESTION_RX = re.compile(
    r"^(who|whom|whose|what|what's|why|which|how|when|where|kaun|kya|kyun|kyu|kaise|kab|"
    r"kahan|kahaan|do you|are you|is this|is it|is there|does it|will it)\b"
)


def looks_like_caller_question(t: str) -> bool:
    n = _normalize_loose(t)
    return bool(_CALLER_QUESTION_RX.match(n)) and len(n.split()) >= 3


def classify_non_answer(t: str) -> str:
    """
    For a transcript that is not an answer, say what it is:
      "presence" – caller is checking we are there ("Hello?")
      "repeat"   – caller did not catch the last question ("What?", "Sorry?")
      "question" – caller is asking something back ("Who is this?")
      "unclear"  – anything else (noise, fragment, off-topic)
    """
    n = _normalize_loose(t)
    if _PRESENCE_RX.match(n):
        return "presence"
    if _REPEAT_REQUEST_RX.match(n):
        return "repeat"
    if looks_like_caller_question(n):
        return "question"
    return "unclear"


def clean_user_transcript(t: str) -> str:
    t = re.sub(r"\s+", " ", (t or "")).strip()

    # common cut-offs
    t = re.sub(r"\boka\b", "okay", t, flags=re.IGNORECASE)
    t = t.replace(" ,", ",").replace(" .", ".").replace(" !", "!").replace(" ?", "?")
    return t.strip()


def _tokens(t: str) -> List[str]:
    return re.findall(rf"[A-Za-z'{_DEVANAGARI}]+", (t or "").lower())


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


# Single words that answer a survey question on their own.
_EXTRA_ANSWER_WORDS = {
    "nothing", "none", "never", "sometimes", "maybe", "perhaps", "fine", "good",
    "great", "excellent", "okay", "ok", "bad", "poor", "working", "installed",
    "activated", "received", "done", "satisfied", "later", "already", "always",
    "often", "rarely", "mostly", "partly", "correct", "right", "sure", "definitely",
    "absolutely", "certainly", "probably", "possibly", "not", "no", "nah", "yup",
    "accha", "achha", "theek", "thik", "bilkul", "mila", "mili", "hua", "hogaya",
    "nahi", "nahin", "haan", "ji", "kabhi", "shayad", "zaroor", "badhiya", "problem",
    "problems", "issue", "issues", "everything", "all", "need", "needed", "required",
    "yet", "now", "soon", "tomorrow", "today",
    "very", "happy", "helpful", "quote", "think", "check", "week", "weekly", "daily",
    "monthly", "gaya", "gayi", "gaye", "ya", "yaa", "interested", "available",
    "difficult", "easy", "slow", "fast", "smooth", "better", "worse", "similar",
}
# Hesitation words that never make a reply an answer by themselves.
_GENERIC_FILLERS = {
    "hmm", "uh", "um", "er", "ah", "oh", "huh", "well", "so", "like", "actually", "i", "the",
}


def is_meaningful_followup_answer(t: str, question_key: str = "") -> bool:
    """Treat short answers as meaningful while a scripted question is pending."""
    cleaned = re.sub(rf"[^a-z0-9\s'{_DEVANAGARI}]+", " ", (t or "").lower())
    cleaned = " ".join(cleaned.split())
    if not cleaned or cleaned == "no speech":
        return False
    if cleaned in _FOLLOWUP_NON_ANSWERS:
        return False

    words = cleaned.split()

    # "I don't know" / "call Mr. Raman" are not noise: the caller did respond.
    # Counting them as answers lets the flow move on (or hand off) instead of
    # asking the same question again and again.
    if is_decline_answer(cleaned) or detect_redirect_intent(cleaned):
        return True

    if question_key == "identity_confirmation":
        # "Am I speaking with X?" is open-ended and the first thing the caller
        # answers, so be generous: "Haanji", "I am Yasin", "Yasin here",
        # "Okay", "Bataiye" are all replies. Treating them as "no answer" made
        # the bot repeat the question, then work on the second attempt.
        # Only greetings, "what?"/"sorry?" and pure fillers are not answers
        # (the caller is then re-asked, politely, by the non-answer path).
        if classify_non_answer(cleaned) != "unclear":
            return False
        if _IDENTITY_ANSWER_RX.search(cleaned) or _HINDI_IDENTITY_ANSWER_RX.search(
            cleaned
        ):
            return True
        if len(words) == 1:
            return cleaned in _IDENTITY_SINGLE_WORD_ANSWERS
        return not all(w in _ACK_WORDS or w in _IDENTITY_FILLERS for w in words)

    # Someone asking something back is not answering. (identity is handled above)
    if looks_like_caller_question(cleaned):
        return False

    if question_key == "team_size":
        return bool(
            re.search(r"\d", cleaned)
            or _NUMBER_WORD_RX.search(cleaned)
            or _HINDI_NUMBER_RX.search(cleaned)
            or _TEAM_SIZE_WORD_RX.search(cleaned)
            or _HINDI_TEAM_SIZE_RX.search(cleaned)
        )

    # Every other question, yes/no or open: a reply IS an answer unless it is
    # clearly not one. People rarely say a literal "yes"/"no": "Nothing", "All
    # good", "Not really", "Working fine", "Sometimes", "Not now" are all answers,
    # and requiring yes/no words made the bot re-ask while the transcript showed
    # the answer.
    if _BINARY_ANSWER_RX.search(cleaned) or _HINDI_BINARY_ANSWER_RX.search(cleaned):
        return True

    if len(words) == 1:
        # One word: only trust known answer words or numbers, since a single odd
        # word is the typical shape of line noise.
        return (
            cleaned in _FOLLOWUP_SHORT_ANSWERS
            or cleaned in _EXTRA_ANSWER_WORDS
            or bool(re.fullmatch(r"\d+(?:\.\d+)?", cleaned))
        )

    content = [w for w in words if w not in _ACK_WORDS and w not in _GENERIC_FILLERS]
    if not content:
        return False

    if len(words) == 2:
        # Two words: need at least one recognisable answer word.
        return bool(
            any(w in _EXTRA_ANSWER_WORDS or w in _FOLLOWUP_SHORT_ANSWERS for w in words)
            or _MEANINGFUL_RX.search(cleaned)
            or re.search(r"\d", cleaned)
        )

    return True


# ---------------------------------------------------------------------------
# Slow speakers: is what we heard probably only the first part of a sentence?
# ---------------------------------------------------------------------------
# Words a sentence cannot sensibly end on.
_HANGING_WORDS = {
    "and", "but", "so", "because", "or", "if", "that", "which", "who", "when",
    "the", "a", "an", "my", "our", "your", "his", "her", "their", "its",
    "is", "am", "are", "was", "were", "be", "i", "we", "you", "he", "she", "they",
    "to", "of", "with", "for", "in", "on", "at", "by", "from", "about", "as",
    "actually", "like", "then", "also", "not", "only", "just", "any", "some",
    "have", "has", "had", "will", "would", "can", "could", "should", "do", "does",
    "\u0914\u0930", "\u0932\u0947\u0915\u093f\u0928", "\u0915\u094d\u092f\u094b\u0902\u0915\u093f",
    "\u0915\u093f", "\u0924\u094b", "\u0915\u093e", "\u0915\u0940", "\u0915\u0947",
    "\u0938\u0947", "\u0915\u094b", "\u092e\u0947\u0902", "\u092e\u0948\u0902",
}
# Short replies that are complete on their own.
_COMPLETE_SHORT = {
    "yes", "yeah", "yep", "yup", "no", "nope", "ok", "okay", "sure", "correct",
    "right", "fine", "good", "bad", "done", "received", "haan", "han", "ha", "ji",
    "nahi", "nahin", "hello", "hi", "hey", "thanks", "thank", "bye", "me", "myself",
    "alone", "nobody", "none", "everything", "nothing", "today", "tomorrow",
    "yet", "person", "persons", "single", "designer", "designers", "people",
    "member", "members", "team", "later", "now", "soon", "never", "always",
    "\u0939\u093e\u0901", "\u0939\u093e\u0902", "\u091c\u0940", "\u0928\u0939\u0940\u0902",
    "\u0928\u0939\u0940", "\u0920\u0940\u0915", "\u0939\u0947\u0932\u094b",
}


def looks_incomplete_utterance(text: str) -> bool:
    """
    True when the transcript reads like the start of a sentence the caller has
    not finished (they paused mid-sentence). Used to wait briefly for the rest
    instead of answering half a sentence.

    Complete: ends in . ? ! (not an ellipsis), is a known short reply
    ("Yes", "No", "Okay"), or contains a number ("two designers").
    Incomplete: ends in a comma/dash/ellipsis, ends on a word like "and" /
    "my" / "is", or is one or two unfamiliar words ("Actually designers").
    """
    t = (text or "").strip()
    if not t:
        return False

    if t.endswith("...") or t.endswith("\u2026"):
        return True
    if re.search(r"[.?!\u0964][\"')\]]*$", t):
        return False
    if re.search(r"[,;:\-\u2013\u2014]$", t):
        return True

    words = re.findall(rf"[a-z0-9']+|[{_DEVANAGARI}]+", t.lower())
    if not words:
        return False

    if words[-1] in _HANGING_WORDS and not (len(words) == 1 and words[0] in _COMPLETE_SHORT):
        return True

    if len(words) <= 2:
        if any(re.search(r"\d", w) for w in words):
            return False
        if _NUMBER_WORD_RX.search(" ".join(words)) or _HINDI_NUMBER_RX.search(t):
            return False
        if any(w in _COMPLETE_SHORT for w in words):
            return False
        return True

    return False


# ---------------------------------------------------------------------------
# Instant acknowledgement: said the moment we know the caller answered, while
# the model is still writing the rest of the reply.
# ---------------------------------------------------------------------------
_QUICK_ACKS = ["Okay.", "Alright.", "Got it."]


def choose_quick_ack(transcript: str, last: str = "", identity: bool = False) -> str:
    """
    A short, safe acknowledgement that fits any answer. Never specific, so it
    can be spoken before the model has produced anything:
      identity answer -> "Thank you."   "I don't know" -> "No problem."
      problem words   -> "I see."       otherwise      -> rotates Okay/Alright/Got it
    """
    if identity:
        return "Thank you."
    if is_decline_answer(transcript or ""):
        return "No problem."
    if _MEANINGFUL_RX.search(transcript or ""):
        return "I see."
    options = [a for a in _QUICK_ACKS if a != last] or _QUICK_ACKS
    return options[len(transcript or "") % len(options)]


# ---------------------------------------------------------------------------
# Simple answers: a short, clear yes/no style reply that needs no thinking about.
# ---------------------------------------------------------------------------
# "No issues", "not facing any problem" are simple negatives, not problem reports.
_NEGATED_PROBLEM_RX = re.compile(
    r"\b(no|not|any|nothing|none|without|zero)\b[\s\w]{0,12}?\b"
    r"(issues?|problems?|challenges?|errors?|difficult\w*|troubles?)\b"
)


def is_simple_answer(t: str) -> bool:
    """
    True for a short, clear reply ("Yes.", "No, not yet.", "I am the only designer",
    "Yes I received it") with no problem report, question, hand-off or "I don't
    know" in it. For these the next scripted question can be spoken at once: the
    model would only add a few words of echo, and waiting for it costs ~1s.
    """
    n = _normalize_loose(t)
    words = n.split()
    if not words or len(words) > 6:
        return False
    if classify_non_answer(n) != "unclear":
        return False  # greeting / "what?" / a question back
    if is_decline_answer(n) or detect_redirect_intent(n):
        return False
    probe = _NEGATED_PROBLEM_RX.sub(" ", n)
    if _MEANINGFUL_RX.search(probe):
        return False
    return bool(
        has_explicit_yes_no(n)
        or n in _FOLLOWUP_SHORT_ANSWERS
        or all(w in _EXTRA_ANSWER_WORDS or w in _ACK_WORDS for w in words)
    )
