"""Regression cases for v2.1: distinguish evidence, knowledge and actions."""
import random

import pytest

from backend.app.scoring import DiagnosticSignal as Signal, MasteryStatus, Status, TASK_SPECS
from test_scoring_invariants_v201 import NOW, row, score


def test_forty_correct_then_two_isolated_errors_keep_mastery():
    rows = [row(i, 1, age=2+(i-1)//4) for i in range(1, 41)]
    values = [score([*rows, *[row(41+j, 0, age=1-j) for j in range(n)]])
              for n in range(3)]
    assert values[0].performance == 100
    assert 94 < values[-1].performance < 96
    assert all(v.confidence == 100 for v in values)
    assert all(v.mastery_status == MasteryStatus.CONFIRMED for v in values)
    assert all(v.signal == Signal.MAINTAIN for v in values)
    assert 80 <= values[-1].stability < values[1].stability < values[0].stability


def test_old_success_then_two_fresh_errors_only_warrants_validation():
    rows = [row(i, 1, age=22+(i-1)//3) for i in range(1,61)]
    a = score([*rows, row(61, 0, age=1), row(62, 0)])
    assert a.performance > 90 and a.recent_performance == 0
    assert a.confidence == 100 and not a.recent_diagnostic_ready
    assert a.signal == Signal.VALIDATE_SKILL
    assert "recent_effective_tasks" in a.mastery_blockers


def test_sustained_fresh_decline_requires_recovery():
    rows = [row(i, 1, age=22+(i-1)//3) for i in range(1,61)]
    a = score([*rows, *[row(i, 0, age=(i-61)//3) for i in range(61,67)]])
    assert a.performance >= 85 and a.balanced_performance >= 85
    assert a.recent_performance == 0 and a.recent_diagnostic_ready
    assert a.signal == Signal.RECOVER_SKILL


def test_real_improvement_is_not_confused_with_historical_weakness():
    rows = [row(i, 0, age=22+(i-1)//3) for i in range(1,61)]
    small = score([*rows, row(61, 1, age=1), row(62, 1)])
    enough = score([*rows, *[row(i, 1, age=(i-61)//3) for i in range(61,79)]])
    assert small.signal == Signal.VALIDATE_SKILL
    assert enough.recent_diagnostic_ready
    assert enough.recent_performance == 100 and enough.performance < 85
    assert enough.signal == Signal.VERIFY_PROGRESS


def test_stale_high_confidence_requests_fresh_calibration():
    rows = [row(i, 1, age=22+(i-1)//3) for i in range(1,61)]
    a = score(rows)
    assert a.performance == a.confidence == 100
    assert a.recent_performance is None and not a.recent_diagnostic_ready
    assert a.signal == Signal.REFRESH_EVIDENCE


def test_raw_and_balanced_disagreement_is_not_diagnosed_as_weakness():
    rows = [row(i, 0, age=2+i//3) for i in range(1,25)]
    rows += [row(i, 1, group="same-stimulus") for i in range(25,1025)]
    a = score(rows)
    assert a.performance > 95 and a.balanced_performance < 50
    assert a.signal == Signal.VALIDATE_SKILL


def test_sufficient_high_performance_with_recurring_error_consolidates():
    rows = [row(i, 1, age=2+(i-1)//4) for i in range(1,41)]
    a = score([*rows, row(41, 0, age=1, error_tags=("tense",)),
               row(42, 0, error_tags=("tense",))])
    assert a.performance > 90 and a.confidence == 100
    assert a.repeated_errors == ("tense",)
    assert a.signal == Signal.CONSOLIDATE_SKILL


def test_stability_is_not_skill_level_and_does_not_infer_from_sparse_days():
    a = score([row(i, 0, age=i) for i in range(1,21)])
    assert a.performance == 0 and a.stability == 100
    assert a.signal == Signal.IMPROVE_SKILL
    b = score([row(i, 1, age=i) for i in range(1,4)])
    assert b.stability is None and b.trend_pp is None


def test_trend_needs_reliable_evidence_in_both_halves():
    sparse = [row(i, 0, age=i+10) for i in range(1,3)]
    dense = [row(i, 1, age=(i-3)//4) for i in range(3,11)]
    assert score([*sparse,*dense]).trend_pp is None
    old = [row(i, 0, age=12+(i-1)//4) for i in range(1,17)]
    new = [row(i, 1, age=(i-17)//4) for i in range(17,33)]
    assert score([*old,*new]).trend_pp == 100


def test_excluded_answers_make_missing_data_explicit():
    rows = [row(1, 0, positions=(), status=Status.PENDING),
            row(2, 0, positions=(), status=Status.TECHNICAL_FAILURE)]
    a = score(rows)
    assert a.performance is None and a.confidence == 0
    assert a.signal == Signal.COLLECT_EVIDENCE
    assert {"no_usable_evidence","excluded_pending","excluded_technical_failure"} <= set(a.evidence_flags)


@pytest.mark.parametrize("seed", range(8))
def test_action_and_measurement_invariants_across_all_skills(seed):
    rng = random.Random(seed)
    for n in range(250):
        skill = rng.choice(tuple(TASK_SPECS))
        spec = TASK_SPECS[skill]
        age_base = rng.choice((0,0,10,20,90))
        accuracy = rng.choice((.1,.5,.75,.9,1.0))
        rows = []
        for i in range(1,rng.randint(1,65)):
            if spec.criteria:
                points = tuple(sum(rng.random()<accuracy for _ in range(m)) for m in spec.criteria)
            else:
                points = sum(rng.random()<accuracy for _ in range(spec.positions))
            rows.append(row(i, points, skill=skill, age=age_base+rng.randrange(35),
                            group=f"g{rng.randrange(25)}"))
        a = score(rows,skill)
        assert 0 <= a.confidence <= 100
        for metric in (a.performance,a.balanced_performance,a.recent_performance,a.stability):
            assert metric is None or 0 <= metric <= 100
        assert (a.signal == Signal.MAINTAIN) == (a.mastery_status == MasteryStatus.CONFIRMED)
        if a.sufficient_evidence:
            assert a.signal != Signal.COLLECT_EVIDENCE
        if a.signal == Signal.RECOVER_SKILL:
            assert a.recent_diagnostic_ready and a.baseline_strong and a.comparison_ready
        if a.signal == Signal.VERIFY_PROGRESS:
            assert a.recent_diagnostic_ready
        if not a.diagnostic_ready:
            assert a.stability is None
        if a.mastery_status == MasteryStatus.CONFIRMED:
            assert not a.mastery_blockers and a.recent_diagnostic_ready


def test_recent_80_percent_does_not_imply_improvement_over_stronger_history():
    old = [row(i, int(i<=13), age=20+(i-1)//3) for i in range(1,16)]
    new = [row(i, int((i-16)%5 != 0), age=(i-16)//5) for i in range(16,26)]
    a = score([*old,*new])
    assert 80 < a.performance < 85 and 80 < a.balanced_performance < 85
    assert a.recent_performance == 80 and a.recent_diagnostic_ready
    assert a.signal == Signal.CONSOLIDATE_SKILL


def test_old_mass_cannot_substitute_for_current_diagnostic_mass():
    old = [row(i, 0, age=91+(i-1)//4, skill="reading_12") for i in range(1,101)]
    new = [row(i, 0, age=i-101, skill="reading_12", measured=1) for i in range(101,103)]
    a = score([*old,*new], "reading_12")
    assert a.effective_tasks > 3 and a.distinct_groups == 2
    assert a.diagnostic_effective_tasks < 1 and not a.diagnostic_ready
    assert a.signal == Signal.REFRESH_EVIDENCE
