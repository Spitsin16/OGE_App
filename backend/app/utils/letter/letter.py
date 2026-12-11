import re


def prepare_letter(text: str) -> dict:
    pattern = (
        r"[0-9]{1,3}(?:[ \u00a0][0-9]{3})+(?![0-9])"
        r"|[^\W_]+(?:['’\-‐‑.][^\W_]+)*"
    )

    words = list(re.finditer(pattern, text))
    word_count = len(words)

    if word_count > 132:
        end_of_120th_word = words[119].end()
        checked_text = text[:end_of_120th_word].rstrip()
    else:
        checked_text = text

    return {
        "word_count": word_count,
        "checked_text": checked_text,
        "needs_ai_check": word_count >= 90,
    }