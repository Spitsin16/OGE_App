import unicodedata


WORD_TASK_TYPES = {"grammar_20_28", "word_formation_29_34"}


def normalize_answer(value: str, task_type: str) -> str:
    normalized = unicodedata.normalize("NFKC", value).strip().casefold()
    if task_type in WORD_TASK_TYPES:
        normalized = normalized.replace("’", "'")
        normalized = "".join(character for character in normalized if not character.isspace())
        normalized = normalized.replace("'", "")
    return normalized
