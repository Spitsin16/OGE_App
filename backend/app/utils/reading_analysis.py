import difflib
import io
import re
import wave

from backend.app.exceptions.exception_classes import InvalidTaskAnswersError

MAX_AUDIO_BYTES = 12 * 1024 * 1024
MAX_READING_SECONDS = 120


def validate_reading_audio(audio: bytes) -> None:
    if not audio or len(audio) > MAX_AUDIO_BYTES:
        raise InvalidTaskAnswersError("Audio is empty or exceeds 12 MiB")
    try:
        with wave.open(io.BytesIO(audio), "rb") as wav:
            if (
                wav.getnchannels() != 1
                or wav.getsampwidth() != 2
                or wav.getframerate() not in (8000, 16000, 48000)
            ):
                raise InvalidTaskAnswersError(
                    "Use mono PCM 16-bit WAV at 8, 16 or 48 kHz"
                )
            frames = wav.getnframes()
            if frames < 1 or frames / wav.getframerate() > MAX_READING_SECONDS:
                raise InvalidTaskAnswersError("Audio must be between 0 and 120 seconds")
            if len(wav.readframes(frames)) != frames * 2:
                raise InvalidTaskAnswersError("WAV file is truncated")
    except (wave.Error, EOFError, OSError) as error:
        raise InvalidTaskAnswersError("Invalid WAV audio") from error


def reading_text(prompt: str) -> str:
    parts = re.split(r"\n\s*\n", prompt, maxsplit=1)
    if len(parts) != 2 or not parts[1].strip():
        raise InvalidTaskAnswersError("Reading task has no reference text")
    return parts[1].strip()


def _number_words(number: int) -> str:
    units = (
        "zero",
        "one",
        "two",
        "three",
        "four",
        "five",
        "six",
        "seven",
        "eight",
        "nine",
        "ten",
        "eleven",
        "twelve",
        "thirteen",
        "fourteen",
        "fifteen",
        "sixteen",
        "seventeen",
        "eighteen",
        "nineteen",
    )
    tens = (
        "",
        "",
        "twenty",
        "thirty",
        "forty",
        "fifty",
        "sixty",
        "seventy",
        "eighty",
        "ninety",
    )
    if number < 20:
        return units[number]
    if number < 100:
        return tens[number // 10] + (" " + units[number % 10] if number % 10 else "")
    if number < 1000:
        return (
            units[number // 100]
            + " hundred"
            + (" " + _number_words(number % 100) if number % 100 else "")
        )
    return (
        _number_words(number // 1000)
        + " thousand"
        + (" " + _number_words(number % 1000) if number % 1000 else "")
    )


def _normalize_numbers(reference: str, transcript: str) -> str:
    numbers = {int(value) for value in re.findall(r"\b\d{1,4}\b", reference)}
    alternatives = []
    for number in numbers:
        alternatives.append((_number_words(number), str(number)))
        if 1100 <= number <= 1999:
            first, last = divmod(number, 100)
            if last >= 10:
                alternatives.append(
                    (f"{_number_words(first)} {_number_words(last)}", str(number))
                )
            elif last == 0:
                alternatives.append((f"{_number_words(first)} hundred", str(number)))

    for words, digits in sorted(
        alternatives, key=lambda pair: len(pair[0]), reverse=True
    ):
        pattern = r"\b" + r"[\s-]+".join(map(re.escape, words.split())) + r"\b"
        transcript = re.sub(pattern, digits, transcript, flags=re.IGNORECASE)
    return transcript


def compare_reading(reference: str, transcript: str) -> list[dict[str, str]]:
    pattern = r"[a-z]+(?:['’][a-z]+)?|\d+"
    normalize = lambda value: re.findall(pattern, value.casefold().replace("’", "'"))
    expected = normalize(reference)
    recognized = normalize(_normalize_numbers(reference, transcript))
    differences = []
    for kind, a, b, c, d in difflib.SequenceMatcher(
        None, expected, recognized, autojunk=False
    ).get_opcodes():
        if kind != "equal":
            differences.append(
                {
                    "kind": kind,
                    "expected": " ".join(expected[a:b]),
                    "recognized": " ".join(recognized[c:d]),
                }
            )
    return differences


def estimate_text_match_score(reference: str, transcript: str) -> int | None:
    """Experimental text-match indicator, not an OGE pronunciation grade."""
    words = re.findall(r"[a-z]+(?:['’][a-z]+)?|\d+", reference.casefold())
    if not words or not transcript.strip():
        return None
    differences = compare_reading(reference, transcript)
    mismatch_count = sum(
        max(len(item["expected"].split()), len(item["recognized"].split()))
        for item in differences
    )
    match_rate = max(0, 1 - mismatch_count / len(words))
    if match_rate >= 0.95:
        return 2
    if match_rate >= 0.85:
        return 1
    return 0
