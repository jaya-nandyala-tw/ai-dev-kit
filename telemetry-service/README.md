# Telemetry service

FastAPI ingest API + Postgres + Grafana for **completed** Copilot sessions. Independent of `codebase/`.

```
hook (sessionEnd) --masked JSON--> FastAPI /v1/sessions --> Postgres <-- (read-only role) Grafana
```

## Run

```bash
cd telemetry-service
cp .env.example .env        # set real passwords; TELEMETRY_API_KEY must match the repo-root .env
docker compose up -d --build   # (or docker-compose)
```

- API: http://127.0.0.1:8000 (`GET /healthz`, `POST /v1/sessions` with `X-API-Key`)
- Grafana: http://127.0.0.1:3000 (user `admin`, password `GRAFANA_ADMIN_PASSWORD`) →
  folder **Telemetry** → *Session Metrics (completed sessions)*
- Postgres is not published to the host. Grafana connects as the read-only role `grafana_ro`.

Then in the repo-root `.env` set `TELEMETRY_API_URL=http://127.0.0.1:8000`, `TELEMETRY_API_KEY` and a
shared `TELEMETRY_USER_SALT`. Sessions are exported automatically when they end.

## Privacy

Only the masked `user_ref` (`u_<12 hex>`) is stored. Raw user ids are masked on the client, ignored by the
API schema, and blocked by a DB `CHECK`. Dashboards show masked refs only. Re-sending a session replaces
its row (upsert on `session_id`).

## Dashboard

Filters: time range, masked user, story. The overview shows totals, sessions/tokens per day, stage mix,
per sub-agent and per skill averages and a session table. Pick a session in **Session card** to see the
card: user, story, start/end (IST), overall and manual review time, sub-agent and skill breakdowns,
tokens, credits, tool calls and models.
