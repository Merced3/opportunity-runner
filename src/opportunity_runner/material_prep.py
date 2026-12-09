"""Draft material preparation for human-approved opportunities (no external submission).

Generates tailored, opportunity-type-aware draft materials and action plans
grounded in personal-context with explicit provenance and privacy checks.
"""

from __future__ import annotations

import logging
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path
from typing import Any

from opportunity_runner.approval import (
    ExecutionApprovalBoundary,
    PrivacyGateError,
    compute_payload_hash,
)
from opportunity_runner.llm_evaluator import LLMClient, LLMClientError
from opportunity_runner.models import (
    ActionRecord,
    ActionStatus,
    Candidate,
    CandidateStatus,
    ContextProvenance,
    utc_now,
)
from opportunity_runner.personal_context_client import (
    PersonalContextRecord,
    PersonalContextSnapshot,
)
from opportunity_runner.privacy import (
    PrivacyCheckResult,
    filter_context_for_external_draft,
    verify_draft_has_no_private_leaks,
)
from opportunity_runner.review_queue import ReviewTransport
from opportunity_runner.store import OpportunityStore, RecordNotFoundError

logger = logging.getLogger(__name__)

_MATERIAL_PREP_SYSTEM_PROMPT = """\
You are preparing tailored, actionable draft materials for an opportunity that the user has
explicitly accepted for review. Use ONLY the provided public-safe personal context — never invent
credentials or include private reflections.

Respond with a single JSON object:
{
  "sections": {
    "Tailored Highlights / Resume Bullets": "3-5 concrete, tailored bullet points",
    "Concise Pitch / Outreach Draft": "Ready-to-send short pitch, cover note, or form-answer draft",
    "Next-Step Execution Plan": "Concrete immediate steps to take advantage of this opportunity"
  },
  "checklist": ["Verification step 1", "Verification step 2", "Verification step 3"]
}
"""

MATERIAL_KIND_BY_TYPE: dict[str, tuple[str, str]] = {
    "job": ("job_application_notes", "draft_job_application"),
    "freelance": ("freelance_proposal_draft", "draft_freelance_proposal"),
    "grant": ("grant_application_outline", "draft_grant_outline"),
    "event": ("event_rsvp_plan", "draft_event_rsvp"),
    "collaboration": ("collaboration_inquiry_draft", "draft_collaboration_inquiry"),
    "experiment": ("experiment_action_plan", "draft_experiment_plan"),
}


@dataclass(frozen=True)
class PreparedMaterial:
    """Tailored draft material or action plan ready for human inspection."""

    candidate_id: str
    opportunity_type: str
    material_kind: str
    title: str
    sections: dict[str, str]
    checklist: list[str]
    provenance: list[ContextProvenance]
    privacy_check: PrivacyCheckResult
    payload_hash: str
    would_submit_summary: str
    artifact_path: str | None = None
    created_at: datetime = field(default_factory=utc_now)

    def render_markdown(self) -> str:
        """Render the prepared draft as a human-readable Markdown artifact."""
        lines = [
            f"# Prepared Draft: {self.title}",
            "",
            f"- **Candidate ID:** `{self.candidate_id}`",
            f"- **Opportunity Type:** `{self.opportunity_type}`",
            f"- **Material Kind:** `{self.material_kind}`",
            f"- **Payload Hash (SHA-256):** `{self.payload_hash}`",
            f"- **Privacy Check Passed:** `{self.privacy_check.passed}` "
            f"(allowed={len(self.privacy_check.allowed_record_ids)}, "
            f"blocked={len(self.privacy_check.blocked_record_ids)})",
            f"- **Would Submit:** {self.would_submit_summary}",
            "",
            (
                "> **DRAFT ONLY — NOT SUBMITTED.** Requires explicit human approval "
                "before any external action."
            ),
            "",
        ]
        for heading, body in self.sections.items():
            lines.extend([f"## {heading}", "", body.strip(), ""])

        lines.extend(["## Action Checklist", ""])
        for step in self.checklist:
            lines.append(f"- [ ] {step}")
        lines.append("")

        lines.extend(["## Personal-Context Provenance", ""])
        if not self.provenance:
            lines.append("- None (no eligible personal-context records matched).")
        else:
            for item in self.provenance:
                ts = item.observed_at.isoformat() if item.observed_at else "unknown-date"
                lines.append(
                    f"- `{item.source}` (`{item.claim_id}`, {ts}): {item.summary}"
                )
        lines.append("")
        return "\n".join(lines)


