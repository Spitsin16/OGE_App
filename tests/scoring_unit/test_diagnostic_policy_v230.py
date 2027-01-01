"""Regression cases for phase-aware and assessment-anchored decisions."""
from dataclasses import replace
from datetime import timedelta
import json
import random

import pytest

from backend.app.scoring import Assistance, DiagnosticSignal as S, MasteryStatus, ScoringConfig, Status, TASK_SPECS, calculate_profile
from test_scoring_invariants_v201 import NOW, row, score


def batch(n, rate, age=0, per=3, id0=1, **kwargs):
    return [row(id0+i, int((i+1)*rate)-int(i*rate), age=age+i//per, **kwargs) for i in range(n)]


STRONG = batch(60, 1, age=22)
WEAK = batch(60, 0, age=22)


@pytest.mark.parametrize("history,expected", [
    ([], S.COLLECT_EVIDENCE),
    ([row(1,1)], S.COLLECT_EVIDENCE),
    ([row(1,0)], S.COLLECT_EVIDENCE),
    ([row(1,1,age=30)], S.COLLECT_EVIDENCE),
    (batch(3,0), S.IMPROVE_SKILL),
    (STRONG, S.REFRESH_EVIDENCE),
    (batch(60,1,age=120), S.REFRESH_EVIDENCE),
    (STRONG + batch(1,0,id0=61), S.VALIDATE_SKILL),
    (STRONG + batch(2,0,id0=61), S.VALIDATE_SKILL),
    (STRONG + batch(2,0,id0=61,per=1), S.VALIDATE_SKILL),
    (STRONG + batch(6,0,id0=61), S.RECOVER_SKILL),
    (STRONG + batch(12,0,id0=61), S.RECOVER_SKILL),
    (STRONG + batch(18,0,id0=61), S.RECOVER_SKILL),
    (STRONG + batch(2,1,id0=61,per=1), S.REFRESH_EVIDENCE),
    (WEAK + batch(18,1,id0=61), S.VERIFY_PROGRESS),
    (WEAK + batch(2,1,id0=61,per=1), S.VALIDATE_SKILL),
    (WEAK + batch(18,.55,id0=61), S.IMPROVE_SKILL),
    (batch(40,1,age=2,per=4) + batch(2,0,id0=41,per=1), S.MAINTAIN),
    (batch(100,1,group="single"), S.COLLECT_EVIDENCE),
    (batch(100,1,content="same",group="same"), S.COLLECT_EVIDENCE),
    ([row(1,0,status=Status.PENDING,positions=())], S.COLLECT_EVIDENCE),
    ([row(1,1,assistance=Assistance.ASSISTED)], S.COLLECT_EVIDENCE),
    (batch(30,1,per=30), S.COLLECT_EVIDENCE),
    (batch(40,.75,per=4), S.IMPROVE_SKILL),
    (batch(40,.83,per=4), S.CONSOLIDATE_SKILL),
])
def test_scenario_matrix(history, expected):
    s = score(history)
    assert s.signal == expected
    assert s.decision_reason
    if expected in (S.RECOVER_SKILL, S.VERIFY_PROGRESS):
        assert s.comparison_ready and s.baseline_ready
        assert s.comparison_novel_groups >= 2


@pytest.mark.parametrize("age", [8,17])
def test_audit_and_practice_windows_never_mix(age):
    audit = [row(i+1, ((i+1)*12)//18-(i*12)//18, age=age,
                 group=f"a{i//9}",mode="audit") for i in range(18)]
    if age == 17:
        practice = [row(19+i,((i+1)*36)//40-(i*36)//40,age=14-i//4,
                        group=f"p{i}") for i in range(40)]
    else:
        practice = [row(19+i,((i+1)*36)//40-(i*36)//40,age=(39-i)//6,
                        group=f"p{i}") for i in range(40)]
    at = NOW - timedelta(days=age)
    a = score(audit+practice,audit_completed_at=at)
    assert a.signal == S.VERIFY_PROGRESS
    assert a.baseline_kind == "completed_audit"
    assert a.baseline_at == at
    assert a.baseline_performance == pytest.approx(66.6667)
    assert a.comparison_performance >= 89
    assert a.comparison_delta_pp > 20
    assert a.comparison_ready
    assert score(audit+practice, audit_completed_at=NOW+timedelta(days=1)).baseline_kind != "completed_audit"


def test_membership_overrides_source_mode_and_pre_completion_practice_does_not_count():
    audit = [row(i,0,age=8,audit_observation=True) for i in range(1,5)]
    before = [row(i,1,age=7,audit_observation=False, mode="audit") for i in range(5,15)]
    later = batch(12,1,age=0,id0=15)
    s = score(audit+before+later,audit_completed_at=NOW-timedelta(days=6))
    assert s.baseline_kind == "completed_audit"
    assert s.baseline_performance == 0
    assert s.comparison_performance == 100
    assert s.comparison_effective_tasks == score(later).effective_tasks
    assert s.signal == S.VERIFY_PROGRESS


def test_prefer_prior_post_audit_practice_and_exclude_same_groups():
    audit = batch(4,0,age=45,mode="audit")
    prior = batch(60,1,age=22,id0=5)
    new = batch(12,0,id0=65)
    a = score(audit+prior+new,audit_completed_at=NOW-timedelta(days=45))
    assert a.baseline_kind == "prior_practice" and a.baseline_strong
    assert a.signal == S.RECOVER_SKILL
    reused = [replace(e,group_key=prior[i].group_key) for i,e in enumerate(new)]
    b = score(audit+prior+reused,audit_completed_at=NOW-timedelta(days=45))
    assert b.comparison_novel_groups == 0 and not b.comparison_ready
    assert b.signal == S.VALIDATE_SKILL


def test_late_assessment_not_submission_is_the_anchor():
    a = row(1,0,age=5,received_age=0)
    s = score([a], as_of=NOW+timedelta(days=1))
    assert s.assessment_at == NOW
    assert s.last_evidence_at == NOW-timedelta(days=5)
    pending = row(2,0,age=0,status=Status.PENDING,positions=(),
                  received_at=NOW+timedelta(days=1))
    p = score([a,pending], as_of=NOW+timedelta(days=1))
    assert p.assessment_at == s.assessment_at
    assert p.signal == s.signal


def test_only_new_independent_targeted_successes_resolve_recurring_error():
    prior = batch(40,1,age=2,per=4,id0=1)
    errors = [row(41,0,age=1,error_tags=("tense",)),row(42,0,error_tags=("tense",))]
    at = NOW+timedelta(days=16)
    unrelated = [replace(row(43+i,1,assistance=Assistance.INDEPENDENT),
                         submitted_at=at-timedelta(days=i//4),received_at=at-timedelta(days=i//4))
                 for i in range(16)]
    a = score(prior+errors,as_of=at)
    b = score(prior+errors+unrelated,as_of=at)
    assert a.repeated_errors == b.repeated_errors == ("tense",)
    assert a.signal == S.REFRESH_EVIDENCE
    assert b.mastery_status != MasteryStatus.CONFIRMED
    one = replace(unrelated[0],assessed_tags=("tense",))
    second = replace(unrelated[4],assessed_tags=("tense",))
    assert score(prior+errors+[one],as_of=at).repeated_errors
    assert score(prior+errors+[one,replace(second,assistance=Assistance.UNKNOWN)],as_of=at).repeated_errors
    assert score(prior+errors+[one,replace(second,group_key=errors[0].group_key)],as_of=at).repeated_errors
    assert score(prior+errors+[one,replace(second,group_key=one.group_key)],as_of=at).repeated_errors
    assert not score(prior+errors+[one,second],as_of=at).repeated_errors
    mistake = replace(row(100,0,error_tags=("tense",)),submitted_at=at+timedelta(days=1),
                      received_at=at+timedelta(days=1))
    assert not score(prior+errors+[one,second,mistake],as_of=at+timedelta(days=1)).repeated_errors
    mistake2 = replace(row(101,0,error_tags=("tense",)),submitted_at=at+timedelta(days=2),
                       received_at=at+timedelta(days=2))
    assert score(prior+errors+[one,second,mistake,mistake2],as_of=at+timedelta(days=2)).repeated_errors


def test_same_error_outside_window_does_not_create_new_recurring_error():
    s = score([row(1,0,age=30,error_tags=("tense",)),row(2,0,error_tags=("tense",))])
    assert not s.repeated_errors


def test_empty_and_serialized_profile_contract():
    profile = calculate_profile(1,[],as_of=NOW)
    assert all(s.assessment_at is None and s.baseline_kind is None for s in profile.skills)
    data = json.loads(json.dumps(calculate_profile(1,WEAK+batch(18,1,id0=61),as_of=NOW).to_dict()))
    assert data["model_version"] == "2.3.0"
    student = data["skills"]["grammar_20_28"]
    assert student["assessment_signal"] == "verify_progress"
    assert student["assessment_at"] == NOW.isoformat()
    assert student["baseline_ready"] is True
    assert student["comparison_delta_pp"] == 100


def test_diagnostic_threshold_is_configured_and_validated():
    with pytest.raises(ValueError):
        ScoringConfig(diagnostic_disagreement_delta=0)
    a = calculate_profile(1,[],as_of=NOW)
    b = calculate_profile(1,[],as_of=NOW,config=ScoringConfig(diagnostic_disagreement_delta=.1))
    assert a.policy_id != b.policy_id


@pytest.mark.parametrize("seed",range(4))
def test_time_alone_cannot_invent_new_action_or_promote_mastery(seed):
    rng = random.Random(seed+230)
    for _ in range(250):
        skill = rng.choice(tuple(TASK_SPECS))
        spec = TASK_SPECS[skill]
        accuracy = rng.choice((.1,.5,.75,.9,1.0))
        history = []
        for i in range(1,rng.randint(2,70)):
            if spec.criteria:
                points = tuple(sum(rng.random()<accuracy for _ in range(m)) for m in spec.criteria)
            else:
                points = sum(rng.random()<accuracy for _ in range(spec.positions))
            history.append(row(i,points,skill=skill,age=rng.randrange(35),
                               group=f"g{rng.randrange(25)}"))
        a = score(history,skill)
        b = score(history,skill,as_of=NOW+timedelta(days=rng.choice((1,2,7,15,30))))
        assert a.assessment_at == b.assessment_at
        assert a.assessment_signal == b.assessment_signal
        assert a.performance == b.performance
        assert b.confidence <= a.confidence
        assert b.freshness <= a.freshness
        assert b.signal in (a.signal,S.REFRESH_EVIDENCE)
        if b.mastery_status == MasteryStatus.CONFIRMED:
            assert a.mastery_status == MasteryStatus.CONFIRMED
        assert (b.signal == S.MAINTAIN) == (b.mastery_status == MasteryStatus.CONFIRMED)


def test_linked_final_audit_grade_can_arrive_after_completion_but_not_after_as_of():
    completed = NOW-timedelta(days=8)
    audit = [row(i,0,age=8,received_age=7,audit_observation=True) for i in range(1,5)]
    pending = score(audit,as_of=completed,audit_completed_at=completed)
    assert pending.performance is None
    practice = batch(12,1,id0=5)
    result = score(audit+practice,audit_completed_at=completed)
    assert result.signal == S.VERIFY_PROGRESS
    assert result.baseline_performance == 0
    assert result.baseline_ready


def test_expiring_old_errors_cannot_restore_lost_confirmation_without_new_grade():
    history = batch(40,1,age=20,per=4)
    history += [row(i,1,age=13) for i in range(41,49)]
    history += [row(49,0,age=12),row(50,0,age=12)]
    history += [row(51,1,age=1),row(52,1,age=1),row(53,1),row(54,1)]
    first = score(history)
    interrupted = score(history,as_of=NOW+timedelta(days=2))
    later = score(history,as_of=NOW+timedelta(days=3))
    assert first.signal == S.MAINTAIN
    assert interrupted.signal == S.REFRESH_EVIDENCE
    assert later.recent_performance == 100
    assert later.signal == S.REFRESH_EVIDENCE
    assert later.mastery_status == MasteryStatus.DEVELOPING
    assert later.decision_reason == "mastery_reconfirmation_required"
    assert "assessment_required" in later.mastery_blockers
    fresh = replace(row(55,1),submitted_at=NOW+timedelta(days=3),received_at=NOW+timedelta(days=3))
    confirmed = score([*history,fresh],as_of=NOW+timedelta(days=3))
    assert confirmed.signal == S.MAINTAIN


def test_concentrated_low_audit_does_not_mask_independent_strong_practice():
    audit = batch(100,0,age=8,mode="audit",group="one-audit-stimulus")
    practice = batch(6,1,id0=101)
    a = score(audit+practice,audit_completed_at=NOW-timedelta(days=8))
    assert a.baseline_kind == "completed_audit"
    assert not a.baseline_ready
    assert a.performance < 10 and a.comparison_performance == 100
    assert a.signal == S.COLLECT_EVIDENCE
