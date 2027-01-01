"""Unresolved recurring errors, reconstructed from accepted observations."""
from collections import defaultdict, deque
from datetime import timedelta

from .config import ScoringConfig
from .evidence import Assistance, AttemptEvidence


def unresolved_errors(events: list[AttemptEvidence], cfg: ScoringConfig) -> tuple[str, ...]:
    """Two independent error groups within the recent window trigger a block.

    The block cannot expire by the clock or be cleared by unrelated successes.
    Resolution needs fully correct, independent, explicitly tagged tasks in
    new groups over multiple study days. Revisions recompute the history.
    """
    window = timedelta(days=cfg.recent_days)
    offset = timedelta(hours=cfg.study_day_utc_offset_hours)
    errors = defaultdict(deque)
    active: dict[str, set[str]] = {}
    corrections = defaultdict(deque)

    # Submission chronology determines which task can be a retest. A late
    # grade can alter the reconstructed history, but a prior submission cannot
    # retrospectively serve as a later retest.
    for event in sorted(events, key=lambda e: (e.submitted_at, e.attempt_id)):
        at = event.submitted_at
        for tag in event.error_tags:
            if tag in active:
                active[tag].add(event.group_key)
                corrections[tag].clear()
                continue
            history = errors[tag]
            while history and at - history[0][0] > window:
                history.popleft()
            history.append((at, event.group_key))
            groups = {group for _, group in history}
            if len(groups) >= cfg.recurring_error_groups:
                active[tag] = groups
                history.clear()

        if (event.assistance is not Assistance.INDEPENDENT
                or event.accuracy != 1.0 or event.coverage != 1.0):
            continue
        for tag in event.assessed_tags:
            if tag not in active or tag in event.error_tags or event.group_key in active[tag]:
                continue
            proof = corrections[tag]
            while proof and at - proof[0][0] > window:
                proof.popleft()
            proof.append((at, event.group_key))
            if (len({group for _, group in proof}) >= cfg.recurring_error_groups
                    and len({(time + offset).date() for time, _ in proof}) >= cfg.min_recent_days):
                del active[tag]
                proof.clear()
    return tuple(sorted(active))
