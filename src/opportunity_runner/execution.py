"""Approval-gated execution adapters and execution coordinator.

Design principles:
- Honest about domain-specific mechanics, risk level, and undo/compensation options.
- Autonomous execution defaults OFF; every external submission MUST pass
  ExecutionApprovalBoundary (explicit human approval + SHA-256 payload hash check
  + privacy gate) before any adapter is invoked.
- Ambiguous network/server failures map to ActionStatus.UNKNOWN_OUTCOME so human
  reconciliation is required before any retry.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from enum import StrEnum
from typing import Any, Protocol, runtime_checkable

import httpx

from opportunity_runner.approval import ExecutionApprovalBoundary
from opportunity_runner.models import ActionRecord, ActionStatus


class RiskLevel(StrEnum):
    """Explicit risk classification for an execution adapter."""

    LOW = "low"
    MEDIUM = "medium"
    HIGH = "high"


@dataclass(frozen=True)
class CompensationPlan:
    """Honest statement of whether an external action can be undone or compensated."""

    reversible: bool
    undo_supported: bool
    instructions: str
    compensation_window_s: int | None = None


@dataclass(frozen=True)
class AdapterDescriptor:
    """Self-description of an execution adapter's mechanics, risk, and dependencies."""

    name: str
    domain: str
    supported_action_types: tuple[str, ...]
    risk_level: RiskLevel
    mechanics: str
    compensation: CompensationPlan
    external_dependency: str | None = None
    license_note: str | None = None


@dataclass(frozen=True)
class ExecutionResult:
    """Outcome returned by an ExecutionAdapter."""

    outcome: ActionStatus
    external_ref: str | None = None
    details: dict[str, Any] = field(default_factory=dict)
    error: str | None = None

    def __post_init__(self) -> None:
        if self.outcome not in {
            ActionStatus.SUCCEEDED,
            ActionStatus.FAILED,
            ActionStatus.UNKNOWN_OUTCOME,
        }:
            raise ValueError(
                "ExecutionResult.outcome must be succeeded, failed, or unknown_outcome; "
                f"got {self.outcome.value!r}"
            )


class ExecutionError(RuntimeError):
    """Base error for execution adapter and coordinator failures."""


class ExecutionDisabledError(ExecutionError):
    """Raised when live execution is attempted while execution_enabled is False."""


class AdapterNotFoundError(ExecutionError):
    """Raised when no adapter is registered for an ActionRecord's adapter_name."""


class AdapterValidationError(ExecutionError):
    """Raised when an ActionRecord payload is invalid for the target adapter."""


@runtime_checkable
class ExecutionAdapter(Protocol):
    """Domain-specific execution adapter contract."""

    @property
    def descriptor(self) -> AdapterDescriptor: ...

    def validate_payload(self, action: ActionRecord) -> None:
        """Validate domain-specific submission fields before execution begins."""
        ...

    def execute(self, action: ActionRecord, *, dry_run: bool = False) -> ExecutionResult:
        """Execute an already-approved ActionRecord against the external domain."""
        ...


def _extract_submission_payload(action: ActionRecord) -> dict[str, Any]:
    submission = action.payload.get("submission_payload")
    if isinstance(submission, dict):
        return submission
    return action.payload


