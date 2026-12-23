"""Diagnostic actions, not a task scheduler or a calibrated risk prediction."""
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
