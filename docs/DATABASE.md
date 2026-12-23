# Database & Ingest Pipeline

How MQTT readings are persisted to PostgreSQL, and how end-to-end QoS
delivery is measured.

**Last updated:** 2026-11-04
**Branch:** `feature/db-backed-login`

---

## Overview

The database layer adds a durable store and a delivery-accounting mechanism
beneath the existing MQTT pipeline. It is deliberately split into three parts:

| Piece | Runtime | Responsibility |
|---|---|---|
| `docker-compose.yml` | Docker | Runs PostgreSQL 16 on `:5432` and applies the schema on first boot |
| `ingest/worker.py` | Host venv | Subscribes to the broker, writes readings/alerts to Postgres |
| `publisher/publisher.py` | Host venv | Owns the session lifecycle and tags every reading with `sessionId` / `seq` |

Mosquitto is **not** containerised here — it already runs natively on the host
bound to `:1883` (TCP) and `:9001` (WebSocket), so exposing it again via Docker
would clash.

A fourth host process consumes the database but not the MQTT stream: the
**auth API** (`api/`, FastAPI) that verifies the app's login against the
`users` table. Its full guide is [`AUTH_API.md`](AUTH_API.md); the relevant
schema is covered in [Users & Login](#users--login) below.

### Data flow

```
publisher/publisher.py
      │  session/start ──────────────┐
      │  sleep/{critical,important,normal} (QoS 2/1/0, seq, publishedAt)
      │  sleep/background (QoS 0)      │
      │  session/end (+ totalReadings) │
      │  MQTT Last Will → session/end  │   (crash safety)
      ▼                                │
Mosquitto broker  :1883                │  persistent session
      │  TCP                           │  (clean_start=False,
      ▼                                │   SessionExpiryInterval=3600)
ingest/worker.py  ─── queue.Queue ────►│  Paho network thread enqueues
      │                                │  single writer thread drains
      ▼                                │
PostgreSQL  :5432  (sessions, readings, alerts, session_stats)
```

---

## Quick Start

```bash
# 1. Postgres (first run applies postgres/init/01_schema.sql automatically)
cp .env.example .env.development         # first time only; edit the password
docker compose --env-file .env.development up -d

# 2. Python deps (host venv — gitignored)
python3 -m venv .venv-dev
.venv-dev/bin/pip install -r ingest/requirements.txt -r publisher/requirements.txt -r api/requirements.txt

# 3. Ingest worker (leave running)
.venv-dev/bin/python ingest/worker.py

# 3b. Auth API secret — inspects ONLY the JWT_SECRET assignment value:
#     replaces it in place when empty or a known placeholder, appends when
#     missing; never touches other values or lines (see AUTH_API.md #2).
JWT_CURRENT=$(grep '^JWT_SECRET=' .env.development | cut -d= -f2- | head -n1)
if [ -z "$JWT_CURRENT" ] || \
   [ "$JWT_CURRENT" = "change_me_random_hex_at_least_32_characters_long" ] || \
   [ "$JWT_CURRENT" = "change_me_random_hex" ]; then
  V=$(python3 -c 'import secrets; print(secrets.token_hex(32))')
  if grep -q '^JWT_SECRET=' .env.development; then
    # awk, not sed -i — GNU sed and BSD/macOS sed disagree on `-i` syntax
    awk -v v="$V" '/^JWT_SECRET=/ { if (!done) { print "JWT_SECRET=" v; done = 1 }; next } { print }' \
      .env.development > .env.development.tmp
    mv .env.development.tmp .env.development
  else
    echo "JWT_SECRET=${V}" >> .env.development
  fi
fi

# 4. Auth API for the app's login screen (required for login; see AUTH_API.md)
.venv-dev/bin/uvicorn api.main:app --host 0.0.0.0 --port 8000

# 5. Latency echo responder (leave running; beside the broker)
.venv-dev/bin/python publisher/echo.py

# 6. Publisher — in another shell (it reads .env.development itself)
LOOP_CSV=false PUBLISH_INTERVAL=0.05 \
  .venv-dev/bin/python publisher/publisher.py

# 7. Inspect
docker exec sleep-postgres psql -U sleep_user -d sleep_monitor \
  -c "SELECT * FROM session_stats;"
```

The worker, `echo.py`, and the publisher must run from the repository root so that
`load_dotenv(".env.development")` resolves; the worker imports `db.py` from the
`ingest/` package relative to the script. `CSV_PATH` is relative to the working
directory, so the publisher needs the same starting point.
`echo.py` only feeds the app's estimated latency readout — the ingest worker does
not depend on it.

---

## Configuration

`docker-compose.yml` reads the `POSTGRES_*` variables; the host services read
the rest as attributed in the table below (ingest worker, publisher, and —
since the DB-backed login work — the auth API in `api/`).
`.env.example` is committed; `.env.development` is gitignored (`.gitignore:35`).

| Variable | Used by | Purpose |
|---|---|---|
| `POSTGRES_DB` / `POSTGRES_USER` / `POSTGRES_PASSWORD` | compose | Container bootstrap |
| `DATABASE_URL` | worker, api | Host-side DSN (`postgresql://user:pw@localhost:5432/db`) |
| `JWT_SECRET` | api | HS256 secret that signs login JWTs (`api/config.py`); set in `.env.development`. Must be ≥ 32 chars and not a placeholder — the API refuses to start otherwise |
| `SEED_DEMO_USERS` | api | Default `true`: seeds the demo accounts (`api/db.py` `SEED_USERS`: doctor, patient, admin, patient2). Set `false` beyond the demo deployment to provision users separately |
| `MQTT_HOST` / `MQTT_PORT` | worker, publisher | Broker address |
| `MQTT_USER` / `MQTT_PASSWORD` | worker, publisher | Empty for the anonymous local broker |
| `INGEST_CLIENT_ID` | worker | Fixed client ID required to resume the persistent session |
| `SESSION_EXPIRY` | worker | MQTTv5 `SessionExpiryInterval` (seconds) — how long the broker queues QoS 1/2 while the worker is down |
| `FLUSH_INTERVAL` / `FLUSH_MAX` | worker | Batch flush trigger (seconds / rows) |
| `PATIENT_UUID` | worker | FK target; matches the seeded patient (`…0002`) |
| `DEVICE_ID` | worker, publisher | Session device label |
| `CSV_PATH` | publisher | Dataset path (relative to the working directory); set in `.env.development` |
| `LOOP_CSV` / `PUBLISH_INTERVAL` | publisher | Replay once (`false`) or loop; seconds between rows |

---

## Schema

Defined in `postgres/init/01_schema.sql` and applied automatically by the
Postgres image on **first** container start (i.e. when the `postgres_data`
volume is empty). To re-apply after editing, destroy the volume:
`docker compose --env-file .env.development down -v`.

### Changes made for the ingest pipeline

| Table | Added | Why |
|---|---|---|
| `readings` | `seq INT NOT NULL`, `published_at TIMESTAMPTZ`, `UNIQUE (session_id, seq)` | Idempotent inserts; real end-to-end latency |
| `alerts` | `seq INT NOT NULL`, `UNIQUE (session_id, seq)` | Same idempotency guarantee for alerts |
| `session_stats` | `expected_readings`, `received_readings`, `missing_readings` | QoS delivery accounting |

`readings.session_id` and `alerts.session_id` reference `sessions(session_id)`,
so the session row must exist before any reading is inserted — the worker
guarantees this (see below).

### Users & Login

The `users` table backs the app's login screen (full service guide:
[`AUTH_API.md`](AUTH_API.md)):

