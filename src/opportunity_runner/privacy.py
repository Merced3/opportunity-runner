"""Privacy and data-sharing checks for external draft preparation.

Ensures private reflection from personal-context never leaks into external
drafts or submissions without explicit human approval.
"""

from __future__ import annotations

import re
from collections.abc import Sequence
from dataclasses import dataclass, field
from enum import StrEnum
from typing import Any

from opportunity_runner.personal_context_client import (
    PersonalContextRecord,
    PersonalContextSnapshot,
)

PRIVATE_REFLECTION_TAGS: frozenset[str] = frozenset({
    "private",
    "private_reflection",
    "reflection",
    "journal",
    "diary",
    "socratic",
    "therapy",
    "vent",
    "do_not_share",
    "internal_only",
})

PRIVATE_SOURCE_KEYWORDS: tuple[str, ...] = (
    "socratic",
    "journal",
    "diary",
    "private",
    "reflection",
    "therapy",
    "vent",
)

SECRET_PATTERNS: tuple[tuple[str, re.Pattern[str]], ...] = (
    ("api_key_or_token", re.compile(r"\b(?:sk-[A-Za-z0-9]{16,}|ghp_[A-Za-z0-9]{20,})\b")),
    ("ssn_like", re.compile(r"\b\d{3}-\d{2}-\d{4}\b")),
)


class PrivacyClassification(StrEnum):
    """Data-sharing classification for a personal-context record."""

    PUBLIC_SAFE = "public_safe"
    PRIVATE_REFLECTION = "private_reflection"
    RESTRICTED = "restricted"


@dataclass(frozen=True)
class PrivacyFinding:
    """A single privacy/data-sharing finding recorded during draft checks."""

    record_id: str
    source: str
    classification: PrivacyClassification
    reason: str
    disposition: str  # "blocked", "explicitly_approved", "leak_detected"

    def to_dict(self) -> dict[str, Any]:
        return {
            "record_id": self.record_id,
            "source": self.source,
            "classification": self.classification.value,
            "reason": self.reason,
            "disposition": self.disposition,
        }


@dataclass(frozen=True)
class PrivacyCheckResult:
    """Structured result of privacy and data-sharing checks."""

    passed: bool
    allowed_record_ids: list[str] = field(default_factory=list)
    blocked_record_ids: list[str] = field(default_factory=list)
    explicitly_approved_record_ids: list[str] = field(default_factory=list)
    findings: list[PrivacyFinding] = field(default_factory=list)
    warnings: list[str] = field(default_factory=list)

    def to_dict(self) -> dict[str, Any]:
        return {
            "passed": self.passed,
            "allowed_record_ids": list(self.allowed_record_ids),
            "blocked_record_ids": list(self.blocked_record_ids),
            "explicitly_approved_record_ids": list(self.explicitly_approved_record_ids),
            "findings": [f.to_dict() for f in self.findings],
            "warnings": list(self.warnings),
        }


def classify_context_record(record: PersonalContextRecord) -> tuple[PrivacyClassification, str]:
    """Classify a personal-context record for external data-sharing safety."""
    for pattern_name, regex in SECRET_PATTERNS:
        if regex.search(record.content):
            return (
                PrivacyClassification.RESTRICTED,
                f"Content matches restricted secret/PII pattern: {pattern_name}",
            )

    normalized_tags = {tag.strip().lower() for tag in record.tags if tag.strip()}
    matched_tags = sorted(normalized_tags & PRIVATE_REFLECTION_TAGS)
    if matched_tags:
        return (
            PrivacyClassification.PRIVATE_REFLECTION,
            f"Record carries private reflection tag(s): {', '.join(matched_tags)}",
        )

    source_blob = f"{record.source_system} {record.source_name}".lower()
    for keyword in PRIVATE_SOURCE_KEYWORDS:
        if keyword in source_blob:
            source_label = record.source_name or record.source_system
            return (
                PrivacyClassification.PRIVATE_REFLECTION,
                f"Record originates from private reflection source ({source_label})",
            )

    return PrivacyClassification.PUBLIC_SAFE, "Eligible for external draft grounding"


