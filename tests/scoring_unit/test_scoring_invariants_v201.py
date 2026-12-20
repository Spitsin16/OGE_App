"""Regression, adversarial and deterministic property checks for v2.0.1."""
from dataclasses import replace
from datetime import datetime, timedelta, timezone
from math import fsum
import random

import pytest

from backend.app.scoring import (
    AttemptEvidence, DiagnosticSignal, MasteryStatus, Position, ScoringConfig,
    Status, TASK_SPECS, calculate_profile,
)

NOW = datetime(2026, 12, 20, 12, tzinfo=timezone.utc)
SKILL = "grammar_20_28"


def row(i, points, *, age=0, skill=SKILL, group=None, measured=None,
        received_age=None, content=None, **kw):
    spec = TASK_SPECS[skill]
    at = NOW - timedelta(days=age)
    fields = dict(
        user_id=1, attempt_id=i, task_id=i, exam_number=spec.numbers[0],
        task_type=skill, content_key=content or f"c:{i}",
        group_key=group or f"g:{i}", submitted_at=at,
        received_at=NOW - timedelta(days=age if received_age is None else received_age),
    )
    if spec.criteria:
        fields["criteria"] = tuple(points)
    else:
        n = measured or spec.positions
        fields["positions"] = tuple(Position(j+1, int(j < points)) for j in range(n))
    fields.update(kw)
    return AttemptEvidence(**fields)


def score(rows, skill=SKILL, as_of=NOW, **kw):
    return calculate_profile(1, rows, as_of=as_of, **kw).by_skill[skill]


def test_one_correct_and_wrong_no_diagnostic():
    for points in (0, 1):
        s = score([row(1, points)])
        assert s.performance == 100 * points
        assert s.confidence == pytest.approx(8.3333)
        assert not s.diagnostic_ready
        assert s.signal == DiagnosticSignal.COLLECT_EVIDENCE
        assert s.evidence_count == 1


def test_preliminary_diagnostic_with_three_independent_wrong_answers():
    s = score([row(i,0) for i in range(1,4)])
    assert s.diagnostic_ready
    assert s.signal == DiagnosticSignal.IMPROVE_SKILL
    assert s.mastery_status == MasteryStatus.INSUFFICIENT_EVIDENCE


def test_many_errors_on_one_stimulus_not_independent_diagnosis():
    s = score([row(i,0,group="one-passsage") for i in range(1,51)])
    assert s.performance == 0
    assert s.effective_tasks == 2
    assert not s.diagnostic_ready
    assert s.signal == DiagnosticSignal.COLLECT_EVIDENCE


def test_partial_positions_do_not_fake_preliminary_diagnosis():
    s = score([row(i,0,skill="reading_12",measured=1) for i in range(1,7)], "reading_12")
    assert s.effective_tasks == 1
    assert s.performance == 0
    assert not s.diagnostic_ready


def test_old_observation_not_enough_for_fresh_diagnosis():
    s = score([row(i,0,age=91+i) for i in range(1,40)])
    assert s.performance == 0
    assert s.distinct_groups == 0
    assert not s.diagnostic_ready
    assert s.signal == DiagnosticSignal.COLLECT_EVIDENCE


def test_first_four_correct_then_later_errors_not_ignored():
    rows = [row(i, int(i<=4)) for i in range(1,31)]
    s = score(rows)
    assert s.performance == pytest.approx(100*4/30,abs=.0001)
    assert s.effective_tasks == 4
    assert s.evidence_count == 30
    assert s.mastery_status != MasteryStatus.CONFIRMED


