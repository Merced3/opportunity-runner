# Opportunity Runner

**Status:** proposed future project; architecture only. No implementation, external application, or deployment is approved by this document.

**Working name:** `opportunity-runner`. This folder was renamed from `job-application-automation`, but the name remains easy to change. Do not scatter the display name through source code, prompts, deployment configuration, or integration contracts. Use stable internal identifiers and configuration until a name proves durable. Nothing here is set in stone; most choices are working hypotheses and should yield to better long-term evidence, existing tools, or new ideas.

The owner's notes are preserved in [`docs/owner-notes.md`](docs/owner-notes.md). They contain the motivation, ongoing human notes, and unresolved questions behind this design. The ecosystem-wide rationale is in [`Automations/OVERVIEW.md`](../../../OVERVIEW.md).

## Architecture

![Opportunity Runner Architecture](assets/architecture.svg)

### Connected Repositories

- [`observer`](https://github.com/Merced3/observer) — Shared, neutral multi-source observation ingestion (`GET /v1/observations`).
- [`personal-context`](https://github.com/Merced3/personal-context) — Read-only personal mission, constraints, and records (`GET /projections/...`, `GET /records`).
- [`discord-hub`](https://github.com/Merced3/discord-hub) — Discord channel registration (display name & avatar), slash commands, outbound review cards, and signed HMAC callbacks.
- [`automation-harness`](https://github.com/Merced3/automation-harness) — Runtime lifecycle, scheduling, locking, health checks, and status snapshots.

## Purpose

Opportunity Runner turns evaluated observations into human-reviewed or explicitly approved action. It is opportunity-type agnostic at its intake and coordination boundaries, while individual execution adapters remain honest about their domain.

A job application, event registration, freelance proposal, volunteer inquiry, and trade are not the same operation. The system should share useful coordination mechanics without forcing them into one universal workflow.

```text
Observer observations
        |
        v
Evaluation and routing (initially inside this project)
        |
        +--> human review / no action / request clarification
        |
        +--> domain execution adapter
                |
                +--> application automation
                +--> event or community inquiry
                +--> freelance proposal
                +--> another deliberately supported action
```

## Responsibility boundaries

The initial project contains two conceptually separate layers:

### Evaluation and routing

Determine what an observation might mean in the current personal context, whether it deserves attention, and which downstream path is appropriate.

Responsibilities include:

- interpreting evidence and identifying possible opportunity types;
- recording reasons, uncertainty, and missing information;
- consulting the current personal context through explicit access boundaries;
- choosing human review, no action, clarification, or an execution adapter;
- recording accept, reject, snooze, correction, and outcome feedback;
- limiting notification volume and preventing repeated candidates from becoming spam.

This layer should not be baked into Observer. It may become a separate project when a second real consumer demonstrates that the machinery and boundary deserve extraction.

### Execution coordination

Own candidate/action lifecycle, durable receipts, approval state, and adapter invocation. Domain adapters own the actual mechanics and policies of an action.

The system must not imply that every opportunity can be executed through the same generic `run()` call. Some actions are reversible and low-risk; others are time-sensitive, consequential, financial, public, or legally constrained.

## Personal context, not a static avatar

The Documented Self thesis in `projects/discord-hub/docs/self-documentation-thesis/documented-self-thesis.md` is the strongest existing foundation for the “avatar” idea. It may justify a separate personal-context/documentation project later; Opportunity Runner should not claim ownership of that broader asset.

The distinction to preserve is:

```text
Source record: what was actually written, done, or observed
Derived context: interpretations, inferred interests, capabilities, and patterns
Explicit direction: goals and permissions currently confirmed by the user
```

Rules for using personal context:

- Read through permissioned interfaces such as discord-hub's archive API; do not couple directly to another project's database.
- Keep provenance and timestamps for derived claims.
- Distinguish confirmed facts, current hypotheses, and exploration.
- Permit correction and revocation.
- Do not turn private reflection into public or external action without explicit approval.
- Do not let this project's desired outcomes distort the underlying documentation.

Teaching/learning knowledge and Socratic reflections can be useful evidence, but neither automatically represents settled goals or permission to act.

## Avoiding hardcoded personal policy

The system should not accumulate special-case rules for every mistaken recommendation. Its understanding should be revisable through evidence, feedback, evaluation, and explicit user correction.

This does **not** mean removing deterministic code or safety constraints. Retrieval, accounting, idempotency, privacy enforcement, and approval gates should remain explicit and testable. Avoid hardcoding speculative conclusions such as what the user values, which career is best, or which opportunity category will always matter.

Prefer:

- versioned context over permanent assumptions;
- explanations and uncertainty over opaque certainty;
- feedback and evaluation datasets over one-off prompt patches;
- general learning over exceptions attached to individual observations;
- small evaluation sets containing both positive and negative examples;
- periodic review for systematic false positives and false negatives.

An LLM is also not automatically the right evaluator for every step. Use the simplest mechanism that performs well, and retain human judgment where evidence is weak or consequences matter.

## Initial strategy: less crowded opportunity sources

Mass application to saturated job boards is not the default strategy. A promising first hypothesis is to observe selected company career pages and other direct, specific, or less crowded sources where timely and contextual action may be more valuable than application volume.

“Blue ocean” is a hypothesis to test, not a claim. Compare channels using measurable outcomes such as:

- relevance of surfaced opportunities;
- response or interview rate;
- time from publication to awareness/action;
- human time required per useful outcome;
- uniqueness compared with existing feeds;
- quality of fit and actual outcome, not merely submission count.

Jobs are only the first practical experiment, not the project's identity. Direct company pages, freelance opportunities, collaborations, events, communities, volunteering, and unfamiliar opportunity types can be tested through the same observation/evaluation boundary when justified.

## Reuse existing tools selectively

Existing open-source application and automation tools may provide useful:

- document generation;
- browser/site adapters;
- job or source parsing;
- response tracking;
- form and workflow mechanics.

Do not adopt an entire autonomous agent as the architectural foundation. Reuse components behind this project's boundaries, and verify licensing, security, source terms, maintainability, and failure behavior before integration.

## Proposed first vertical slice

1. Consume observations from one deliberately selected source channel.
2. Evaluate and route them using current, inspectable context.
3. Present a bounded review queue through discord-hub, with reasons and uncertainty.
4. Capture human feedback and outcomes.
5. For an approved opportunity, prepare materials or an action plan without submitting anything.
6. Add a domain execution adapter only after its approval and recovery behavior are explicit.

The first success metric is useful selection with low noise, not autonomous submission volume.

## Execution and approval requirements

Before any real external action, define:

- the action state machine;
- the exact human approval boundary;
- retry behavior and unknown-outcome reconciliation;
- durable evidence of what was submitted or sent;
- source terms and authorization;
- privacy and data-sharing scope;
- undo/compensation options or an explicit statement that none exist.

No silent auto-applications, messages, registrations, purchases, or trades are implied by this design.

## Open decisions

- Which source channel provides the best first experiment?
- What is the minimum opportunity-neutral candidate/action contract?
- Which evaluation functions are generic, and which belong to domain adapters?
- When should evaluation/routing become its own project?
- What personal-context read API is needed, and who owns it?
- How should the system ask a clarification question without creating another noisy feed?
- What feedback best improves selection without overfitting to recent choices?
- Which actions can ever be automatic, under what evidence and approval policy?

Keep these questions visible rather than hiding arbitrary answers in implementation details.