def format_draft_inspection_message(
    material: PreparedMaterial,
    action: ActionRecord,
) -> str:
    """Format a concise human-inspection card for discord-hub or another ReviewTransport."""
    short_action = action.id[:8]
    short_cand = material.candidate_id[:8]
    short_hash = material.payload_hash[:12]
    lines = [
        f"**[Draft Ready | {action.status.value}] {material.title}**",
        f"Action: `{short_action}` | Candidate: `{short_cand}` | Kind: `{material.material_kind}`",
        f"Payload Hash: `{short_hash}` | Provenance: {len(material.provenance)} record(s)",
        f"Privacy Check: `{'PASS' if material.privacy_check.passed else 'BLOCKED'}` "
        f"(blocked private records: {len(material.privacy_check.blocked_record_ids)})",
        f"Would Submit: {material.would_submit_summary}",
    ]
    if material.artifact_path:
        lines.append(f"Local Artifact: `{material.artifact_path}`")
    # Include a concise preview of the tailored pitch/plan so the user can review right in Discord
    for heading, body in list(material.sections.items())[:2]:
        preview = " ".join(body.strip().split())
        if len(preview) > 280:
            preview = preview[:277].rstrip() + "..."
        lines.append(f"**{heading}:** {preview}")
    lines.append(
        "_Draft only — nothing has been submitted externally. "
        "Review artifact and approve with payload hash before execution._"
    )
    return "\n".join(lines)


def _extract_grounding_highlights(
    allowed_records: list[PersonalContextRecord],
    snapshot: PersonalContextSnapshot,
) -> tuple[list[str], list[ContextProvenance]]:
    highlights: list[str] = []
    provenance: list[ContextProvenance] = []

    for record in allowed_records[:6]:
        snippet = " ".join(record.content.strip().split())
        if len(snippet) > 180:
            snippet = snippet[:177].rstrip() + "..."
        highlights.append(f"- {snippet} _(source: {record.source_name or record.source_system})_")
        provenance.append(record.to_provenance())

    for name, projection in snapshot.projections.items():
        if name.startswith("private"):
            continue
        provenance.extend(projection.to_provenance())

    return highlights, provenance