def test_massive_one_day_concentration_does_not_confirm_mastery():
    rows = [row(i,0,age=i//3) for i in range(1,25)]
    rows += [row(i,1,group="same-stimulus") for i in range(25,1025)]
    s=score(rows)
    assert s.performance > 95  # the observed result is high, but concentrated
    assert s.balanced_performance < 50
    assert s.mastery_status != MasteryStatus.CONFIRMED
    assert "balanced_accuracy" in s.mastery_blockers


def test_caps_never_alter_observed_performance():
    rows = [row(i,i%2,group=f"g{i//4}",age=i//8) for i in range(1,30)]
    a = score(rows)
    b = score(rows, config=ScoringConfig(daily_cap=10,dependent_group_cap=5))
    assert a.performance == b.performance
    assert a.recent_performance == b.recent_performance
    assert a.effective_tasks != b.effective_tasks


def test_late_pending_grade_cannot_raise_performance_if_wrong():
    pending = row(10,0,age=8,received_age=8,status=Status.PENDING,positions=(),group="D")
    rows = [pending]+[row(i,i%2,age=i//3,group="D") for i in range(1,10)]
    before=score(rows)
    graded=replace(pending,revision=2,received_at=NOW,status=Status.GRADED,
                   positions=(Position(1,0),))
    after=score([*rows,graded])
    assert after.performance <= before.performance
    assert after.evidence_count == before.evidence_count+1


def test_revision_is_not_a_new_observation():
    rows = [row(i,0) for i in range(1,4)]
    correction = replace(rows[0],revision=2,received_at=NOW,positions=(Position(1,1),))
    s = score([*rows,correction,correction])
    assert s.evidence_count == 3
    assert s.performance == pytest.approx(100/3,abs=.0001)
    assert score([correction,*rows]) == s


def test_repeat_after_wrong_does_not_change_statistic():
    a=row(1,0,age=1)
    b=row(2,1,content=a.content_key,group=a.group_key)
    before, after=score([a]),score([a,b])
    for key in ("performance","confidence","balanced_performance","mastery_status","signal",
                "effective_tasks","evidence_count"):
        assert getattr(before,key)==getattr(after,key)
    assert dict(after.exclusions)["repeat"]==1


def test_partial_novel_correct_and_wrong_invariant():
    skill="listening_5"
    rows=[row(1,3,skill=skill,measured=5,group="same"),
          row(2,1,skill=skill,measured=2,group="same")]
    before=score(rows,skill)
    assert before.performance==pytest.approx(100*4/7,abs=.0001)
    assert score([*rows,row(3,0,skill=skill,measured=1,group="same")],skill).performance<=before.performance
    assert score([*rows,row(3,1,skill=skill,measured=1,group="same")],skill).performance>=before.performance


def extreme_points(spec, value, measured=None):
    if spec.criteria:
        return tuple(v*value for v in spec.criteria)
    return value*(measured or spec.positions)


@pytest.mark.parametrize("seed",range(20))
def test_direction_invariant_random_trajectories(seed):
    # 20 seeds × 250 independently generated histories × both directions = 10,000 checks.
    rng=random.Random(seed)
    skills=list(TASK_SPECS)
    for n in range(250):
        skill=rng.choice(skills)
        spec=TASK_SPECS[skill]
        rows=[]
        for i in range(1,rng.randint(3,28)):
            m=rng.randint(1,spec.positions) if spec.positions else None
            points=tuple(rng.randint(0,x) for x in spec.criteria) if spec.criteria else rng.randint(0,m)
            age=rng.randrange(0,181)
            rows.append(row(i,points,skill=skill,measured=m,age=age,group=f"g{rng.randrange(6)}"))
        before=score(rows,skill)
        age=rng.randrange(0,181)  # includes historical late arrivals
        group=f"g{rng.randrange(6)}"
        m=rng.randint(1,spec.positions) if spec.positions else None
        novel_id=1001
        for direction in (0,1):
            new=row(novel_id,extreme_points(spec,direction,m),skill=skill,measured=m,
                    age=age,received_age=0,group=group)
            after=score([*rows,new],skill)
            if direction==0:
                assert after.performance<=before.performance,(seed,n,skill,before,after)
            else:
                assert after.performance>=before.performance,(seed,n,skill,before,after)
            assert after.evidence_count==before.evidence_count+1
            if age<=14 and before.recent_performance is not None:
                if direction==0:
                    assert after.recent_performance<=before.recent_performance
                else:
                    assert after.recent_performance>=before.recent_performance
            # independent numerical reference, without dependent-group/day caps
            all_rows=[*rows,new]
            ws=[x.coverage * 2**(-(NOW-x.submitted_at).total_seconds()/86400/45) for x in all_rows]
            expected=100*fsum(w*x.accuracy for w,x in zip(ws,all_rows))/fsum(ws)
            assert after.performance==pytest.approx(expected,abs=.000051)
        shuffled=list(rows)
        rng.shuffle(shuffled)
        assert score(shuffled,skill)==before


@pytest.mark.parametrize("kwargs",[
    {"diagnostic_min_effective_tasks":1},
    {"diagnostic_min_groups":1},
    {"diagnostic_min_groups":7},
    {"diagnostic_min_effective_tasks":13},
])
def test_bad_preliminary_threshold(kwargs):
    with pytest.raises(ValueError):
        ScoringConfig(**kwargs)
