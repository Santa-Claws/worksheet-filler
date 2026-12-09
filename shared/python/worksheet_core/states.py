from __future__ import annotations

from enum import StrEnum


class JobState(StrEnum):
    UPLOADED = "UPLOADED"
    PARSED = "PARSED"
    NEEDS_MAPPING_REVIEW = "NEEDS_MAPPING_REVIEW"
    ANSWERING = "ANSWERING"
    NEEDS_ANSWER_REVIEW = "NEEDS_ANSWER_REVIEW"
    APPROVED = "APPROVED"
    DOCX_READY = "DOCX_READY"
    BROWSER_WRITING = "BROWSER_WRITING"
    COMPLETED = "COMPLETED"
    NEEDS_LOGIN = "NEEDS_LOGIN"
    NEEDS_TARGET_REVIEW = "NEEDS_TARGET_REVIEW"
    PAUSED = "PAUSED"
    FAILED = "FAILED"
    CANCELLED = "CANCELLED"


_ALLOWED: dict[JobState, set[JobState]] = {
    JobState.UPLOADED: {JobState.PARSED, JobState.FAILED, JobState.CANCELLED},
    JobState.PARSED: {JobState.NEEDS_MAPPING_REVIEW, JobState.ANSWERING, JobState.CANCELLED},
    JobState.NEEDS_MAPPING_REVIEW: {JobState.ANSWERING, JobState.CANCELLED},
    JobState.ANSWERING: {JobState.NEEDS_ANSWER_REVIEW, JobState.FAILED, JobState.CANCELLED},
    JobState.NEEDS_ANSWER_REVIEW: {JobState.APPROVED, JobState.ANSWERING, JobState.CANCELLED},
    JobState.APPROVED: {JobState.DOCX_READY, JobState.BROWSER_WRITING, JobState.CANCELLED},
    JobState.DOCX_READY: {JobState.BROWSER_WRITING, JobState.COMPLETED, JobState.CANCELLED},
    JobState.BROWSER_WRITING: {JobState.COMPLETED, JobState.NEEDS_LOGIN, JobState.NEEDS_TARGET_REVIEW, JobState.PAUSED, JobState.FAILED, JobState.CANCELLED},
    JobState.PAUSED: {JobState.BROWSER_WRITING, JobState.CANCELLED},
    JobState.NEEDS_LOGIN: {JobState.BROWSER_WRITING, JobState.CANCELLED},
    JobState.NEEDS_TARGET_REVIEW: {JobState.BROWSER_WRITING, JobState.CANCELLED},
    JobState.FAILED: {JobState.ANSWERING},
    # Only the durable resume path may use this edge, after checking the prior
    # operation stopped; the browser handler then inspects exact document text.
    JobState.CANCELLED: {JobState.BROWSER_WRITING},
    JobState.COMPLETED: set(),
}


def transition(current: JobState, target: JobState) -> JobState:
    if target not in _ALLOWED[current]:
        raise ValueError(f"illegal job transition: {current} -> {target}")
    return target