def _build_sections_and_checklist(
    candidate: Candidate,
    highlights: list[str],
) -> tuple[dict[str, str], list[str], str]:
    title = candidate.title or "(untitled opportunity)"
    url = candidate.metadata.get("canonical_url") or "(no URL provided)"
    summary = candidate.summary.strip() or "(no summary provided)"
    grounding_block = (
        "\n".join(highlights)
        if highlights
        else (
            "- No public-safe personal-context highlights available; "
            "add manual notes before approval."
        )
    )

    opp_type = candidate.opportunity_type
    if opp_type == "job":
        sections = {
            "Opportunity Overview": f"Role: {title}\nLink: {url}\nSummary: {summary}",
            "Resume Tailoring Notes": grounding_block,
            "Cover Letter / Outreach Draft": (
                f"Hi team,\n\nI came across the {title} role and wanted to share why my background "
                f"aligns with the work. Based on my recent projects:\n{grounding_block}\n\n"
                "Happy to share concrete work samples or discuss how I can help."
            ),
        }
        checklist = [
            "Verify role requirements and compensation/location fit.",
            "Review tailored resume bullets and outreach draft for accuracy.",
            "Confirm no private context leaked into external text.",
            "Explicitly approve ActionRecord before any external submission.",
        ]
        would_submit = f"Job application materials for '{title}' ({url})"
    elif opp_type == "freelance":
        sections = {
            "Opportunity Overview": f"Engagement: {title}\nLink: {url}\nSummary: {summary}",
            "Relevant Experience": grounding_block,
            "Proposal / Inquiry Draft": (
                f"Hello,\n\nI saw your request for {title}. Here is how my experience maps to "
                f"delivering this cleanly:\n{grounding_block}\n\n"
                "If helpful, I can outline scope, timeline, and milestones."
            ),
        }
        checklist = [
            "Confirm scope, rate, and availability.",
            "Review proposal draft and attach portfolio links.",
            "Explicitly approve ActionRecord before sending inquiry.",
        ]
        would_submit = f"Freelance proposal inquiry for '{title}' ({url})"
    elif opp_type == "event":
        sections = {
            "Event Overview": f"Event: {title}\nLink: {url}\nSummary: {summary}",
            "Why Attend / Goals": grounding_block,
            "RSVP / Preparation Plan": (
                f"Prepare registration details for {title} and note topics/people to connect with."
            ),
        }
        checklist = [
            "Check date, location/timezone, and calendar availability.",
            "Confirm registration details and any cost.",
            "Explicitly approve ActionRecord before submitting RSVP.",
        ]
        would_submit = f"Event RSVP registration for '{title}' ({url})"
    else:
        sections = {
            "Opportunity Overview": (
                f"Opportunity: {title}\nType: {opp_type}\nLink: {url}\nSummary: {summary}"
            ),
            "Grounded Context": grounding_block,
            "Draft Inquiry / Action Plan": (
                f"Draft next steps for {title} ({opp_type}), grounded in approved personal context."
            ),
        }
        checklist = [
            "Review opportunity details and personal-context grounding.",
            "Edit draft inquiry or action plan as needed.",
            "Explicitly approve ActionRecord before any external action.",
        ]
        would_submit = f"{opp_type} action/inquiry for '{title}' ({url})"

    return sections, checklist, would_submit


