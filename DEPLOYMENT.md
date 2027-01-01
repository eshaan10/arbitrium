# Deploying Arbitrium

Backend + Postgres on **Fly.io**, frontend on **Vercel**.

This is live: `arbitrium-api` and `arbitrium-db` on Fly, and the `arbitrium`
project on Vercel. The database is Fly Postgres; Supabase is not involved.

---

## Why Fly rather than Railway

The deciding factor is the scheduler, not the API.

This app has a long-running poller that must never stop: it holds per-source
interval state in memory, prices each game at fixed points on its game clock, and
accumulates append-only history that **cannot be backfilled** — the scores feed
only reaches back three days, so a gap is permanent. A deployed API with a dead
scheduler is the original week-long outage wearing a different hat.

Fly's `[processes]` maps that requirement directly: one image, two process
groups (`api`, `scheduler`), mirroring `docker-compose.yml` exactly. The
scheduler has no HTTP service, so autostop can never scale it to zero; the
read-only API is suspended when idle and wakes on the next request. Railway would work, but needs two separately-configured
services from the same repo and its idle-sleep behaviour is the wrong default
for a process whose entire job is to not stop.

**The scheduler is a process group, not a cron job**, deliberately. A T-10m
closing checkpoint needs a process awake at T-10m; cron at any sane interval
would miss most of them. The credit ledger and the checkpoint record are in the
database, so a restart re-plans rather than re-spends.

---

## 1. Backend — Fly.io

```bash
brew install flyctl        # not currently installed on this machine
fly auth login

fly apps create arbitrium-api

# Managed Postgres, attached as DATABASE_URL
# 512 MB is the floor. At 256 MB it ran out of memory in production, dropped
# connections for weeks, and the site read "API unreachable".
fly postgres create --name arbitrium-db --region iad --vm-memory 512
fly postgres attach arbitrium-db --app arbitrium-api
```

`fly postgres attach` sets `DATABASE_URL` automatically, but it writes a
`postgres://` URL. This app uses the psycopg 3 driver, so it must be
`postgresql+psycopg://`:

```bash
fly secrets set --app arbitrium-api \
  DATABASE_URL="postgresql+psycopg://<user>:<pass>@<host>:5432/<db>"
```

Then the API credential — **never committed**. Kalshi needs none: only its public
market data is read.

```bash
fly secrets set --app arbitrium-api ODDS_API_KEY="..."
```

Give the app a fixed outbound address (about $3.60/month). Fly's default outbound
addresses change and can be shared with other customers, and in December 2026
Kalshi refused the one the scheduler had with a 403 for every request:

```bash
fly ips allocate-egress --app arbitrium-api -r iad
```

Deploy. `fly.toml` runs migrations as the release command before new machines
take traffic:

```bash
fly deploy --ha=false           # without it Fly adds a second, billed api machine
```

Verify both groups are up — this matters more than the API responding:

```bash
fly status                      # expect one api machine (may be suspended) AND one started scheduler
fly logs --app arbitrium-api    # scheduler logs "odds_api on the game-clock plan"
curl https://arbitrium-api.fly.dev/health
curl https://arbitrium-api.fly.dev/usage   # credit ledger; remaining_source should
                                           # read "credit_log" after the first replan
```

---

## 2. Frontend — Vercel

```bash
npm i -g vercel                 # not currently installed on this machine
cd frontend
vercel link
vercel env add BACKEND_URL production     # https://arbitrium-api.fly.dev
vercel --prod
```

**No CORS configuration is needed**, and this is by design rather than luck:
the browser never calls FastAPI. Server components fetch it over `BACKEND_URL`,
and client polling goes through the Next route handler at `/api/be/[...path]`,
which forwards an allowlist of GET endpoints. The backend origin is never sent
to the browser, so there is no cross-origin request to permit.

`BACKEND_URL` is a **server-side** variable — deliberately not `NEXT_PUBLIC_`.
Prefixing it would ship the backend origin to every visitor and defeat the proxy.

---

## 3. Keeping the scheduler honest

`fly.toml` prevents the scheduler being scaled to zero, but it cannot detect the
process being alive and silently doing nothing — which is precisely the failure
mode this project has already hit twice.

Point an external uptime monitor (UptimeRobot, Better Stack, both free) at:

```
https://arbitrium-api.fly.dev/health?strict=true
```

`strict=true` returns **503** instead of 200 when any source is stale or the
resolution countdown is at risk. Plain `/health` stays 200 with a degraded body,
because the dashboard needs to render the reason — a monitor needs a status
code, a human needs the explanation, and conflating them serves neither.

Suggested cadence: every 5 minutes, alert after two consecutive failures. Each
check wakes the suspended API, so frequent checks cost part of what autostop saves.

Fly's own health check in `fly.toml` deliberately hits plain `/health`, not the
strict variant: restarting the API because ingestion is stale would be the wrong
remedy for the wrong problem.

---

## Environment variables

| Where | Name | Notes |
|---|---|---|
| Fly | `DATABASE_URL` | must use the `postgresql+psycopg://` scheme |
| Fly | `ODDS_API_KEY` | secret |
| Fly | `KALSHI_SERIES_TICKERS` | `fly.toml` `[env]`, not a secret. Empty means Kalshi ingests nothing |
| Fly | `ODDS_CREDITS_REMAINING_SEED` | balance to assume while `credit_log` is empty (first deploy); replaced by the first response's header |
| Fly | `ODDS_SPORTS_ENABLED` | CSV, default `nfl`; add `nba`/`nhl` once their registries land |
| Vercel | `BACKEND_URL` | `https://arbitrium-api.fly.dev`, server-side only |

Nothing above belongs in git. `.env` is gitignored; `.env.example` carries the
names and comments only. `.env` is also in `.dockerignore`: the settings class
reads `./.env` at runtime, so a file baked into the image would quietly supply
any variable Fly does not set. Every production value has to come from Fly.

---

## Post-deploy verification

Do not call it done until all four pass:

1. `https://arbitrium-api.fly.dev/health` → `"status": "ok"`, both sources present.
2. `fly status` → an `api` machine (suspended is fine) **and** a `scheduler` machine running.
3. The Vercel URL loads the dashboard with real events, and the header status
   pill reads `Live`.
4. Wait one Kalshi poll interval (5 min) and re-check `/health` — `age_seconds`
   for `kalshi` should have **reset**, proving the deployed scheduler is
   actually writing, not merely running.

Step 4 is the one that matters. The first three would all pass with a scheduler
that starts, does nothing, and stays up.
