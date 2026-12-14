import re

from backend.app.schemas.oral_assessment import MonologueEvaluation


def _normalize_quote(text: str) -> str:
    return " ".join(re.findall(r"[\w]+(?:['’][\w]+)?", text.casefold()))


def _contains_quote(transcript: str, quote: str) -> bool:
    normalized_quote = _normalize_quote(quote)
    normalized_text = _normalize_quote(transcript)
    return bool(normalized_quote) and f" {normalized_quote} " in f" {normalized_text} "


def score_monologue(checked: MonologueEvaluation, transcript: str) -> dict:
    warnings = []
    introduction = checked.introduction.strip()
    conclusion = checked.conclusion.strip()
    invalid_structure = any(
        quote and not _contains_quote(transcript, quote)
        for quote in (introduction, conclusion)
    )
    if invalid_structure:
        warnings.append("Цитата вступления или заключения не найдена в расшифровке.")

    errors = []
    seen = set()
    for error in checked.language_errors:
        if not _contains_quote(transcript, error.original):
            warnings.append("Предполагаемая ошибка не найдена в расшифровке.")
            continue
        key = (_normalize_quote(error.original), _normalize_quote(error.correction))
        if key not in seen:
            errors.append(error)
            seen.add(key)
    invalid_language = any(
        not _contains_quote(transcript, error.original)
        for error in checked.language_errors
    )
    # Дубликаты не считаются повторными ошибками, но неподтверждённая цитата
    # не позволяет уверенно выставить К3.
    logic_count = len(checked.logic_errors)
    if invalid_structure:
        k2 = None
        k2_explanation = "Не удалось подтвердить структуру по расшифровке."
    elif not introduction and not conclusion:
        k2 = 0
        k2_explanation = "Модель не нашла подходящих вступления и заключения."
    elif logic_count >= 4:
        k2 = 0
        k2_explanation = f"Модель указала ошибок логики: {logic_count}."
    elif not introduction:
        k2 = 1
        k2_explanation = "Модель не нашла подходящего вступления."
    elif not conclusion:
        k2 = 1
        k2_explanation = "Модель не нашла подходящего заключения."
    elif logic_count:
        k2 = 1
        k2_explanation = f"Модель указала ошибок логики: {logic_count}."
    else:
        k2 = 2
        k2_explanation = (
            "Есть вступление и заключение, ошибок логики модель не указала."
        )

    total_errors = len(errors)
    major_errors = sum(error.severity == "major" for error in errors)
    if invalid_language:
        k3 = None
        k3_explanation = "Не удалось подтвердить все языковые ошибки по расшифровке."
    elif total_errors >= 6 or major_errors > 3:
        k3 = 0
        k3_explanation = (
            f"Найдено языковых ошибок: {total_errors}, из них грубых: {major_errors}."
        )
    elif major_errors:
        k3 = None
        k3_explanation = (
            "Модель отметила грубые ошибки; их влияние на К3 нужно уточнить."
        )
    elif total_errors == 5:
        k3 = 1
        k3_explanation = (
            f"Найдено языковых ошибок: {total_errors}, из них грубых: {major_errors}."
        )
    else:
        k3 = 2
        k3_explanation = (
            f"Найдено языковых ошибок: {total_errors}, из них грубых: {major_errors}."
        )
    k3_explanation += " Произношение не оценивалось; балл предварительный."

    if checked.k1 == 0:
        k2 = 0
        k3 = 0
        k2_explanation = "К1 равен 0, поэтому К2 обнулён по правилам ФИПИ."
        k3_explanation = "К1 равен 0, поэтому К3 обнулён по правилам ФИПИ. Произношение не оценивалось."

    return {
        "k1": checked.k1,
        "k2": k2,
        "k3": k3,
        "k1_explanation": checked.k1_explanation,
        "k2_explanation": k2_explanation,
        "k3_explanation": k3_explanation,
        "introduction": introduction,
        "conclusion": conclusion,
        "logic_errors": checked.logic_errors,
        "language_errors": [error.model_dump() for error in errors],
        "warnings": warnings,
        "transcript": transcript,
        "score": checked.k1 + k2 + k3 if k2 is not None and k3 is not None else None,
        "max_score": 7,
    }