| Column | Type | Notes |
|---|---|---|
| `user_id` | UUID (PK) | Fixed for the seeded users — `…0001` doctor, `…0002` patient, `…0003` admin, `…0004` patient2 (Garmin replay) |
| `email` | VARCHAR(255), UNIQUE | Lookup key for login |
| `name`, `role` | VARCHAR | `role` drives which navigator the app renders |
| `password_hash` | VARCHAR(255), default `''` | **bcrypt** hash in the `$2b$12$` format — cost factor 12, per-user 16-byte salt embedded in the hash; never a plaintext password |
| `age` | INTEGER, nullable | Physical profile shown on the doctor's patient-detail screen |
| `weight_kg`, `height_cm` | NUMERIC(5,1), nullable | Sent to the app as `weight` / `height`; BMI is computed client-side, never sent |
| `medical_history` | TEXT, nullable | One entry per line; the auth API shapes lines into the history records the app renders |
| `created_at` | TIMESTAMPTZ | |

The `users` table is also the FK parent of everything the ingest pipeline
writes: `sessions`, `readings`, and `alerts` all reference `users(user_id)`
with `ON DELETE CASCADE`, and `doctor_patients` links the seeded doctor
(`…0001`) to the seeded patient (`…0002`) by default (`01_schema.sql:149-150`);
`patient2@sleep.com` (`…0004`) starts unlinked and is added by
`POST /auth/link-doctor`.

Hashes are seeded **by the API at startup**, never in SQL:

