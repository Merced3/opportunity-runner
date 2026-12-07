# Session: 03 — Evaluation, Live Leaderboard & Discord Review Queue

**Date:** YYYY-MM-DD *(filled in by the session when work begins)*  
**Status:** `not-started`

## Original Prompt (DO NOT EDIT — preserved for auditability)

> Build the evaluation layer, live leaderboard, and bounded human review queue via `discord-hub`:
>
> 1. Read `AGENTS.md`, `docs/roadmap.md`, prior session logs, and `projects/discord-hub/docs/integrating.md` (read-only).
> 2. Implement the evaluation pipeline that takes new `Candidate` items + current `personal-context` snapshot and produces an `Evaluation` with:
>    - hypothesized opportunity type (agnostic — jobs are the first experiment, not the only type);
>    - clear reasons, uncertainty, and missing information;
>    - a live ranked leaderboard position (updatable as new observations or feedback arrive);
>    - optional "missing capability" notes when an opportunity looks promising but `opportunity-runner` lacks the tool/adapter to act on it.
> 3. Implement a bounded, low-noise Discord review queue through `discord-hub` (no direct Discord library here) with rate/volume limits so it never becomes a firehose.
> 4. Capture human feedback from Discord (accept, reject, snooze, correction) into the `Feedback` store and build a small offline evaluation fixture set (positive + negative examples) to measure selection quality without overfitting.
> 5. Run offline tests + bounded live Discord acceptance following `Automations/ops/LAB.md` with the user.
> 6. Update this session log and `docs/roadmap.md`.

---

## Session Log (Agent-Maintained)

### Status & What Changed
- 

### Decisions & Why
- 

### Intentional Weirdness
- 

### Discoveries / Open Questions
- 

### Verification
- 
