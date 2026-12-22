"""Reproducible sample profiles and local pure-core timing (no database)."""
import json
from datetime import datetime, timedelta, timezone
from statistics import median
from time import perf_counter

from backend.app.scoring import Assistance, AttemptEvidence, Position, calculate_profile

NOW = datetime(2026, 12, 20, 12, tzinfo=timezone.utc)
SKILL = "grammar_20_28"

def event(i, score=1, age=0, group=None, content=None, **kw):
    at = NOW - timedelta(days=age)
    data = dict(user_id=1, attempt_id=i, task_id=i, exam_number=20,
                task_type=SKILL, content_key=content or f"c{i}", group_key=group or f"g{i}",
                submitted_at=at, received_at=at, positions=(Position(1,score),),
                assistance=Assistance.INDEPENDENT)
    data.update(kw)
    return AttemptEvidence(**data)


def calc(rows, as_of=NOW):
    return calculate_profile(1, rows, as_of=as_of).to_dict()["skills"][SKILL]


def main():
    distributed = [event(i+1, age=i//3) for i in range(24)]
    scenarios = [
        ("no_data", [], NOW),
        ("three_correct_one_day", [event(i+1) for i in range(3)], NOW),
        ("thirty_correct_one_day", [event(i+1) for i in range(30)], NOW),
        ("three_correct_one_group", [event(i+1, group="shared") for i in range(3)], NOW),
        ("first_wrong_then_same_correct", [event(1,0,1,group="same",content="same"),
                                          event(2,1,0,group="same",content="same")], NOW),
        ("24_correct_eight_days", distributed, NOW),
        ("24_wrong_eight_days", [event(i+1,0,age=i//3) for i in range(24)], NOW),
        ("mixed_18_correct_6_wrong", [event(i+1,int(i>=6),age=i//3) for i in range(24)], NOW),
        ("24_correct_120_days_later", distributed, NOW+timedelta(days=120)),
    ]
    outputs = {}
    for name,rows,as_of in scenarios:
        outputs[name] = calc(rows, as_of)
    print(json.dumps(outputs, indent=2, ensure_ascii=False))
    sample = [event(i+1, score=int(i%4!=0), age=i%90) for i in range(10_000)]
    times=[]
    for _ in range(5):
        start=perf_counter()
        calculate_profile(1, sample, as_of=NOW)
        times.append((perf_counter()-start)*1000)
    print(f"\nPure-core benchmark, 10,000 snapshots, 5 runs: median {median(times):.2f} ms")

if __name__ == "__main__":
    main()
