# Opportunity Runner — VPS Operations & Deployment Guide

This guide covers running `opportunity-runner` as an always-on service on its
dedicated VPS, co-located with `observer` as a shared, neutral service.

## Architecture & Co-Location with `observer`

`opportunity-runner` and `observer` run as **independent processes** on the same
VPS (or across hosts via Tailscale/private network):

- **Strict HTTP-only boundary:** `opportunity-runner` consumes observations
  exclusively over `OBSERVER_API_URL` (default `http://127.0.0.1:8765`). It
  never reads or mounts `observer`'s SQLite database directly.
- **Neutrality preserved:** `observer` has zero knowledge of
  `opportunity-runner`. Other consumers (future projects, analytics, alerts)
  can read from the same `observer` API concurrently using their own cursors.
- **Isolated storage:** `opportunity-runner` stores its own SQLite database,
  `automation-harness` state, and prepared draft artifacts under
  `OPPORTUNITY_RUNNER_DATA_DIR` (e.g., `/var/lib/opportunity-runner`).
- **Channel-agnostic Discord boundary:** All Discord review queues, slash
  commands (`/opp-review`, `/opp-leaderboard`, `/opp-approve`), and inbound
  human replies flow through `discord-hub` (`DISCORD_HUB_URL` +
  `DISCORD_CALLBACK_URL`). `opportunity-runner` never holds a Discord bot token.

## Environment Configuration

Copy `.env.example` to `.env` (never commit `.env`) and set all paths and
endpoints via environment variables:

```env
OPPORTUNITY_RUNNER_DATA_DIR=/var/lib/opportunity-runner
OPPORTUNITY_RUNNER_LOG_LEVEL=INFO

OBSERVER_API_URL=http://127.0.0.1:8765
PERSONAL_CONTEXT_API_URL=http://127.0.0.1:8770
PERSONAL_CONTEXT_TOKEN=<per-consumer-bearer-token>

DISCORD_HUB_URL=http://127.0.0.1:8100
DISCORD_HUB_TOKEN=<per-project-bearer-token>
DISCORD_REVIEW_CHANNEL_ID=<registered-channel-id>
DISCORD_CALLBACK_URL=http://127.0.0.1:8780/discord/callback
DISCORD_CALLBACK_HOST=127.0.0.1
DISCORD_CALLBACK_PORT=8780

# Safety gates — autonomous execution MUST remain OFF
OPPORTUNITY_RUNNER_AUTONOMOUS_EXECUTION=false
OPPORTUNITY_RUNNER_EXECUTION_ENABLED=false
```

> **Safety default:** `OPPORTUNITY_RUNNER_AUTONOMOUS_EXECUTION` and
> `OPPORTUNITY_RUNNER_EXECUTION_ENABLED` both default to `false`. Even when
> `OPPORTUNITY_RUNNER_EXECUTION_ENABLED=true`, every external submission still
> requires explicit per-action human approval bound to the SHA-256 hash of its
> `submission_payload`.

## Option A: systemd Deployment (Recommended on Dedicated VPS)

Create `/etc/systemd/system/opportunity-runner.service`:

```ini
[Unit]
Description=Opportunity Runner (evaluation, review queue & approval-gated execution)
After=network-online.target observer.service
Wants=network-online.target observer.service

[Service]
Type=simple
User=opportunity-runner
Group=opportunity-runner
WorkingDirectory=/opt/opportunity-runner
EnvironmentFile=/etc/opportunity-runner/opportunity-runner.env
ExecStart=/opt/opportunity-runner/.venv/bin/opportunity-runner
Restart=on-failure
RestartSec=10
TimeoutStopSec=30

# Hardening
NoNewPrivileges=true
PrivateTmp=true
ProtectSystem=strict
ReadWritePaths=/var/lib/opportunity-runner

[Install]
WantedBy=multi-user.target
```

Enable and start:

```bash
sudo systemctl daemon-reload
sudo systemctl enable --now opportunity-runner
sudo journalctl -u opportunity-runner -f
```

## Option B: Docker / Compose Deployment

Example `docker-compose.yml` snippet co-locating `opportunity-runner` alongside
an independent `observer` container over a shared internal network:

```yaml
services:
  opportunity-runner:
    image: python:3.13-slim
    working_dir: /app
    command: ["opportunity-runner"]
    env_file:
      - .env
    environment:
      OPPORTUNITY_RUNNER_DATA_DIR: /data
      OBSERVER_API_URL: http://observer:8765
      DISCORD_CALLBACK_HOST: 0.0.0.0
      DISCORD_CALLBACK_PORT: "8780"
    volumes:
      - opportunity_runner_data:/data
    ports:
      - "127.0.0.1:8780:8780"
    restart: unless-stopped
    healthcheck:
      test: ["CMD", "python", "-c", "import urllib.request; urllib.request.urlopen('http://127.0.0.1:8780/health')"]
      interval: 30s
      timeout: 5s
      retries: 3

volumes:
  opportunity_runner_data:
```

## Health Checks

1. **Callback server liveness:**
   ```bash
   curl -fsS http://127.0.0.1:8780/health
   # Expected: {"status": "ok"}
   ```
2. **Bounded single-cycle smoke test:**
   ```bash
   opportunity-runner --once
   ```
3. **Harness state directory:** Check `${OPPORTUNITY_RUNNER_DATA_DIR}/harness/`
   for `automation-harness` lock and status snapshots.

## Restart Recovery & Unknown-Outcome Safety

- **Observer cursor durability:** The intake cursor is persisted in SQLite
  (`OpportunityStore`) only after observations are durably stored. Restarting
  mid-cycle replays safely without creating duplicate candidates.
- **Approval & receipt durability:** Every state transition on an `ActionRecord`
  appends an immutable receipt in SQLite.
- **`unknown_outcome` reconciliation:** If the process crashes, loses network,
  or receives an HTTP 5xx/timeout during an external submission, the action is
  recorded as `unknown_outcome`. On restart, `opportunity-runner` **never**
  auto-retries `unknown_outcome` actions; a human must verify external state and
  explicitly reconcile via `ExecutionApprovalBoundary.reconcile_unknown_outcome()`.

## Live Inbound `discord-hub` Verification Checklist

When verifying on the VPS (with `discord-hub` running and reachable):

1. Start `opportunity-runner` and confirm `GET /health` returns `{"status": "ok"}`.
2. Confirm startup logs show channel registration and slash command declaration
   (`/opp-review`, `/opp-leaderboard`, `/opp-approve`).
3. In the registered Discord channel, run `/opp-leaderboard` and confirm an
   ephemeral response is returned via `discord-hub` → `/discord/callback`.
4. Reply to a review card (or run `/opp-review`) and confirm the candidate
   status updates in SQLite.
5. For a prepared `ActionRecord` in `awaiting_approval`, run
   `/opp-approve decision:approve action_id:<id>` (or `!approve <id>`) and
   confirm the action transitions to `approved` with a durable `human_approved`
   receipt containing the `approved_payload_hash`.