* `postgres/init/01_schema.sql` seeds only the identity rows (`user_id`,
  `email`, `name`, `role`) — SQL never contains a password. The demo
  password exists once as a plaintext literal in the server-side seed module
  (`api/db.py`, `SEED_USERS`) and is converted to a bcrypt hash at startup.
* `api/db.ensure_setup()` fills `password_hash` with `bcrypt.hashpw("1234")`
  when the column value is still empty (`ADD COLUMN IF NOT EXISTS` in the
  same idempotent pass, so databases created before the column also migrate
  on first API start). Demo seeding is opt-out via `SEED_DEMO_USERS=false`.
  The same pass adds the physical-profile columns (`age`, `weight_kg`,
  `height_cm`, `medical_history`) and fills the demo patient's profile
  where NULL — an edited profile survives API restarts.
* Because seeding only fires on an empty hash, an API restart never resets a
  password changed later — and until the API runs once, a fresh database
  cannot log anyone in.

Demo credentials: `doctor@sleep.com`, `patient@sleep.com`,
`admin@sleep.com`, `patient2@sleep.com` — password `1234` (bcrypt of it,
plus JWT issuance, in [`AUTH_API.md`](AUTH_API.md)).

---

## Publisher Changes

The publisher now owns the session lifecycle. This was a deliberate choice:
the device is the only party that knows when a session truly begins and ends.

### New payload fields (every `sleep/*` reading)

| Field | Type | Purpose |
|---|---|---|
| `sessionId` | UUID string | Groups readings into a session; minted per process run |
| `seq` | integer | Monotonic per-session counter starting at 0; enables gap detection |
| `publishedAt` | integer (epoch ms) | Send time; the basis for real latency (`ts - published_at`) |

Background (`sleep/background`) messages carry `sessionId` and `publishedAt` but
**no `seq`** — they are statistics, not sensor readings, and the worker ignores
them entirely.

### Session events

| Topic | QoS | Payload |
|---|---|---|
| `session/start` | 1 | `{sessionId, event, patientId, deviceId, startedAt}` |
| `session/end` | 1 | `{sessionId, event, patientId, deviceId, endedAt, totalReadings, reason?}` |

`totalReadings` is `stats.total` — the exact number of readings the publisher
sent. The worker uses it as `expected_readings` so a dropped **trailing** run of
QoS 0 packets is still counted (deriving `expected` from `max(seq)+1` cannot see
them).

A **Last Will** is registered on `session/end` (QoS 1, retain off). If the
publisher process dies, the broker publishes it on the publisher's behalf, so the
session is still closed.

### Callback API fix

`mqtt.Client(...)` now receives `mqtt.CallbackAPIVersion.VERSION2` explicitly.
Paho 2.x otherwise defaults to VERSION1 and emits a `DeprecationWarning` — and
the existing `on_disconnect` signature is VERSION2-shaped, so under VERSION1 it
silently received the wrong arguments. `on_connect`/`on_disconnect` now test
`reason_code.is_failure`.

Authentication is applied only when `MQTT_USER` is non-empty, so the anonymous
local broker needs no credentials.

---

## Ingest Worker Design

### Persistent session