def filter_context_for_external_draft(
    snapshot: PersonalContextSnapshot,
    *,
    explicitly_approved_record_ids: set[str] | None = None,
) -> tuple[list[PersonalContextRecord], list[PersonalContextRecord], PrivacyCheckResult]:
    """Partition personal-context records into allowed and blocked sets.

    - ``RESTRICTED`` records (secrets/PII) are always blocked.
    - ``PRIVATE_REFLECTION`` records are blocked by default unless their exact
      ``record.id`` is present in ``explicitly_approved_record_ids``.
    - ``PUBLIC_SAFE`` records are allowed.
    """
    approved_ids = set(explicitly_approved_record_ids or set())
    allowed: list[PersonalContextRecord] = []
    blocked: list[PersonalContextRecord] = []
    allowed_ids: list[str] = []
    blocked_ids: list[str] = []
    used_approved_ids: list[str] = []
    findings: list[PrivacyFinding] = []
    warnings: list[str] = []

    for record in snapshot.records:
        if record.deleted:
            continue
        classification, reason = classify_context_record(record)
        source_label = record.source_name or record.source_system or "personal-context"

        if classification == PrivacyClassification.RESTRICTED:
            blocked.append(record)
            blocked_ids.append(record.id)
            findings.append(
                PrivacyFinding(
                    record_id=record.id,
                    source=source_label,
                    classification=classification,
                    reason=reason,
                    disposition="blocked",
                )
            )
            if record.id in approved_ids:
                warnings.append(
                    f"Record {record.id} is RESTRICTED and cannot be override-approved "
                    "for external sharing."
                )
            continue

        if classification == PrivacyClassification.PRIVATE_REFLECTION:
            if record.id in approved_ids:
                allowed.append(record)
                allowed_ids.append(record.id)
                used_approved_ids.append(record.id)
                findings.append(
                    PrivacyFinding(
                        record_id=record.id,
                        source=source_label,
                        classification=classification,
                        reason=reason,
                        disposition="explicitly_approved",
                    )
                )
            else:
                blocked.append(record)
                blocked_ids.append(record.id)
                findings.append(
                    PrivacyFinding(
                        record_id=record.id,
                        source=source_label,
                        classification=classification,
                        reason=reason,
                        disposition="blocked",
                    )
                )
            continue

        allowed.append(record)
        allowed_ids.append(record.id)

    result = PrivacyCheckResult(
        passed=True,
        allowed_record_ids=allowed_ids,
        blocked_record_ids=blocked_ids,
        explicitly_approved_record_ids=used_approved_ids,
        findings=findings,
        warnings=warnings,
    )
    return allowed, blocked, result


def verify_draft_has_no_private_leaks(
    draft_text: str,
    blocked_records: Sequence[PersonalContextRecord],
    base_result: PrivacyCheckResult,
) -> PrivacyCheckResult:
    """Defense-in-depth scan verifying blocked private text did not leak into draft_text."""
    normalized_draft = " ".join(draft_text.lower().split())
    leak_findings: list[PrivacyFinding] = list(base_result.findings)
    warnings = list(base_result.warnings)
    passed = base_result.passed

    for pattern_name, regex in SECRET_PATTERNS:
        if regex.search(draft_text):
            passed = False
            leak_findings.append(
                PrivacyFinding(
                    record_id="draft_text",
                    source="generated_draft",
                    classification=PrivacyClassification.RESTRICTED,
                    reason=f"Generated draft contains restricted pattern: {pattern_name}",
                    disposition="leak_detected",
                )
            )

    for record in blocked_records:
        snippet = " ".join(record.content.lower().split()).strip()
        if len(snippet) >= 24 and snippet in normalized_draft:
            passed = False
            leak_findings.append(
                PrivacyFinding(
                    record_id=record.id,
                    source=record.source_name or record.source_system or "personal-context",
                    classification=PrivacyClassification.PRIVATE_REFLECTION,
                    reason="Blocked private reflection text appeared verbatim in external draft",
                    disposition="leak_detected",
                )
            )

    return PrivacyCheckResult(
        passed=passed,
        allowed_record_ids=list(base_result.allowed_record_ids),
        blocked_record_ids=list(base_result.blocked_record_ids),
        explicitly_approved_record_ids=list(base_result.explicitly_approved_record_ids),
        findings=leak_findings,
        warnings=warnings,
    )
