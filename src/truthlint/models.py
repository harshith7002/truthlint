"""Structured, serialisable data model for everything truthlint produces.

Every finding carries evidence (file + line + excerpt) for each side of a
contradiction, a confidence level, a statement of *how* it was verified and a
fix suggestion. Reports are pure renderings of these models.
"""

from __future__ import annotations

import hashlib
from enum import StrEnum
from typing import Literal

from pydantic import BaseModel, Field


class Severity(StrEnum):
    CRITICAL = "critical"
    HIGH = "high"
    MEDIUM = "medium"
    LOW = "low"
    INFO = "info"

    @property
    def rank(self) -> int:
        return _SEVERITY_RANK[self]


_SEVERITY_RANK = {
    Severity.CRITICAL: 4,
    Severity.HIGH: 3,
    Severity.MEDIUM: 2,
    Severity.LOW: 1,
    Severity.INFO: 0,
}


class Confidence(StrEnum):
    HIGH = "high"
    MEDIUM = "medium"
    LOW = "low"


class Category(StrEnum):
    RUNTIME = "runtime"
    DOCUMENTATION = "documentation"
    CONFIGURATION = "configuration"
    DEPENDENCIES = "dependencies"
    CONTAINERS = "containers"
    CI = "ci"
    BUILD = "build"
    ONBOARDING = "onboarding"


class Location(BaseModel):
    path: str
    line: int | None = None

    def __str__(self) -> str:
        return f"{self.path}:{self.line}" if self.line else self.path


class Evidence(BaseModel):
    """One side of a contradiction: what a specific file says."""

    location: Location
    claim: str
    excerpt: str | None = None


class TextEdit(BaseModel):
    """A reviewable, mechanically-checkable edit.

    ``replace`` swaps ``old`` for ``new`` on ``line`` (falling back to the unique
    line containing ``old`` if lines shifted). ``append`` adds ``new`` as a new
    line at the end of the file. ``create`` writes a new file.
    """

    path: str
    kind: Literal["replace", "append", "create"]
    line: int | None = None
    old: str = ""
    new: str = ""


class FixSuggestion(BaseModel):
    summary: str
    details: str | None = None
    edits: list[TextEdit] = Field(default_factory=list)

    @property
    def automatic(self) -> bool:
        return bool(self.edits)


class Finding(BaseModel):
    id: str
    rule_id: str
    title: str
    message: str
    category: Category
    severity: Severity
    confidence: Confidence
    evidence: list[Evidence]
    verification: str = Field(
        description="How the finding was established (always static analysis - nothing is executed)."
    )
    fix: FixSuggestion

    @property
    def primary(self) -> Location:
        return self.evidence[0].location

    @staticmethod
    def make_id(rule_id: str, fingerprint: str) -> str:
        digest = hashlib.sha1(f"{rule_id}|{fingerprint}".encode()).hexdigest()[:6].upper()
        return f"{rule_id}-{digest}"


class RepoProfile(BaseModel):
    root: str
    file_count: int
    languages: dict[str, int] = Field(default_factory=dict)
    frameworks: list[str] = Field(default_factory=list)
    package_managers: list[str] = Field(default_factory=list)
    build_systems: list[str] = Field(default_factory=list)
    ci_systems: list[str] = Field(default_factory=list)
    containers: list[str] = Field(default_factory=list)
    key_files: dict[str, list[str]] = Field(default_factory=dict)


StepStatus = Literal["verified", "broken", "unverified"]


class OnboardingStep(BaseModel):
    location: Location
    command: str
    status: StepStatus
    reason: str
    finding_id: str | None = None


class OnboardingReport(BaseModel):
    score: int
    grade: str
    setup_docs: list[str] = Field(default_factory=list)
    steps: list[OnboardingStep] = Field(default_factory=list)
    prerequisites_required: list[str] = Field(default_factory=list)
    prerequisites_documented: list[str] = Field(default_factory=list)
    deductions: list[str] = Field(default_factory=list)

    @property
    def counts(self) -> dict[str, int]:
        out = {"verified": 0, "broken": 0, "unverified": 0}
        for step in self.steps:
            out[step.status] += 1
        return out


class Deduction(BaseModel):
    finding_id: str
    rule_id: str
    points: float
    reason: str


class TruthScore(BaseModel):
    score: int
    grade: str
    deductions: list[Deduction] = Field(default_factory=list)
    by_category: dict[str, float] = Field(default_factory=dict)
    explanation: str


class ScanNote(BaseModel):
    """Something truthlint could not analyse (malformed file, unsupported format...)."""

    path: str
    message: str


class ScanResult(BaseModel):
    tool: str = "truthlint"
    version: str
    root: str
    deep: bool
    profile: RepoProfile
    findings: list[Finding]
    truth: TruthScore
    onboarding: OnboardingReport
    notes: list[ScanNote] = Field(default_factory=list)
    rules_run: list[str] = Field(default_factory=list)
    suppressed: int = 0
    baseline_suppressed: int | None = Field(default=None, exclude=True)

    def find(self, finding_id: str) -> Finding | None:
        wanted = finding_id.strip().upper()
        matches = [f for f in self.findings if f.id.upper().startswith(wanted)]
        return matches[0] if len(matches) == 1 else None
