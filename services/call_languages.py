"""
Languages a caller can ask the agent to speak.

The call language changes only when the caller explicitly asks for one ("Can you
speak in Tamil?", "Marathi mein baat kijiye", "हिंदी में बोलिए"). It then stays
for the rest of the call until they ask for another.

CALL_LANGUAGES (env, comma-separated codes) lists the languages the voice line
can actually speak. Default: en,hi,bn,gu,kn,ml,mr,pa,ta,te. A request for any
other Indian language listed below is recognised but answered with a polite
"we can continue in ..." instead of switching.
"""

import os
import re
from typing import Dict, List, Optional, Tuple

# code -> (English name, romanised/English aliases, native-script names)
LANGUAGES: Dict[str, Tuple[str, Tuple[str, ...], Tuple[str, ...]]] = {
    "en": ("English", ("english", "angrezi", "angreji"), ("इंग्लिश", "अंग्रेजी", "अंग्रेज़ी")),
    "hi": ("Hindi", ("hindi",), ("हिंदी", "हिन्दी")),
    "bn": ("Bengali", ("bengali", "bangla", "bangali"), ("বাংলা", "বাংলায়", "बंगाली", "बांग्ला")),
    "gu": ("Gujarati", ("gujarati", "gujrati"), ("ગુજરાતી", "गुजराती")),
    "kn": ("Kannada", ("kannada", "kanada"), ("ಕನ್ನಡ", "कन्नड़", "कन्नड")),
    "ml": ("Malayalam", ("malayalam",), ("മലയാള", "मलयालम")),
    "mr": ("Marathi", ("marathi",), ("मराठी", "मराठीत")),
    "pa": ("Punjabi", ("punjabi", "panjabi"), ("ਪੰਜਾਬੀ", "पंजाबी")),
    "ta": ("Tamil", ("tamil",), ("தமிழ", "तमिल")),
    "te": ("Telugu", ("telugu", "telgu"), ("తెలుగ", "तेलुगु", "तेलगु")),
    "or": ("Odia", ("odia", "oriya"), ("ଓଡ଼ିଆ", "ଓଡିଆ", "ओड़िया", "उड़िया", "ओडिया")),
    "as": ("Assamese", ("assamese", "asamiya"), ("অসমীয়া", "असमिया")),
    "ur": ("Urdu", ("urdu",), ("اردو", "उर्दू")),
    "kok": ("Konkani", ("konkani",), ("कोंकणी",)),
    "mai": ("Maithili", ("maithili",), ("मैथिली",)),
}

_DEFAULT_SUPPORTED = "en,hi,bn,gu,kn,ml,mr,pa,ta,te"
SUPPORTED_LANGUAGES: List[str] = [
    c
    for c in (
        x.strip().lower()
        for x in (os.getenv("CALL_LANGUAGES") or _DEFAULT_SUPPORTED).split(",")
    )
    if c in LANGUAGES
] or ["en", "hi"]

_ASK = (
    r"(speak|talk|say|continue|switch|change|reply|ask|baat|bol|bolo|boliye|bolie|"
    r"kijiye|karo|kariye|kar|बात|बोल|बोलिए|बोलिये|कीजिए|करें|करिए|करो)"
)
_IN = r"(in|into|to|me|mein|mai|main|में)"


def _request_rx(names: str) -> "re.Pattern[str]":
    return re.compile(
        rf"({_ASK}\W+(\w+\W+){{0,3}}{_IN}\W+{names}"
        rf"|{names}\W+{_IN}\W+(\w+\W+){{0,2}}{_ASK}"
        rf"|{names}\W+(please|plz|chalega|chalegi|me\s+hi|mein\s+hi|में\s+ही)"
        rf"|\b(can|could|do|does)\s+you\s+(\w+\s+){{0,2}}(speak|talk|know|understand)\s+{names}"
        rf"|{names}\W+(aati|aata|aaegi|aayegi|आती|आता)"
        rf"|^\W*(only\s+)?{names}(\s+(please|plz|only|ji))*\W*$)",
        re.IGNORECASE,
    )


# Word boundaries only for the romanised names: a native name can end in a
# vowel sign, which regex does not treat as a word character.
_REQUEST_RX = {
    code: _request_rx(
        "("
        + "|".join([rf"\b{re.escape(n)}\b" for n in aliases] + [re.escape(n) for n in native])
        + ")"
    )
    for code, (_, aliases, native) in LANGUAGES.items()
}
# A language named in its own script ("தமிழ்ல பேசுங்க") is a request when the
# utterance is short; long sentences only mention it.
_NATIVE_RX = {
    code: re.compile("(" + "|".join(re.escape(n) for n in native) + ")")
    for code, (_, _, native) in LANGUAGES.items()
}


def detect_language_request(t: str) -> str:
    """
    Code of the language the caller explicitly asks to speak ("en", "hi", "ta",
    ...), or "" when there is no (or no unambiguous) request.
    """
    text = (t or "").strip()
    if not text:
        return ""
    hits = [code for code, rx in _REQUEST_RX.items() if rx.search(text)]
    if not hits and len(text.split()) <= 6:
        hits = [code for code, rx in _NATIVE_RX.items() if rx.search(text)]
    return hits[0] if len(hits) == 1 else ""


def language_name(code: str) -> str:
    return LANGUAGES.get(code, ("English",))[0]


def is_supported(code: str) -> bool:
    return code in SUPPORTED_LANGUAGES


def supported_names() -> str:
    """'English, Hindi, Tamil ...' for telling the caller what is available."""
    return ", ".join(language_name(c) for c in SUPPORTED_LANGUAGES)


def tts_language_for(code: str) -> Optional[str]:
    """Cartesia language for the call language; None keeps CARTESIA_LANGUAGE."""
    return code if code and code != "en" and code in LANGUAGES else None


def transcription_languages(code: str) -> List[str]:
    """Speech-to-text hints: English and Hindi always, plus the call language."""
    langs = ["en", "hi"]
    if code not in langs and code in LANGUAGES:
        langs.append(code)
    return langs
