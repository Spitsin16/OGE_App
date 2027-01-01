"""Budgeted selection with diminishing returns for more sets of the same kind."""

from collections import Counter, defaultdict

from backend.app.scoring.config import TASK_SPECS

from .policy import Candidate, TaskGroup

# Plan comparisons first maximise utility, then prefer earlier ranked candidates.
Choice = tuple[int, tuple[int, ...]]


def _keep(options: dict, key, value: int, indices: tuple[int, ...]) -> None:
    current = options.get(key)
    if (
        current is None
        or value > current[0]
        or (value == current[0] and indices < current[1])
    ):
        options[key] = (value, indices)


def _bundles(
    candidates: list[Candidate], indices: list[int], minutes: int
) -> dict[int, Choice]:
    """Best subset of each duration for one format. Equal costs can be pruned."""
    is_ai = TASK_SPECS[candidates[indices[0]].group.task_type].ai
    states = {(0, 0): (0, ())}
    by_duration = Counter()
    for index in indices:
        candidate = candidates[index]
        cost = candidate.group.minutes
        limit = 1 if is_ai else minutes // cost
        if by_duration[cost] >= limit:
            continue
        by_duration[cost] += 1
        # Count must be retained until this format is complete, since the
        # next group's incremental value depends on how many are already in it.
        for (used, count), (value, chosen) in list(states.items()):
            if used + cost > minutes or (is_ai and count):
                continue
            # The first set targets the gap. Several more sets of the same
            # format in one sitting give progressively less new practice.
            gain = max(1, candidate.value // (count + 1) ** 2)
            if count == 0:
                gain += candidate.coverage_bonus
            _keep(states, (used + cost, count + 1), value + gain, (*chosen, index))
    bundles = {}
    for (used, _), (value, chosen) in states.items():
        _keep(bundles, used, value, chosen)
    return bundles


def choose_groups(candidates: list[Candidate], minutes: int) -> tuple[TaskGroup, ...]:
    """Optimise the entire session, with no compulsory first group."""
    by_kind = defaultdict(list)
    for index, candidate in enumerate(candidates):
        if candidate.group.minutes <= minutes:
            by_kind[candidate.group.task_type].append(index)

    best: dict[int, Choice] = {0: (0, ())}
    for indices in by_kind.values():
        bundles = _bundles(candidates, indices, minutes)
        updated = {}
        for used, (score, chosen) in best.items():
            for cost, (value, subset) in bundles.items():
                if used + cost <= minutes:
                    _keep(
                        updated,
                        used + cost,
                        score + value,
                        tuple(sorted(chosen + subset)),
                    )
        best = updated

    duration = max(best, key=lambda total: (best[total][0], total))
    return tuple(candidates[i].group for i in best[duration][1])
