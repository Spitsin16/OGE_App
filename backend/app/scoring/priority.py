"""Diagnostic actions, not a task scheduler or a calibrated risk prediction."""
from collections.abc import Collection
from enum import StrEnum


class MasteryStatus(StrEnum):
    UNASSESSED = "unassessed"
    INSUFFICIENT_EVIDENCE = "insufficient_evidence"
    DEVELOPING = "developing"
    CONFIRMED = "confirmed"


class DiagnosticSignal(StrEnum):
    COLLECT_EVIDENCE = "collect_evidence"
    IMPROVE_SKILL = "improve_skill"
    CONSOLIDATE_SKILL = "consolidate_skill"
    REFRESH_EVIDENCE = "refresh_evidence"
    VALIDATE_SKILL = "validate_skill"
    RECOVER_SKILL = "recover_skill"
    VERIFY_PROGRESS = "verify_progress"
    MAINTAIN = "maintain"


def diagnostic_signal(
    status: MasteryStatus,
    blockers: Collection[str],
    *,
    ready: bool,
    recent_ready: bool,
    sufficient: bool,
    stale: bool,
    recent_improved: bool,
) -> DiagnosticSignal:
    """One deterministic next action, using unrounded threshold decisions.

    The caller retains all blockers. Historical weakness and a recent drop
    are distinct. Small fresh samples may trigger verification, not claims
    of regression or improvement. No ranking or exam prediction is implied.
    """
    b = set(blockers)
    if status is MasteryStatus.CONFIRMED:
        return DiagnosticSignal.MAINTAIN
    if status is MasteryStatus.UNASSESSED:
        return DiagnosticSignal.COLLECT_EVIDENCE
    if stale or (sufficient and "recent_days" in b):
        return DiagnosticSignal.REFRESH_EVIDENCE
    if not ready:
        return (DiagnosticSignal.REFRESH_EVIDENCE if sufficient
                else DiagnosticSignal.COLLECT_EVIDENCE)

    raw_low = "accuracy" in b
    balanced_low = "balanced_accuracy" in b
    if raw_low != balanced_low:
        return DiagnosticSignal.VALIDATE_SKILL

    raw_recent_low = "recent_accuracy" in b
    balanced_recent_low = "balanced_recent_accuracy" in b
    has_recent_days = "recent_days" not in b
    if has_recent_days and raw_recent_low != balanced_recent_low:
        return DiagnosticSignal.VALIDATE_SKILL

    if raw_low and balanced_low:
        if has_recent_days and recent_improved and not raw_recent_low and not balanced_recent_low:
            return (DiagnosticSignal.VERIFY_PROGRESS if recent_ready
                    else DiagnosticSignal.VALIDATE_SKILL)
        return DiagnosticSignal.IMPROVE_SKILL

    if has_recent_days and raw_recent_low and balanced_recent_low:
        return (DiagnosticSignal.RECOVER_SKILL if recent_ready and sufficient
                else DiagnosticSignal.VALIDATE_SKILL)

    if not sufficient:
        return DiagnosticSignal.COLLECT_EVIDENCE
    if not recent_ready:
        return DiagnosticSignal.REFRESH_EVIDENCE
    return DiagnosticSignal.CONSOLIDATE_SKILL
