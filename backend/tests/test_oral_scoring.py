from backend.app.schemas.oral_assessment import LanguageError, MonologueEvaluation
from backend.app.utils.oral_scoring import score_monologue


def evaluation(**changes):
    values = {
        "k1": 2,
        "k1_explanation": "Тема раскрыта частично.",
        "introduction": "",
        "conclusion": "",
        "logic_errors": [],
        "language_errors": [],
    }
    values.update(changes)
    return MonologueEvaluation(**values)


def test_score_follows_evidence_not_free_form_explanation():
    text = "I has a cat. She go home. We likes books. He have pens. They is happy. It look good."
    errors = [
        LanguageError(
            original=value,
            correction="correct",
            explanation="Грамматическая ошибка",
            severity="minor",
        )
        for value in ("I has", "She go", "We likes", "He have", "They is", "It look")
    ]
    result = score_monologue(evaluation(language_errors=errors), text)
    assert result["k2"] == 0
    assert result["k3"] == 0
    assert result["score"] == 2
    assert "6" in result["k3_explanation"]


def test_unverified_quote_does_not_create_false_score():
    error = LanguageError(
        original="invented text",
        correction="correct",
        explanation="Ошибка",
        severity="minor",
    )
    result = score_monologue(evaluation(language_errors=[error]), "I like my school.")
    assert result["k3"] is None
    assert result["score"] is None
    assert result["language_errors"] == []
    assert result["warnings"]


def test_first_criterion_zero_overrides_unknown_evidence():
    result = score_monologue(
        evaluation(k1=0, introduction="imagined quote"), "I like my school."
    )
    assert result["k2"] == 0 and result["k3"] == 0 and result["score"] == 0


def test_repeated_identical_mistake_counted_once():
    error = LanguageError(
        original="I has", correction="I have", explanation="Ошибка", severity="minor"
    )
    result = score_monologue(
        evaluation(language_errors=[error, error]), "I has a dog. I has a cat."
    )
    assert len(result["language_errors"]) == 1
    assert result["k3"] == 2
