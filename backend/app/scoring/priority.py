"""Diagnostic labels only. No scheduling, forecast, task selection, or prioritization algorithm."""
from enum import StrEnum

class MasteryStatus(StrEnum):
    UNASSESSED = "unassessed"
    INSUFFICIENT_EVIDENCE = "insufficient_evidence"
    DEVELOPING = "developing"
    CONFIRMED = "confirmed"

class DiagnosticSignal(StrEnum):
    COLLECT_EVIDENCE = "collect_evidence"
    IMPROVE_SKILL = "improve_skill"
    MAINTAIN = "maintain"


def diagnostic_signal(performance: float | None, status: MasteryStatus,
                      accuracy_target: float, *, ready: bool = False,
                      balanced_performance: float | None = None) -> DiagnosticSignal:
    if status is MasteryStatus.CONFIRMED:
        return DiagnosticSignal.MAINTAIN
    if (ready and performance is not None and balanced_performance is not None
            and performance < accuracy_target and balanced_performance < accuracy_target):
        return DiagnosticSignal.IMPROVE_SKILL
    return DiagnosticSignal.COLLECT_EVIDENCE
