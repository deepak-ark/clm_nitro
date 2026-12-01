# services/remote_access_service.py
"""Remote-access intent detection (rule based).

Detect phrases like: remote access, screen share, AnyDesk, TeamViewer, etc.
When detected, we upsert into `remote_access_requests` via db_mysql.
"""

import re
from typing import List, Tuple, Optional

from services.db_mysql import upsert_remote_access_request


_PATTERNS: List[Tuple[re.Pattern, str]] = [
    (re.compile(r"\bremote\s+access\b", re.I), "remote access"),
    (re.compile(r"\bremote\s+support\b", re.I), "remote support"),
    (re.compile(r"\bremote\s+desktop\b", re.I), "remote desktop"),
    (re.compile(r"\bremote\s+control\b", re.I), "remote control"),
    (re.compile(r"\bremote\s+session\b", re.I), "remote session"),
    (re.compile(r"\b(screen\s*share|share\s*screen|screen\s*sharing)\b", re.I), "screen share"),
    (re.compile(r"\bshare\s+my\s+screen\b", re.I), "share my screen"),
    (re.compile(r"\bteam\s*viewer\b", re.I), "teamviewer"),
    (re.compile(r"\bany\s*desk\b", re.I), "anydesk"),
    (re.compile(r"\bultra\s*viewer\b", re.I), "ultraviewer"),
    (re.compile(r"\bremote\b.*\b(id|code|password)\b", re.I), "remote id/code"),
    (re.compile(r"\bconnect\s+(to|with)\s+(my|the)\s+(pc|computer|laptop)\b", re.I), "connect to device"),
    (re.compile(r"\btake\s+(my\s+)?(access|control)\b", re.I), "take access"),
    (re.compile(r"\bgive\s+(you\s+)?(access|control)\b", re.I), "give access"),
]


def detect_remote_access(text: str) -> Tuple[bool, List[str]]:
    """Return (is_remote_access, matched_terms)."""
    t = (text or "").strip()
    if not t:
        return False, []

    matched: List[str] = []
    for rx, label in _PATTERNS:
        if rx.search(t):
            matched.append(label)

    # de-dupe (preserve order)
    matched = list(dict.fromkeys(matched))
    return (len(matched) > 0), matched


def maybe_flag_remote_access(call_sid: str, phone: str, text: str) -> bool:
    """
    If remote-access intent is detected, write it to DB.
    Returns True if it was detected AND DB upsert succeeded.
    """
    ok, terms = detect_remote_access(text)
    if not ok:
        return False

    # matched_phrase shown in UI (keep short)
    matched_phrase = ", ".join(terms)[:64]
    return upsert_remote_access_request(call_sid, phone or "", matched_phrase, text or "")
