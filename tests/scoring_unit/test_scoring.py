from dataclasses import FrozenInstanceError, replace
from datetime import datetime, timedelta, timezone
from itertools import product
import json
import random
import unittest

from backend.app.scoring import (
    Assistance, AttemptEvidence, DEFAULT_CONFIG, DiagnosticSignal, MasteryStatus,
    Position, ScoringConfig, Status, TASK_SPECS, calculate_profile,
)

NOW = datetime(2026, 12, 20, 12, tzinfo=timezone.utc)
SKILL = "grammar_20_28"

def event(i=1, score=1, age=0, **kw):
    kind = kw.pop("task_type", SKILL)
    spec = TASK_SPECS[kind]
    at = NOW - timedelta(days=age)
    fields = dict(user_id=1, attempt_id=i, task_id=i, exam_number=spec.numbers[0],
                  task_type=kind, content_key=f"c{i}", group_key=f"g{i}",
                  submitted_at=at, received_at=at)
    if spec.criteria:
        fields["criteria"] = tuple(spec.criteria if score else (0,) * len(spec.criteria))
    else:
        fields["positions"] = (Position(1, score),)
    fields.update(kw)
    return AttemptEvidence(**fields)

def profile(events=(), **kw):
    return calculate_profile(1, events, as_of=kw.pop("as_of", NOW), **kw)

def calc(events=(), skill=SKILL, **kw):
    return profile(events, **kw).by_skill[skill]

