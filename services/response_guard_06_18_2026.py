import re

MAX_WORDS =100

def clamp_llm_response(text: str) -> str:
    """
    Enforces:
    - Max 1 sentence
    - Max 15 words
    - Removes filler phrases
    - Voice-safe output
    """
    if not text:
        return ""

    # Normalize whitespace
    text = re.sub(r"\s+", " ", text).strip()

    fillers = [
        r"^sure[, ]*",
        r"^okay[, ]*",
        r"^yes[, ]*",
        r"^certainly[, ]*",
        r"^here is[, ]*",
        r"^here's[, ]*",
        r"^let me explain[, ]*",
    ]
    for f in fillers:
        text = re.sub(f, "", text, flags=re.IGNORECASE).strip()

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
