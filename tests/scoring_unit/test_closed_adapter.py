from datetime import datetime, timezone
from types import SimpleNamespace as Row

import pytest

from backend.app.scoring import Status, calculate_profile
from backend.app.scoring.closed_adapter import InvalidClosedEvidence, closed_attempt_evidence

NOW = datetime(2026, 12, 20, tzinfo=timezone.utc)


def records(values=("yes", "no", None, "", "yes"), grades=(True, False, None, None, True)):
    items = [Row(id=i, task_id=10, exam_task_id=20, exam_number=5, position=i+20)
             for i in range(1, 6)]
    answers = [Row(task_item_id=i, exam_task_result_id=30, answer=a, is_correct=g)
               for i, (a, g) in enumerate(zip(values, grades), 1)]
    return dict(
        user_id=1, attempt=Row(id=40, user_id=1, task_id=10, mode="audit", created_at=NOW),
        result=Row(id=30, attempt_id=40, exam_task_id=20, max_score=5, score=sum(g is True for g in grades)),
        task=Row(id=10, exam_part="written", task_type="listening_5"),
        exam_task=Row(id=20, task_id=10, exam_number=5),
        items=items[::-1], answers=answers[::-1],
        content_source=Row(task_id=10, content_sha256="a"*64),
    )


def test_partial_answer_and_local_order():
    ev = closed_attempt_evidence(**records())
    assert ev.status == Status.GRADED
    assert [(p.position, p.score) for p in ev.positions] == [(1, 1), (2, 0), (5, 1)]
    assert ev.measured_max == 3 and ev.measured_score == 2
    assert ev.coverage == 3/5
    assert ev.mode == "audit"
    assert ev.group_key == "sha256:" + "a"*64
    score = calculate_profile(1, [ev], as_of=NOW).by_skill["listening_5"]
    assert score.evidence_count == 1
    assert score.measured_points == 3
    assert score.signal == "collect_evidence"


def test_blank_is_not_wrong():
    ev = closed_attempt_evidence(**records((None,)*5, (None,)*5))
    assert ev.status == Status.SKIPPED
    assert not ev.substantive
    assert ev.positions == ()
    assert calculate_profile(1, [ev], as_of=NOW).by_skill["listening_5"].performance is None


def test_wrong_answer_is_evidence():
    ev = closed_attempt_evidence(**records(("wrong", None, None, None, None),
                                           (False, None, None, None, None)))
    assert ev.status == Status.GRADED
    assert ev.measured_score == 0 and ev.measured_max == 1
    assert calculate_profile(1, [ev], as_of=NOW).by_skill["listening_5"].signal == "collect_evidence"


def test_legacy_identity_is_explicit():
    data = records()
    data["content_source"] = None
    ev = closed_attempt_evidence(**data)
    assert ev.content_key == "legacy-task:10:number:5"
    assert dict(ev.metadata)["identity_policy"] == "legacy_db_id"


@pytest.mark.parametrize("mutate", [
    lambda d: setattr(d["attempt"], "user_id", 2),
    lambda d: setattr(d["result"], "attempt_id", 41),
    lambda d: setattr(d["result"], "score", 4),
    lambda d: setattr(d["result"], "max_score", 6),
    lambda d: setattr(d["exam_task"], "task_id", 11),
    lambda d: setattr(d["task"], "task_type", "writing_35"),
    lambda d: setattr(d["items"][0], "exam_number", 12),
    lambda d: setattr(d["items"][0], "position", d["items"][1].position),
    lambda d: setattr(d["answers"][0], "task_item_id", 999),
    lambda d: d["answers"].pop(),
    lambda d: setattr(d["answers"][0], "exam_task_result_id", 31),
    lambda d: setattr(d["answers"][0], "is_correct", None),
    lambda d: setattr(d["answers"][1], "is_correct", False),
    lambda d: setattr(d["content_source"], "task_id", 11),
    lambda d: setattr(d["content_source"], "content_sha256", "invalid"),
])
def test_reject_inconsistent_data(mutate):
    data = records()
    mutate(data)
    with pytest.raises(InvalidClosedEvidence):
        closed_attempt_evidence(**data)


def test_same_content_reimport_is_not_new_evidence():
    old = closed_attempt_evidence(**records())
    data = records()
    data["attempt"].id = 41
    data["result"].attempt_id = 41
    data["attempt"].task_id = data["task"].id = data["exam_task"].task_id = 11
    data["content_source"].task_id = 11
    for item in data["items"]:
        item.task_id = 11
    new = closed_attempt_evidence(**data)
    score = calculate_profile(1, [old, new], as_of=NOW).by_skill["listening_5"]
    assert score.evidence_count == 1
    assert dict(score.exclusions)["repeat"] == 1
