"""Freshness is recency of actual evidence, not a proxy for correctness."""
from datetime import timedelta
from math import fsum

import pytest

from backend.app.scoring import Assistance, DiagnosticSignal, ScoringConfig, Status, calculate_profile
from test_scoring_invariants_v201 import NOW, SKILL, row, score


def strong_history():
    return [row(i, 1, age=2+(i-1)//4) for i in range(1, 41)] + [
        row(41, 0, age=1), row(42, 0)]


def test_freshness_decays_immediately_during_pauses_with_saturated_confidence():
    history = strong_history()
    before = score(history)
    next_day = score(history, as_of=NOW+timedelta(days=1))
    later = score(history, as_of=NOW+timedelta(days=30))
    assert before.performance == next_day.performance == later.performance
    assert before.confidence == next_day.confidence == later.confidence == 100
    assert 0 < later.freshness < next_day.freshness < before.freshness < 100
    assert later.freshness == pytest.approx(before.freshness / 2, abs=.0001)
    assert later.signal == DiagnosticSignal.REFRESH_EVIDENCE


@pytest.mark.parametrize("age,expected", [(0,100), (1,97.716), (30,50), (60,25), (120,6.25)])
def test_single_observation_decays_with_configured_half_life(age, expected):
    a = score([row(1, 1, age=age)])
    assert a.freshness == pytest.approx(expected, abs=.001)
    assert a.performance == 100 and not a.recent_diagnostic_ready


def test_one_fresh_answer_cannot_refresh_an_entire_substantial_old_history():
    history = [row(i, 1, age=60+(i-1)//4) for i in range(1, 41)]
    previous = score(history)
    correct = score([*history,row(41, 1)])
    wrong = score([*history,row(41, 0)])
    assert previous.freshness < correct.freshness < 40
    assert correct.freshness == wrong.freshness
    assert not correct.recent_diagnostic_ready
    assert correct.signal != DiagnosticSignal.MAINTAIN


def test_no_usable_evidence_is_not_zero_percent_freshness():
    assert score([]).freshness is None
    rows = [row(1,0,status=Status.PENDING,positions=()),
            row(2,0,assistance=Assistance.ASSISTED)]
    assert score(rows).freshness is None


def test_repeated_content_and_pending_attempts_do_not_refresh_old_evidence():
    old = row(1,1,age=30)
    a = score([old])
    b = score([old, row(2,1,content=old.content_key,group=old.group_key),
               row(3,0,status=Status.PENDING,positions=())])
    assert a.freshness == b.freshness == 50
    assert b.evidence_count == 1


def test_reference_calculation_includes_weights_and_coverage():
    skill = "reading_12"
    # Six full observations share a stimulus (group cap 2), followed by an
    # independent partially measured observation. The latter covers 1/6.
    rows = [row(i,6,skill=skill,age=30,group="old") for i in range(1,7)]
    rows.append(row(7,1,skill=skill,age=0,measured=1))
    w_old = 2 * 2**(-30/45)
    w_new = 1/6
    expected = 100 * (w_old*.5+w_new)/(w_old+w_new)
    assert score(rows,skill).freshness == pytest.approx(expected,abs=.00005)


def test_freshness_uses_daily_cap_not_a_large_same_day_batch():
    old = [row(i,1,age=30+i//4) for i in range(1,41)]
    four = [row(i,1) for i in range(41,45)]
    hundred = [row(i,1) for i in range(41,141)]
    assert score([*old,*four]).freshness == score([*old,*hundred]).freshness


def test_freshness_formula_independent_of_performance_and_direction():
    # Ordinary independent observations; group/day caps are not reached.
    rows = [row(i,i%2,age=i) for i in range(1,11)]
    weights = [2**(-i/45) for i in range(1,11)]
    expected = 100 * fsum(w*2**(-i/30) for i,w in enumerate(weights,1))/fsum(weights)
    assert score(rows).freshness == pytest.approx(expected,abs=.00005)
    assert score(rows).freshness == score([row(i,1,age=i) for i in range(1,11)]).freshness


def test_new_config_version_and_serialized_freshness():
    history = [row(1,1,age=30)]
    a = calculate_profile(1,history,as_of=NOW)
    b = calculate_profile(1,history,as_of=NOW,config=ScoringConfig(freshness_half_life_days=60))
    assert a.model_version == "2.2.0"
    assert a.policy_id != b.policy_id
    assert a.to_dict()["skills"][SKILL]["freshness"] == 50
    assert b.to_dict()["skills"][SKILL]["freshness"] == pytest.approx(70.7107,abs=.0001)


@pytest.mark.parametrize("value", [0,-1,float("nan"),float("inf"),True])
def test_invalid_freshness_half_life(value):
    with pytest.raises(ValueError):
        ScoringConfig(freshness_half_life_days=value)
