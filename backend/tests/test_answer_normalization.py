import pytest

from backend.app.utils.answer_normalization import normalize_answer


@pytest.mark.parametrize(("value", "expected"), [
    ("  DOESN’T  ", "doesnt"),
    ("doesn't", "doesnt"),
    ("doesnt", "doesnt"),
    ("  Be   shared ", "beshared"),
    ("BESHARED", "beshared"),
])
def test_grammar_word_normalization(value, expected):
    assert normalize_answer(value, "grammar_20_28") == expected


def test_matching_answers_do_not_lose_spaces_or_punctuation():
    assert normalize_answer("  A B  ", "reading_12") == "a b"
    assert normalize_answer("  2  ", "reading_12") == "2"
