# AGENTS.md — orientation for AI sessions

You are working on **opportunity-runner**, the evaluation, routing, and
execution-coordination system that turns neutral observations (from `observer`)
into human-reviewed or explicitly approved actions, personalized using
`personal-context`.

Read `README.md`, `README-wrote-by-human.md`, `docs/roadmap.md`, and any active
doc in `docs/session-prompts/` before planning changes.

## Approval boundary

When the user asks for a plan, says "before creating/changing anything," or
instructs you to present a plan first:

1. Inspect read-only information needed for the plan.
2. Present the complete plan.
3. Stop and wait for explicit approval.
4. Do not treat presenting the plan as approval to implement it.

## Non-negotiable design principles

1. **Opportunity-type agnostic at the core, honest in adapters.** Intake,
   evaluation, ranking/leaderboard, and approval coordination stay
   opportunity-type agnostic (jobs, freelance, events, collaborations,
   experiments, etc.). Domain-specific execution lives in explicit adapters —
   never pretend every opportunity is the same generic `run()` call.
2. **No hardcoded personal policy.** Personalization comes from reading
   `personal-context` through its documented interface and from explicit user
   feedback — not from hardcoded assumptions about what career or goal is
   "best". Keep deterministic code for safety, accounting, privacy, and
   approval gates.
3. **Human approval before any external action.** No silent auto-applications,
   emails, registrations, purchases, or trades. Every external action requires
   an explicit state machine, approval boundary, durable receipt, and
   unknown-outcome reconciliation plan.
4. **Low-noise selection over volume.** The first success metric is high-signal
   surfacing with clear reasons, uncertainty, and missing-capability notes —
   never an unfiltered spam feed.
5. **Use ecosystem boundaries cleanly:**
   - Read observations from `observer`'s documented consumption boundary (never
     couple directly to `observer`'s SQLite file).
   - Read personal context from `personal-context` through its documented
     interface (preserve provenance, timestamps, and uncertainty).
   - Deliver review queues and receive feedback via `discord-hub` (never import
     `discord` or own a bot token here).
   - Use `automation-harness` for runtime lifecycle, locking, scheduling, and
     status snapshots.
6. **VPS-portable by design.** Opportunity Runner will run on the owner's home
   PC first and move to a shared or dedicated VPS later. Keep all paths,
   endpoints, and credentials configurable via environment variables.

## Safety and privacy

- Never read or print `.env`.
- Never commit secrets, personal runtime data, resumes/private context dumps,
  logs, or SQLite databases.
- Do not turn private reflection from `personal-context` into public or
  external action without explicit user approval.
- Only edit `opportunity-runner` in this session. Sibling repos (`observer`,
  `personal-context`, `discord-hub`, `automation-harness`, etc.) are read-only
  references.

## Living documentation & session logs (always do this)

Documentation is built *as the project evolves*, not as an afterthought.

1. **Know your destination doc:** While working, if you know which Markdown file
   should record your work (e.g., an active file in `docs/session-prompts/`),
   keep it **updated as you go**.
2. **If you don't know where to log, ask:** If no destination MD file is clear,
   ask the user where to record updates. If the user says "none", skip logging.
3. **Never edit the original prompt:** In `docs/session-prompts/*.md`, the
   session title and prompt form the top half of the file and are preserved
   verbatim for auditability. Only write in the updates section below it.
   Use `docs/session-prompts/_template.md` when creating a new session prompt.
   When a dedicated session actually begins executing a prompt, that session is
   responsible for filling in the current date (`YYYY-MM-DD`) in `**Date:**`
   and updating `**Status:**`.
4. **Update `docs/roadmap.md` when capabilities ship:** When a planned item is
   implemented and verified, check it off in `docs/roadmap.md` and link to the
   session prompt(s) that built it.
5. **Create ADRs only when warranted (`docs/decisions/`):** Don't create an ADR
   folder preemptively. When a durable architectural choice or contract-level
   trade-off comes up, create `docs/decisions/` and record it as
   `0001-<slug>.md`.
6. **Write the *why*, not just the *what*:** Assume the reader does not have
   this session's context. Record:
   - current status and what changed;
   - discoveries, forks in the road, and decisions made;
   - **intentional weirdness** — anything that looks unusual on purpose, and
     *why* it's that way, so future sessions don't mistake it for a bug.

## Testing and verification

- Keep the default test suite offline with fake `observer`, `personal-context`,
  and `discord-hub` clients.
- For live Discord acceptance, follow `Automations/ops/LAB.md` and ask the user
  to perform the documented test.
- Run tests, linter, and `git diff --check` before committing.
- Commit and push only after the milestone's acceptance check passes.