def distributed(score=1, start=0, days=8, per_day=3, **kwargs):
    return [event(i+1, score=score, age=start+i//per_day, **kwargs)
            for i in range(days*per_day)]


class InputValidation(unittest.TestCase):
    def test_all_11_types(self):
        for kind,spec in TASK_SPECS.items():
            with self.subTest(kind=kind):
                ev = event(task_type=kind)
                result = calc([ev], kind)
                self.assertEqual(result.performance, 100)
                self.assertLess(result.confidence, 100)
                self.assertEqual(ev.spec, spec)

    def test_all_exam_numbers_and_oral_alias(self):
        for kind,spec in TASK_SPECS.items():
            for n in spec.numbers:
                self.assertEqual(event(task_type=kind, exam_number=n).exam_number, n)
        for i in (1,2,3):
            self.assertEqual(event(task_type=f"speaking_{i}", exam_number=i).exam_number, i+35)

    def test_wrong_type_number(self):
        for kind, spec in TASK_SPECS.items():
            with self.subTest(kind=kind), self.assertRaises(ValueError):
                event(task_type=kind, exam_number=99)

    def test_unknown_type(self):
        with self.assertRaises(ValueError):
            replace(event(), task_type="unknown")

    def test_invalid_integer_ids(self):
        for key,value in product(("user_id","attempt_id","task_id","revision","exam_number"), (0,-1,True,1.3)):
            with self.subTest(key=key,value=value), self.assertRaises(ValueError):
                event(**{key:value})

    def test_empty_key(self):
        for key in ("content_key","group_key","content_version"):
            with self.assertRaises(ValueError): event(**{key:" "})

    def test_aware_dates(self):
        with self.assertRaises(ValueError):
            event(submitted_at=NOW.replace(tzinfo=None))

    def test_eval_precedes_response(self):
        with self.assertRaises(ValueError):
            event(received_at=NOW-timedelta(seconds=1))

    def test_bad_positions(self):
        for pos,score in ((0,1),(True,1),(1,2),(1,-1),(1,True),(1,0.5)):
            with self.subTest(pos=pos,score=score),self.assertRaises(ValueError):
                Position(pos,score)

    def test_duplicate_positions(self):
        with self.assertRaises(ValueError):
            event(task_type="listening_5", positions=(Position(1,0), Position(1,1)))

    def test_out_of_range_position(self):
        with self.assertRaises(ValueError):
            event(task_type="reading_12",positions=(Position(7,1),))

    def test_mutable_positions_rejected(self):
        with self.assertRaises(ValueError):
            event(positions=[Position(1,1)])

    def test_wrong_status(self):
        with self.assertRaises(ValueError):
            event(status="foo")

    def test_unknown_mode(self):
        with self.assertRaises(ValueError):
            event(mode="foo")

    def test_assistance_values(self):
        with self.assertRaises(ValueError):
            event(assistance="foo")

    def test_duplicate_tags(self):
        with self.assertRaises(ValueError):
            event(error_tags=("tense","tense"))

    def test_bad_difficulty_duration(self):
        for k,v in (("difficulty",float("nan")),("difficulty",1.01),
                    ("difficulty",True),("duration_seconds",float("inf")),("duration_seconds",-1)):
            with self.subTest(k=k,v=v),self.assertRaises(ValueError):
                event(**{k:v})

    def test_invalid_rubric_length_max(self):
        for c in ((3,2,3), (4,2,3,2),(3,2,-1,2),(True,2,3,2),(3,2,None,2)):
            with self.subTest(c=c),self.assertRaises(ValueError):
                event(task_type="writing_35", criteria=c)

    def test_closed_cannot_have_criteria(self):
        with self.assertRaises(ValueError):
            event(criteria=(1,))

    def test_pending_cannot_include_score(self):
        with self.assertRaises(ValueError):
            event(status=Status.PENDING)

    def test_substantive_required(self):
        with self.assertRaises(ValueError):
            event(substantive=False)

    def test_max_score_by_type(self):
        self.assertEqual([s.max_score for s in TASK_SPECS.values()], [1,5,1,6,1,1,1,10,2,6,7])


class MathBehavior(unittest.TestCase):
    def test_no_data(self):
        p=profile()
        self.assertEqual(len(p.skills),11)
        for s in p.skills:
            self.assertIsNone(s.performance)
            self.assertEqual(s.confidence,0)
            self.assertEqual(s.mastery_status,MasteryStatus.UNASSESSED)
            self.assertIsNone(s.stability)
            self.assertIsNone(s.trend_pp)
            self.assertFalse(s.sufficient_evidence)

    def test_three_of_three(self):
        s=calc([event(i) for i in range(1,4)])
        self.assertEqual(s.performance,100)
        self.assertAlmostEqual(s.confidence,22.2222,places=4)
        self.assertEqual(s.mastery_status, MasteryStatus.INSUFFICIENT_EVIDENCE)
        self.assertEqual(s.signal, DiagnosticSignal.COLLECT_EVIDENCE)

    def test_one_day_never_mastered(self):
        s=calc([event(i) for i in range(1,101)])
        self.assertEqual(s.performance,100)
        self.assertLessEqual(s.effective_tasks,4)
        self.assertEqual(s.distinct_days,1)
        self.assertNotEqual(s.mastery_status, MasteryStatus.CONFIRMED)

    def test_wrong_is_real_evidence(self):
        s=calc([event(score=0)])
        self.assertEqual(s.performance,0)
        self.assertGreater(s.confidence,0)
        self.assertEqual(s.signal, DiagnosticSignal.COLLECT_EVIDENCE)

    def test_three_mixed(self):
        s=calc([event(1),event(2),event(3,score=0)])
        self.assertAlmostEqual(s.performance,66.6667,places=4)

    def test_partial_5(self):
        ev=event(task_type="listening_5",positions=(Position(1,1),Position(2,1)))
        s=calc([ev],"listening_5")
        self.assertEqual(s.performance,100)
        self.assertAlmostEqual(s.effective_tasks,0.4)
        self.assertEqual(ev.official_score,2)
        self.assertEqual(ev.measured_max,2)

    def test_partial_12_wrong(self):
        ev=event(task_type="reading_12", positions=(Position(1,0),Position(2,1)))
        s=calc([ev],"reading_12")
        self.assertEqual(s.performance,50)
        self.assertAlmostEqual(s.effective_tasks,1/3,places=5)

    def test_full_writing_criteria(self):
        ev=event(task_type="writing_35",criteria=(2,2,2,1))
        s=calc([ev],"writing_35")
        self.assertEqual(s.performance,70)
        self.assertEqual(s.effective_tasks,1)
        self.assertEqual(ev.official_score,7)

    def test_writing_gate_distinguishes_diagnostic(self):
        ev=event(task_type="writing_35",criteria=(0,2,2,2))
        self.assertEqual(ev.official_score,0)
        self.assertEqual(calc([ev],"writing_35").performance,60)

    def test_gate_unmeasured(self):
        ev=event(task_type="speaking_3",criteria=(0,None,None))
        s=calc([ev],"speaking_3")
        self.assertEqual(ev.official_score,0)
        self.assertEqual(s.performance,0)
        self.assertAlmostEqual(s.effective_tasks,3/7,places=5)

    def test_interview_partial_positions(self):
        ev=event(task_type="speaking_2",positions=(Position(1,1),Position(2,0),Position(3,1)))
        self.assertEqual(ev.official_score,2)
        s=calc([ev],"speaking_2")
        self.assertAlmostEqual(s.performance,66.6667,places=4)
        self.assertEqual(s.effective_tasks,.5)

    def test_shared_group_cap(self):
        s=calc([event(i,group_key="shared") for i in range(1,15)])
        self.assertEqual(s.effective_tasks,2)
        self.assertEqual(s.distinct_groups,1)

    def test_shared_group_cap_across_days(self):
        s=calc([event(i,age=i,group_key="shared") for i in range(1,15)])
        self.assertLess(s.effective_tasks,2)
        self.assertEqual(s.distinct_groups,1)

    def test_stale_evidence_half_life(self):
        fresh=calc([event()])
        old=calc([event(age=45)])
        self.assertEqual(old.performance,fresh.performance)
        self.assertEqual(old.effective_tasks,.5)
        self.assertLess(old.confidence,fresh.confidence)

    def test_no_mode_penalty(self):
        for mode in ("audit","daily","training","free_practice","mock_exam"):
            self.assertEqual(calc([event(mode=mode)]).effective_tasks,1)

    def test_metadata_no_unvalidated_penalty(self):
        a=calc([event(duration_seconds=3,difficulty=.1)])
        b=calc([event(duration_seconds=300,difficulty=.9)])
        self.assertEqual(a.performance,b.performance)
        self.assertEqual(a.confidence,b.confidence)

    def test_distributed_perfect_confirms(self):
        s=calc(distributed())
        self.assertEqual(s.performance,100)
        self.assertEqual(s.confidence,100)
        self.assertEqual(s.mastery_status,MasteryStatus.CONFIRMED)
        self.assertEqual(s.signal,DiagnosticSignal.MAINTAIN)

    def test_distributed_wrong_stable_not_mastered(self):
        s=calc(distributed(score=0))
        self.assertEqual(s.performance,0)
        self.assertEqual(s.confidence,100)
        self.assertEqual(s.stability,100)
        self.assertEqual(s.mastery_status,MasteryStatus.DEVELOPING)

    def test_mastery_decays_without_new_data(self):
        rows=distributed()
        before=calc(rows)
        later=calc(rows,as_of=NOW+timedelta(days=120))
        self.assertEqual(before.mastery_status,MasteryStatus.CONFIRMED)
        self.assertNotEqual(later.mastery_status,MasteryStatus.CONFIRMED)
        self.assertLess(later.confidence,before.confidence)

    def test_two_days_trend_unknown(self):
        s=calc([event(1,age=1,score=0),event(2)])
        self.assertIsNone(s.trend_pp)
        self.assertIsNone(s.stability)

    def test_positive_trend(self):
        s=calc([event(i+1,age=7-i,score=int(i>=4)) for i in range(8)])
        self.assertEqual(s.trend_pp,100)
        self.assertLess(s.stability,30)

    def test_negative_trend(self):
        s=calc([event(i+1,age=7-i,score=int(i<4)) for i in range(8)])
        self.assertEqual(s.trend_pp,-100)

    def test_stability_one_day_unknown(self):
        self.assertIsNone(calc([event(1),event(2)]).stability)

    def test_recent_errors_block(self):
        s=calc(distributed(error_tags=("tense",)))
        self.assertIn("tense",s.repeated_errors)
        self.assertIn("recurring_errors",s.mastery_blockers)
        self.assertNotEqual(s.mastery_status,MasteryStatus.CONFIRMED)

    def test_same_group_errors_not_recurring(self):
        s=calc([event(1,error_tags=("tense",),group_key="g"),event(2,error_tags=("tense",),group_key="g")])
        self.assertEqual(s.repeated_errors,())
        self.assertEqual(dict(s.error_counts)["tense"],2)

    def test_study_day_offset(self):
        a=event(1,submitted_at=NOW.replace(hour=20)-timedelta(days=1),
                received_at=NOW.replace(hour=20)-timedelta(days=1))
        b=event(2,submitted_at=NOW.replace(hour=22)-timedelta(days=1),
                received_at=NOW.replace(hour=22)-timedelta(days=1))
        self.assertEqual(calc([a,b]).distinct_days,2)

    def test_config_immutable_and_versioned(self):
        with self.assertRaises(FrozenInstanceError):
            DEFAULT_CONFIG.daily_cap=5
        a=profile()
        b=profile(config=ScoringConfig(daily_cap=5))
        self.assertNotEqual(a.policy_id,b.policy_id)

    def test_invalid_config(self):
        for kw in (dict(half_life_days=0),dict(min_days=1),dict(mastery_accuracy=2),
                   dict(daily_cap=float("nan")),dict(min_recent_days=1)):
            with self.subTest(kw=kw),self.assertRaises(ValueError): ScoringConfig(**kw)


class DedupAndRevision(unittest.TestCase):
    def test_exact_delivery_duplicate(self):
        a=event()
        self.assertEqual(calc([a,a]),calc([a]))

    def test_conflicting_same_revision(self):
        a=event()
        with self.assertRaises(ValueError):
            calc([a,replace(a,positions=(Position(1,0),))])

    def test_repeated_content_not_counted(self):
        a=event(1,score=0,age=1)
        b=event(2,content_key=a.content_key,group_key=a.group_key,score=1)
        s=calc([b,a])
        self.assertEqual(s.performance,0)
        self.assertEqual(s.evidence_count,1)
        self.assertEqual(dict(s.exclusions)["repeat"],1)

    def test_content_version_not_new_evidence(self):
        a=event(1,score=0)
        b=event(2,content_key=a.content_key,group_key=a.group_key,content_version="2")
        self.assertEqual(calc([a,b]).performance,0)

    def test_different_group_same_content_rejected(self):
        a=event(1)
        b=event(2,content_key=a.content_key)
        with self.assertRaises(ValueError):calc([a,b])

    def test_cross_type_same_content_rejected(self):
        a=event(1)
        b=event(2,task_type="reading_12",content_key=a.content_key,group_key=a.group_key)
        with self.assertRaises(ValueError):calc([a,b])

    def test_assisted_not_evidence(self):
        for help in (Assistance.ASSISTED,Assistance.SOLUTION_SEEN):
            a=event(assistance=help)
            self.assertIsNone(calc([a]).performance)
            self.assertEqual(dict(calc([a]).exclusions)[help.value],1)

    def test_assisted_first_blocks_repeat(self):
        a=event(1,age=1,assistance=Assistance.SOLUTION_SEEN)
        b=event(2,content_key=a.content_key,group_key=a.group_key)
        self.assertIsNone(calc([a,b]).performance)

    def test_unknown_neutral(self):
        a=calc([event(assistance=Assistance.UNKNOWN)])
        b=calc([event(assistance=Assistance.INDEPENDENT)])
        self.assertEqual(a.performance,b.performance)
        self.assertEqual(a.confidence,b.confidence)
        self.assertEqual(a.unknown_assistance_count,1)
        self.assertEqual(b.independent_count,1)

    def test_empty_retry_allowed(self):
        a=event(1,age=1,status=Status.SKIPPED,substantive=False,positions=())
        b=event(2,content_key=a.content_key,group_key=a.group_key)
        self.assertEqual(calc([a,b]).performance,100)

    def test_technical_retry_without_response(self):
        a=event(1,age=1,status=Status.TECHNICAL_FAILURE,substantive=False,positions=())
        b=event(2,content_key=a.content_key,group_key=a.group_key)
        self.assertEqual(calc([a,b]).performance,100)

    def test_technical_after_substantive_not_novel(self):
        a=event(1,age=1,status=Status.TECHNICAL_FAILURE,positions=())
        b=event(2,content_key=a.content_key,group_key=a.group_key)
        self.assertIsNone(calc([a,b]).performance)

    def test_unreliable_no_evidence(self):
        s=calc([event(status=Status.UNRELIABLE,positions=())])
        self.assertIsNone(s.performance)

    def test_pending_then_revision(self):
        a=event(1,age=2,task_type="writing_35",status=Status.PENDING,criteria=())
        b=replace(a,revision=2,status=Status.GRADED,criteria=(3,2,3,2),received_at=NOW)
        self.assertIsNone(calc([a,b],"writing_35",as_of=NOW-timedelta(days=1)).performance)
        self.assertEqual(calc([a,b],"writing_35").performance,100)
        self.assertLess(calc([a,b],"writing_35").effective_tasks,1)

    def test_pending_first_reserves_novelty(self):
        a=event(1,age=2,status=Status.PENDING,positions=())
        b=event(2,content_key=a.content_key,group_key=a.group_key)
        self.assertIsNone(calc([a,b]).performance)

    def test_late_revision_replaces_not_appends(self):
        a=event(1,age=2,score=0)
        b=replace(a,revision=2,received_at=NOW,positions=(Position(1,1),))
        s=calc([b,a,b])
        self.assertEqual(s.performance,100)
        self.assertEqual(s.evidence_count,1)

    def test_revision_invalidated(self):
        a=event(1,age=2)
        b=replace(a,revision=2,received_at=NOW,status=Status.UNRELIABLE,positions=())
        self.assertIsNone(calc([a,b]).performance)

    def test_revision_identity_immutable(self):
        a=event(1,age=2)
        for field,value in (("task_id",99),("content_key","other"),("group_key","new"),("mode","audit"),
                            ("assistance",Assistance.ASSISTED),("content_version","new")):
            with self.subTest(field=field),self.assertRaises(ValueError):
                calc([a,replace(a,revision=2,received_at=NOW,**{field:value})])

    def test_revision_time_order(self):
        a=event(1,age=2)
        b=replace(a,received_at=NOW)
        c=replace(a,revision=2)
        with self.assertRaises(ValueError):calc([b,c])

    def test_cross_user_rejected(self):
        with self.assertRaises(ValueError):calc([event(user_id=2)])

    def test_other_skill_isolated(self):
        a=event(1,score=0)
        b=event(2,task_type="reading_12")
        self.assertEqual(calc([a,b]).performance,0)
        self.assertEqual(calc([a,b],"reading_12").performance,100)

    def test_profile_is_frozen(self):
        p=profile([event()])
        with self.assertRaises(FrozenInstanceError):p.user_id=2
        with self.assertRaises(TypeError):p.by_skill[SKILL]=None
        with self.assertRaises(FrozenInstanceError):p.skills[0].confidence=100

    def test_determinism(self):
        rows=distributed()
        expected=profile(rows)
        random.Random(42).shuffle(rows)
        self.assertEqual(profile(rows),expected)
        json.dumps(expected.to_dict(),allow_nan=False)

    def test_random_invariants(self):
        rng=random.Random(2)
        for _ in range(100):
            rows=[event(i+1,score=rng.randrange(2),age=rng.randrange(150),
                        group_key=str(rng.randrange(10))) for i in range(rng.randrange(1,60))]
            s=calc(rows)
            self.assertTrue(0<=s.performance<=100)
            self.assertTrue(0<=s.confidence<=100)
            self.assertTrue(s.stability is None or 0<=s.stability<=100)
            self.assertTrue(s.trend_pp is None or -100<=s.trend_pp<=100)
            self.assertTrue(s.mastery_status!=MasteryStatus.CONFIRMED or not s.mastery_blockers)



class RegressionEdgeCases(unittest.TestCase):
    def test_spacing_not_just_number_of_days(self):
        rows=[event(i+1,age=i//4) for i in range(16)]
        s=calc(rows)
        self.assertGreaterEqual(s.distinct_days,4)
        self.assertLess(s.span_days,7)
        self.assertIn("spacing",s.mastery_blockers)
        self.assertNotEqual(s.mastery_status,MasteryStatus.CONFIRMED)

    def test_recent_accuracy_prevents_confirmation(self):
        rows=[event(i+1,age=20+i//3) for i in range(60)]
        rows += [event(61+i,score=0,age=i//3) for i in range(6)]
        s=calc(rows)
        self.assertTrue(s.sufficient_evidence)
        self.assertLess(s.recent_performance,80)
        self.assertIn("recent_accuracy",s.mastery_blockers)
        self.assertNotEqual(s.mastery_status,MasteryStatus.CONFIRMED)

    def test_enough_old_evidence_but_not_recent(self):
        s=calc(distributed(start=30,days=20))
        self.assertTrue(s.sufficient_evidence)
        self.assertIn("recent_days",s.mastery_blockers)
        self.assertNotEqual(s.mastery_status,MasteryStatus.CONFIRMED)

    def test_no_future_result_in_historical_snapshot(self):
        now=NOW-timedelta(days=1)
        self.assertIsNone(calc([event()],as_of=now).performance)

    def test_partial_score_is_not_full_evidence(self):
        evs=[event(i+1,task_type="reading_12",positions=(Position(1,1),)) for i in range(12)]
        s=calc(evs,"reading_12")
        self.assertEqual(s.performance,100)
        self.assertEqual(s.measured_points,12)
        self.assertAlmostEqual(s.effective_tasks,2)

    def test_group_and_day_cap_combination(self):
        rows=[event(i+1,group_key=f"g{i//4}") for i in range(40)]
        self.assertAlmostEqual(calc(rows).effective_tasks,4)

    def test_timezone_representation_invariant(self):
        a=event()
        b=replace(a,submitted_at=NOW.astimezone(timezone(timedelta(hours=3))),
                  received_at=NOW.astimezone(timezone(timedelta(hours=-5))))
        self.assertEqual(profile([a]),profile([b]))

    def test_json_round_trip(self):
        s=profile(distributed()).to_dict()
        rendered=json.loads(json.dumps(s,allow_nan=False))
        self.assertEqual(rendered["skills"][SKILL]["mastery_status"],"confirmed")
        self.assertEqual(rendered["skills"][SKILL]["performance"],100)
        self.assertTrue(rendered["skills"][SKILL]["sufficient_evidence"])

    def test_old_recurring_error_remains_until_targeted_retest(self):
        rows=distributed()
        rows += [event(101, age=40,error_tags=("tense",)),event(102,age=41,error_tags=("tense",))]
        s=calc(rows)
        self.assertEqual(dict(s.error_counts)["tense"],2)
        self.assertEqual(s.repeated_errors,("tense",))
        self.assertNotEqual(s.mastery_status,MasteryStatus.CONFIRMED)

    def test_late_revision_tied_to_original_study_day(self):
        a=event(1,age=8,task_type="writing_35",status=Status.PENDING,criteria=())
        b=replace(a,revision=2,received_at=NOW,criteria=(3,2,3,2),status=Status.GRADED)
        s=calc([b,a],"writing_35")
        self.assertEqual(s.last_evidence_at,a.submitted_at)
        self.assertAlmostEqual(s.effective_tasks,2**(-8/45),places=5)


if __name__=="__main__":
    unittest.main()
