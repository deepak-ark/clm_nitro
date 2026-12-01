from __future__ import annotations

import re
from typing import Any, Dict


_STRONG_IVR_PATTERNS = (
    r"\bpress\s+(?:one|two|three|four|five|six|seven|eight|nine|zero|\d)\b",
    r"\b(?:select|choose)\s+(?:an?|the)\s+(?:option|language)\b",
    r"\bfor\s+[^.]{0,80}\s+press\s+(?:one|two|three|four|five|six|seven|eight|nine|zero|\d)\b",
    r"\benter\s+(?:your\s+)?(?:extension|account number|customer id|pin)\b",
    r"\bmain menu\b",
    r"\bmenu options?\b",
    r"\bतो\s*\d\s*(?:दबाएँ|दबाये|दबाइए)\b",
    r"\b(?:दबाएँ|दबाये|दबाइए)\b",
)

_SUPPORTING_IVR_PATTERNS = (
    r"\bplease listen carefully\b",
    r"\bcall may be recorded\b",
    r"\byour call is important\b",
    r"\bstay on the line\b",
    r"\ball (?:our )?(?:agents|representatives) are (?:currently )?busy\b",
    r"\bautomated (?:system|service|message)\b",
    r"\bकृपया लाइन पर बने रहें\b",
)

_VOICEMAIL_PATTERNS = (
    r"\bleave (?:a )?(?:message|voicemail)\b",
    r"\bafter the (?:tone|beep)\b",
    r"\bmailbox is (?:full|not accepting messages)\b",
)


def heuristic_ivr_detection(transcript: str) -> Dict[str, Any]:
    """Conservatively classify obvious IVR menus from a saved transcript."""
    normalized = re.sub(r"\s+", " ", (transcript or "").lower()).strip()
    if not normalized:
        return {"is_ivr": False, "ivr_confidence": 0.0, "ivr_reason": "No transcript"}

    strong = [p for p in _STRONG_IVR_PATTERNS if re.search(p, normalized, re.I)]
    supporting = [p for p in _SUPPORTING_IVR_PATTERNS if re.search(p, normalized, re.I)]
    voicemail = any(re.search(p, normalized, re.I) for p in _VOICEMAIL_PATTERNS)

    if strong:
        confidence = min(0.99, 0.86 + (0.04 * (len(strong) - 1)) + (0.03 if supporting else 0))
        return {
            "is_ivr": True,
            "ivr_confidence": confidence,
            "ivr_reason": "Transcript contains an automated menu or keypad instruction.",
        }

    # A queue/recording notice alone is not enough: it can precede a real person.
    if len(supporting) >= 2 and not voicemail:
        return {
            "is_ivr": True,
            "ivr_confidence": 0.72,
            "ivr_reason": "Transcript contains multiple automated call-system prompts.",
        }

    reason = "Voicemail greeting, not IVR." if voicemail else "No clear IVR menu detected."
    return {"is_ivr": False, "ivr_confidence": 0.7 if voicemail else 0.55, "ivr_reason": reason}


def normalize_ivr_analysis(model_data: Dict[str, Any], transcript: str) -> Dict[str, Any]:
    """Use a valid model classification, otherwise fall back to local detection."""
    fallback = heuristic_ivr_detection(transcript)
    if not isinstance(model_data.get("is_ivr"), bool):
        return fallback

    try:
        confidence = float(model_data.get("ivr_confidence"))
    except (TypeError, ValueError):
        confidence = fallback["ivr_confidence"]

    return {
        "is_ivr": model_data["is_ivr"],
        "ivr_confidence": max(0.0, min(1.0, confidence)),
        "ivr_reason": str(model_data.get("ivr_reason") or fallback["ivr_reason"]).strip()[:500],
    }
