import re

MAX_WORDS = 100


def clamp_llm_response(text: str) -> str:
    """
    Enforces maximum response length for voice output.
    - Max MAX_WORDS words (keeps complete sentences up to that limit)
    - Preserves natural conversational tone (fillers like "Sure", "Okay" are kept)
    - Voice-safe output
    """
    if not text:
        return ""

    # Normalize whitespace
    text = re.sub(r"\s+", " ", text).strip()

    # Keep sentences until we hit MAX_WORDS
    sentences = re.split(r"(?<=[.!?])\s+", text)
    final_text = []
    current_word_count = 0

    for s in sentences:
        s_words = s.split()
        if current_word_count + len(s_words) > MAX_WORDS:
            break
        final_text.append(s)
        current_word_count += len(s_words)

    result = " ".join(final_text).strip()

    if not result:
        # Fallback if the first sentence is already too long (rare)
        words = text.split()[:MAX_WORDS]
        result = " ".join(words)

    if len(result) < 3:
        return "Please describe the issue."

    return result

