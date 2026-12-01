"""Typed models and status definitions for benchmark runs."""

from dataclasses import asdict, dataclass, field
from enum import Enum
from typing import Any


class AttemptStatus(str, Enum):
    COMPLETED = "COMPLETED"
    QUOTA_STOP = "QUOTA_STOP"
    ERROR = "ERROR"
    TIMEOUT = "TIMEOUT"
    UNATTEMPTED = "UNATTEMPTED"


TERMINAL_HALT_STATUSES = {AttemptStatus.QUOTA_STOP}
RETRYABLE_STATUSES = {AttemptStatus.ERROR, AttemptStatus.TIMEOUT}


@dataclass(frozen=True)
class ParsedFinding:
    """Normalized defect or observation extracted from a provider review."""

    finding_id: str
    title: str
    body: str
    file: str | None = None
    line: int | None = None
    severity: str = "medium"
    is_defect_claim: bool = True
    comment_url: str | None = None
    raw_comment_id: str | None = None

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


@dataclass(frozen=True)
class NormalizedReview:
    """Normalized provider output for one (provider, case, attempt)."""

    provider: str
    case_id: str
    context: str
    attempt: int
    pr_url: str | None = None
    comment_urls: list[str] = field(default_factory=list)
    review_url: str | None = None
    model_or_plan: str | None = None
    findings: list[ParsedFinding] = field(default_factory=list)
    summary_text: str = ""
    raw_payload: dict[str, Any] = field(default_factory=dict)

    def to_dict(self) -> dict[str, Any]:
        data = asdict(self)
        data["findings"] = [f.to_dict() for f in self.findings]
        return data


@dataclass
class AttemptRecord:
    """Crash-safe state record for one (provider, case, attempt) execution."""

    provider: str
    case_id: str
    context: str
    attempt: int
    status: str = AttemptStatus.UNATTEMPTED.value
    retries_used: int = 0
    started_at: str | None = None
    finished_at: str | None = None
    base_commit: str | None = None
    head_commit: str | None = None
    pr_url: str | None = None
    comment_urls: list[str] = field(default_factory=list)
    error_message: str | None = None
    artifact_dir: str | None = None
    score_summary: dict[str, Any] | None = None

    def key(self) -> str:
        return f"{self.provider}:{self.case_id}:{self.context}:attempt-{self.attempt}"

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> "AttemptRecord":
        return cls(**data)
