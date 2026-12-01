# services/connect_request_service.py
import re
from typing import Optional, Tuple

from services.db_mysql import upsert_connect_request


_DEPT_ALIASES = {
    "sales": "Sales",
    "billing": "Billing",
    "accounts": "Accounts",
    "account": "Accounts",
    "finance": "Finance",
    "support": "Support",
    "technical support": "Technical Support",
    "tech support": "Technical Support",
    "service": "Service",
    "customer care": "Customer Care",
    "customer support": "Customer Support",
    "complaint": "Complaints",
    "manager": "Manager",
    "supervisor": "Supervisor",
}

_DEPT_RX = re.compile(
    r"\b(connect|transfer|forward|put\s+me\s+through|route|handover)\b.*\b(to|with)\b.*\b("
    r"sales|billing|accounts|account|finance|support|technical\s+support|tech\s+support|service|customer\s+care|customer\s+support|complaint|manager|supervisor"
    r")\b",
    re.I,
)

# Person-ish: "connect me to rahul", "can I speak to john", "transfer to mr sharma"
_PERSON_RX = re.compile(
    r"\b(connect|transfer|forward|put\s+me\s+through|can\s+i\s+speak|i\s+want\s+to\s+speak|let\s+me\s+talk|speak|talk)\b"
    r"(?:\s+to|\s+with)?\s+"
    r"(mr|mrs|ms|miss|dr)?\s*"
    r"([a-z][a-z\.\-']+(?:\s+[a-z][a-z\.\-']+){0,2})\b",
    re.I,
)

# Words that are not "person names" in this context
_BAD_PERSON_VALUES = {
    "sales", "billing", "accounts", "account", "finance", "support", "service",
    "technical", "customer", "care", "complaint", "manager", "supervisor",
    "team", "department", "someone", "anyone", "agent", "executive", "person"
}

def detect_connect_request(text: str) -> Optional[Tuple[str, str, str]]:
    """
    Returns (target_type, target_value, matched_phrase) or None.
    target_type: 'department' | 'person'
    """
    t = (text or "").strip()
    if not t:
        return None

    m = _DEPT_RX.search(t)
    if m:
        raw = (m.group(3) or "").lower().strip()
        dept = _DEPT_ALIASES.get(raw, raw.title())
        return ("department", dept, f"connect to {dept}".lower())

    m = _PERSON_RX.search(t)
    if m:
        name = (m.group(2) or "").strip()
        low = name.lower()
        if low in _BAD_PERSON_VALUES:
            return None
        # normalize a bit for display
        pretty = " ".join([w.capitalize() for w in re.split(r"\s+", name) if w])
        return ("person", pretty[:128], "speak to person")

    return None


def maybe_flag_connect_request(call_sid: str, phone: str, transcript: str) -> bool:
    det = detect_connect_request(transcript)
    if not det:
        return False

    target_type, target_value, matched_phrase = det
    return upsert_connect_request(call_sid, phone or "", target_type, target_value, matched_phrase, transcript or "")