The worker connects with MQTTv5, `clean_start=False`, and
`SessionExpiryInterval=SESSION_EXPIRY` using the fixed `INGEST_CLIENT_ID`. The
broker therefore **queues QoS 1 and QoS 2 messages while the worker is offline**
and redelivers them on reconnect. QoS 0 is best-effort and is not queued
(mosquitto's `queue_qos0_messages` defaults to false).

### Broker-side session retention

The worker sets an explicit `SessionExpiryInterval`, but the **app** speaks MQTT
3.1.1 (Paho JS) and cannot set one — it relies purely on `cleanSession: false`.
To bound how long those sessions accumulate on the host, add to
`/etc/mosquitto/mosquitto.conf` (a host file, not tracked in this repo) and
restart Mosquitto:

```
persistent_client_expiration 2h
```

This reaps abandoned sessions after 2 hours while leaving any short disconnect
well inside the window, so queued QoS 1/2 still arrive when the app reconnects.
Mosquitto's own `persistence true` is already set in this config, so queued
messages also survive a broker restart.

### Threading

Paho's network thread only decodes JSON and pushes items onto a `queue.Queue`.
The main thread is the **single writer** to Postgres, so no DB locking is needed.
Readings and alerts are buffered and flushed on `FLUSH_MAX` rows or
`FLUSH_INTERVAL` seconds, whichever comes first.

### Idempotency

All inserts use `ON CONFLICT DO NOTHING` on `(session_id, seq)`. Redelivery after
a reconnect, or a worker restart, can never create duplicates.

### Session integrity

* On `session/start` the worker upserts the `sessions` row *before* any reading.
* If the worker joins mid-session (misses `session/start`), the first reading for
  an unknown `sessionId` triggers an implicit session upsert using its
  `publishedAt` as `started_at`, satisfying the foreign key.
* On `session/end` it aggregates `readings` and `alerts`, writes `session_stats`,
  and sets `sessions.ended_at`.

### Shutdown

`SIGINT`/`SIGTERM` flush buffered rows and exit **without** ending the session —
the publisher owns that. An open session means the broker still holds anything
undelivered. `session/start` and `session/end` are the only ways a session opens
or closes.

---

## QoS Delivery Accounting

`session_stats` is where the thesis claim becomes measurable:

```
expected_readings = publisher's totalReadings (exact)
received_readings = rows actually persisted
missing_readings  = expected - received        (QoS 0 packets lost in transit)
```

Because QoS 1/2 are protected by the broker's persistent session, `missing` should
account for QoS 0 losses — unless the worker is down past `SESSION_EXPIRY`, in
which case QoS 1/2 begin to be lost too.

Per-reading latency is available directly from the table:

```sql
SELECT tier,
       round(avg(extract(epoch FROM (ts - published_at)) * 1000)::numeric, 1) AS avg_latency_ms,
       count(*)
FROM readings
WHERE published_at IS NOT NULL
GROUP BY tier;
```

> **Caveat:** `publishedAt` comes from the publisher host clock and `ts` from the
> database host clock. On one machine they agree; across hosts, clock skew must
> be bounded (NTP) or eliminated (round-trip measurement) before the latency
> figure is defensible. See `PROJECT_OVERVIEW.md` → Latency measurement approach.

---

## Verification

Two full replays of `data/sleep_data_realistic.csv` (526 rows) were run.

**Scenario A — worker up throughout:**

| Metric | Result |
|---|---|
| `readings` | 526 |
| Tier split (Normal / Important / Critical) | 278 / 191 / 57 |
| `alerts` (Critical + Important) | 248 |
| `expected / received / missing` | 526 / 526 / 0 |
| Duplicate `(session_id, seq)` | 0 |
| `sessions.ended_at` | set |

**Scenario B — worker stopped, publisher replays, worker restarted:**

The broker queued the QoS 1/2 messages and redelivered them on reconnect; the
QoS 0 Normals were dropped.

| Metric | Result |
|---|---|
| `expected_readings` | 526 |
| `received_readings` | 248 (= 57 Critical + 191 Important) |
| `missing_readings` | 278 (= the QoS 0 Normal readings) |
| Duplicate `(session_id, seq)` | 0 |

Scenario B is the concrete demonstration that prioritised QoS improves delivery
of urgent data under an unreliable consumer.

---

## Files

| Path | Status | Role |
|---|---|---|
| `docker-compose.yml` | new | Postgres-only service, healthcheck, named volume |
| `.env.example` | new | Committed template (`.env.development` is gitignored) |
| `ingest/worker.py` | new | MQTT → Postgres ingest worker |
| `ingest/db.py` | new | Idempotent Postgres access layer |
| `ingest/requirements.txt` | new | `paho-mqtt`, `psycopg2-binary`, `python-dotenv` |
| `postgres/init/01_schema.sql` | modified | `seq`, `published_at`, unique keys, delivery columns |
| `publisher/publisher.py` | modified | Session lifecycle, `seq`/`publishedAt`, VERSION2, LWT |
| `api/` | new | Auth backend: `main.py` (FastAPI), `db.py` (users access + seeding), `security.py` (bcrypt + JWT), `config.py` (env) |
| `.gitignore` | modified | `.venv-dev/`, `__pycache__/`, `*.py[cod]` |

---

## Known Limitations / Next Steps

* **Tail loss when `totalReadings` is absent.** The `max(seq)+1` fallback cannot
  detect a dropped trailing QoS 0 run. The publisher always sends `totalReadings`,
  so this only applies to a Last-Will close with no clean `session/end`.
* **HRV.** Resolved 2026-11-05: `publisher/publisher.py` reads per-reading HRV
  from the committed dataset's `hrv` column (header `minute,spo2,hr,hrv,motion,event`).
  The `row.get("hrv", 35)` fallback applies only to a CSV without an `hrv`
  column — `publisher.load_csv` logs a loud warning when that happens
  (`docs/PROJECT_OVERVIEW.md`, Issue 3). True RMSSD values arrive with the watch.
* **`.env.development` is reused** as the compose env-file and the worker's
  dotenv source; a production setup should separate these.
* **No automated tests.** Verified manually via the two scenarios above.