class WebhookSubmissionAdapter:
    """First approval-gated domain adapter: HTTP webhook submission via httpx.

    Reuses ``httpx`` (BSD-3-Clause, already vetted in pyproject.toml) behind our
    adapter boundary. Maps:
    - HTTP 2xx -> ActionStatus.SUCCEEDED (with external_ref when available)
    - HTTP 4xx -> ActionStatus.FAILED (deterministic client/validation rejection)
    - HTTP 5xx / timeout / transport error -> ActionStatus.UNKNOWN_OUTCOME
      (side effect may have occurred; requires human reconciliation)
    """

    ADAPTER_NAME = "webhook_submission"

    def __init__(
        self,
        *,
        timeout_s: float = 15.0,
        http_client: httpx.Client | None = None,
    ) -> None:
        self._timeout_s = timeout_s
        self._owns_client = http_client is None
        self._client = (
            http_client if http_client is not None else httpx.Client(timeout=timeout_s)
        )
        self._descriptor = AdapterDescriptor(
            name=self.ADAPTER_NAME,
            domain="http_webhook",
            supported_action_types=(
                "submit_inquiry",
                "submit_application",
                "submit_rsvp",
                "webhook_submission",
            ),
            risk_level=RiskLevel.MEDIUM,
            mechanics=(
                "Sends an HTTP POST JSON payload containing the human-approved "
                "submission_payload to the explicitly configured target_url."
            ),
            compensation=CompensationPlan(
                reversible=False,
                undo_supported=False,
                instructions=(
                    "HTTP submissions cannot be automatically undone. Contact the "
                    "receiving endpoint owner with the external_ref or approved "
                    "payload hash to withdraw or amend the submission."
                ),
            ),
            external_dependency="httpx",
            license_note="BSD-3-Clause (already vetted in pyproject.toml)",
        )

    @property
    def descriptor(self) -> AdapterDescriptor:
        return self._descriptor

    def close(self) -> None:
        if self._owns_client:
            self._client.close()

    def validate_payload(self, action: ActionRecord) -> None:
        submission = _extract_submission_payload(action)
        target_url = submission.get("target_url")
        if not isinstance(target_url, str) or not target_url.strip().startswith(
            ("http://", "https://")
        ):
            raise AdapterValidationError(
                f"Action {action.id!r} requires a valid http(s) 'target_url' in submission_payload"
            )

    def execute(self, action: ActionRecord, *, dry_run: bool = False) -> ExecutionResult:
        self.validate_payload(action)
        submission = _extract_submission_payload(action)
        target_url = str(submission["target_url"]).strip()

        body = {
            "action_id": action.id,
            "candidate_id": action.candidate_id,
            "action_type": action.action_type,
            "payload": submission,
        }

        if dry_run:
            return ExecutionResult(
                outcome=ActionStatus.SUCCEEDED,
                external_ref=f"dry-run:{action.id}",
                details={
                    "dry_run": True,
                    "target_url": target_url,
                    "adapter": self.ADAPTER_NAME,
                },
            )

        try:
            response = self._client.post(
                target_url,
                json=body,
                headers={"X-Opportunity-Runner-Action-Id": action.id},
            )
        except httpx.TimeoutException as exc:
            return ExecutionResult(
                outcome=ActionStatus.UNKNOWN_OUTCOME,
                error=f"Request timed out: {exc}",
                details={
                    "target_url": target_url,
                    "failure_kind": "timeout",
                    "adapter": self.ADAPTER_NAME,
                },
            )
        except httpx.HTTPError as exc:
            return ExecutionResult(
                outcome=ActionStatus.UNKNOWN_OUTCOME,
                error=f"Transport error: {exc}",
                details={
                    "target_url": target_url,
                    "failure_kind": "transport_error",
                    "adapter": self.ADAPTER_NAME,
                },
            )

        status_code = response.status_code
        if 200 <= status_code < 300:
            external_ref = response.headers.get("X-Request-Id")
            try:
                data = response.json()
                if isinstance(data, dict):
                    for key in ("external_ref", "reference_id", "id"):
                        if data.get(key):
                            external_ref = str(data[key])
                            break
            except ValueError:
                pass
            return ExecutionResult(
                outcome=ActionStatus.SUCCEEDED,
                external_ref=external_ref,
                details={
                    "http_status": status_code,
                    "target_url": target_url,
                    "adapter": self.ADAPTER_NAME,
                },
            )

        if 400 <= status_code < 500:
            return ExecutionResult(
                outcome=ActionStatus.FAILED,
                error=f"HTTP {status_code}: {response.text[:200]}",
                details={
                    "http_status": status_code,
                    "target_url": target_url,
                    "adapter": self.ADAPTER_NAME,
                },
            )

        return ExecutionResult(
            outcome=ActionStatus.UNKNOWN_OUTCOME,
            error=f"HTTP {status_code}: {response.text[:200]}",
            details={
                "http_status": status_code,
                "target_url": target_url,
                "failure_kind": "server_error",
                "adapter": self.ADAPTER_NAME,
            },
        )


class ExecutionCoordinator:
    """Coordinates approval-gated execution across registered ExecutionAdapters."""

    def __init__(
        self,
        boundary: ExecutionApprovalBoundary,
        *,
        execution_enabled: bool = False,
        autonomous_execution: bool = False,
    ) -> None:
        self.boundary = boundary
        self.execution_enabled = execution_enabled
        self.autonomous_execution = autonomous_execution
        self._adapters: dict[str, ExecutionAdapter] = {}

    def register_adapter(self, adapter: ExecutionAdapter) -> None:
        self._adapters[adapter.descriptor.name] = adapter

    def get_adapter(self, name: str) -> ExecutionAdapter:
        adapter = self._adapters.get(name)
        if adapter is None:
            raise AdapterNotFoundError(f"No execution adapter registered for {name!r}")
        return adapter

    def list_descriptors(self) -> list[AdapterDescriptor]:
        return [adapter.descriptor for adapter in self._adapters.values()]

    def execute_action(
        self,
        action_id: str,
        *,
        actor: str = "executor",
        dry_run: bool = False,
    ) -> tuple[ActionRecord, ExecutionResult]:
        """Execute a human-approved ActionRecord through its registered adapter.

        Always enforces ExecutionApprovalBoundary.begin_execution() before any
        live external submission, regardless of autonomous_execution setting.
        """
        action = self.boundary.store.get_action(action_id)
        if action is None:
            from opportunity_runner.store import RecordNotFoundError

            raise RecordNotFoundError(f"ActionRecord not found: {action_id!r}")

        adapter = self.get_adapter(action.adapter_name)
        adapter.validate_payload(action)

        if dry_run:
            result = adapter.execute(action, dry_run=True)
            return action, result

        if not self.execution_enabled:
            raise ExecutionDisabledError(
                "Live execution is disabled (OPPORTUNITY_RUNNER_EXECUTION_ENABLED=false). "
                "Enable it explicitly after verifying approval and adapter configuration."
            )

        # Gate behind explicit human approval, privacy check, and SHA-256 payload hash.
        executing_action = self.boundary.begin_execution(action_id, actor=actor)

        try:
            result = adapter.execute(executing_action, dry_run=False)
        except Exception as exc:
            result = ExecutionResult(
                outcome=ActionStatus.UNKNOWN_OUTCOME,
                error=f"Unhandled adapter exception: {exc}",
                details={"adapter": adapter.descriptor.name, "exception_type": type(exc).__name__},
            )

        receipt_details = dict(result.details)
        receipt_details["adapter_risk_level"] = adapter.descriptor.risk_level.value
        receipt_details["adapter_reversible"] = adapter.descriptor.compensation.reversible
        if result.error:
            receipt_details["error"] = result.error

        final_action = self.boundary.record_execution_outcome(
            action_id,
            result.outcome,
            actor=actor,
            external_ref=result.external_ref,
            details=receipt_details,
        )
        return final_action, result