class MaterialPreparer:
    """Prepares grounded draft materials for human-approved candidates."""

    def __init__(
        self,
        store: OpportunityStore,
        *,
        artifacts_dir: Path | None = None,
        llm_client: LLMClient | None = None,
    ) -> None:
        self.store = store
        self.artifacts_dir = artifacts_dir
        self.llm_client = llm_client
        self.boundary = ExecutionApprovalBoundary(store)

    def _maybe_tailor_with_llm(
        self,
        candidate: Candidate,
        highlights: list[str],
        default_sections: dict[str, str],
        default_checklist: list[str],
    ) -> tuple[dict[str, str], list[str]]:
        if self.llm_client is None:
            return default_sections, default_checklist
        latest_eval = self.store.get_latest_evaluation(candidate.id)
        play = latest_eval.actionable_play if latest_eval else ""
        user_prompt = (
            f"Opportunity Title: {candidate.title}\n"
            f"Opportunity Type: {candidate.opportunity_type}\n"
            f"URL: {candidate.metadata.get('canonical_url') or '(none)'}\n"
            f"Summary: {candidate.summary[:1200] if candidate.summary else '(none)'}\n"
            f"Actionable Play: {play or '(none)'}\n\n"
            f"Public-safe Personal Context Highlights:\n"
            + ("\n".join(highlights) if highlights else "(none)")
        )
        try:
            raw = self.llm_client.complete_json(
                system_prompt=_MATERIAL_PREP_SYSTEM_PROMPT,
                user_prompt=user_prompt,
            )
            raw_sections = raw.get("sections")
            raw_checklist = raw.get("checklist")
            if isinstance(raw_sections, dict) and raw_sections:
                sections = {
                    str(k).strip(): str(v).strip()
                    for k, v in raw_sections.items()
                    if str(k).strip() and str(v).strip()
                }
                checklist = (
                    [str(item).strip() for item in raw_checklist if str(item).strip()]
                    if isinstance(raw_checklist, list) and raw_checklist
                    else default_checklist
                )
                if sections:
                    return sections, checklist
        except LLMClientError as exc:
            logger.warning(
                "LLM material prep failed for %s; using deterministic template: %s",
                candidate.id,
                exc,
            )
        return default_sections, default_checklist

    def prepare_for_candidate(
        self,
        candidate_id: str,
        snapshot: PersonalContextSnapshot,
        *,
        explicitly_approved_record_ids: set[str] | None = None,
        adapter_name: str | None = None,
        submit_for_approval: bool = True,
        transport: ReviewTransport | None = None,
    ) -> tuple[PreparedMaterial, ActionRecord]:
        """Generate draft materials and an approval-gated ActionRecord (no external send)."""
        candidate = self.store.get_candidate(candidate_id)
        if candidate is None:
            raise RecordNotFoundError(f"Candidate not found: {candidate_id!r}")
        if candidate.status != CandidateStatus.ACCEPTED:
            raise ValueError(
                f"Candidate {candidate_id!r} must be in status 'accepted' before material "
                f"preparation; current status is {candidate.status.value!r}"
            )

        allowed_records, blocked_records, privacy_result = filter_context_for_external_draft(
            snapshot,
            explicitly_approved_record_ids=explicitly_approved_record_ids,
        )
        highlights, provenance = _extract_grounding_highlights(allowed_records, snapshot)
        default_sections, default_checklist, would_submit = _build_sections_and_checklist(
            candidate, highlights
        )
        sections, checklist = self._maybe_tailor_with_llm(
            candidate,
            highlights,
            default_sections,
            default_checklist,
        )

        combined_text = "\n\n".join(sections.values()) + "\n" + "\n".join(checklist)
        final_privacy = verify_draft_has_no_private_leaks(
            combined_text,
            blocked_records,
            privacy_result,
        )
        if not final_privacy.passed:
            raise PrivacyGateError(
                f"Generated draft for candidate {candidate_id!r} failed privacy leak verification"
            )

        material_kind, action_type = MATERIAL_KIND_BY_TYPE.get(
            candidate.opportunity_type,
            ("action_checklist", "draft_action_plan"),
        )
        submission_payload: dict[str, Any] = {
            "candidate_id": candidate.id,
            "opportunity_type": candidate.opportunity_type,
            "material_kind": material_kind,
            "title": candidate.title,
            "sections": sections,
            "checklist": checklist,
            "would_submit_summary": would_submit,
        }
        payload_hash = compute_payload_hash(submission_payload)

        action = ActionRecord(
            candidate_id=candidate.id,
            adapter_name=adapter_name or f"{candidate.opportunity_type}_execution_adapter",
            action_type=action_type,
            status=ActionStatus.DRAFT,
            payload={
                "submission_payload": submission_payload,
                "payload_hash": payload_hash,
                "would_submit_summary": would_submit,
                "provenance": [p.to_dict() for p in provenance],
                "privacy_check": final_privacy.to_dict(),
                "artifact_path": None,
            },
        )

        material = PreparedMaterial(
            candidate_id=candidate.id,
            opportunity_type=candidate.opportunity_type,
            material_kind=material_kind,
            title=candidate.title or "(untitled opportunity)",
            sections=sections,
            checklist=checklist,
            provenance=provenance,
            privacy_check=final_privacy,
            payload_hash=payload_hash,
            would_submit_summary=would_submit,
            artifact_path=None,
        )

        if self.artifacts_dir is not None:
            self.artifacts_dir.mkdir(parents=True, exist_ok=True)
            artifact_file = self.artifacts_dir / f"{action.id}.md"
            artifact_file.write_text(material.render_markdown(), encoding="utf-8")
            artifact_path_str = str(artifact_file)
            action.payload["artifact_path"] = artifact_path_str
            material = PreparedMaterial(
                candidate_id=material.candidate_id,
                opportunity_type=material.opportunity_type,
                material_kind=material.material_kind,
                title=material.title,
                sections=material.sections,
                checklist=material.checklist,
                provenance=material.provenance,
                privacy_check=material.privacy_check,
                payload_hash=material.payload_hash,
                would_submit_summary=material.would_submit_summary,
                artifact_path=artifact_path_str,
                created_at=material.created_at,
            )

        self.store.create_action(action)

        if submit_for_approval:
            action = self.boundary.submit_for_approval(action.id, actor="system")

        if transport is not None:
            message = format_draft_inspection_message(material, action)
            transport.send_review_item(message)

        return material, action
