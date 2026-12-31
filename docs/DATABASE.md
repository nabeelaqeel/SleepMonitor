# Database & Ingest Pipeline

How MQTT readings are persisted to PostgreSQL, and how end-to-end QoS
delivery is measured.

**Last updated:** 2026-12-31
**Branch:** `staging` (unified watch/source model + Connect IQ pairing tables; base `feature/real-use` per-patient MQTT namespace + `garmin_keys`)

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
      │  patient/<uuid>/session/start ──┐
      │  patient/<uuid>/sleep/{critical,important,normal} (QoS 2/1/0, seq, publishedAt)
      │  patient/<uuid>/sleep/background (QoS 0) │
      │  patient/<uuid>/session/end (+ totalReadings) │
      │  MQTT Last Will → patient/<uuid>/session/end  │   (crash safety)
      │                                │
      ▼                                │
Mosquitto broker  :1883                │  persistent session
      │  TCP                           │  (clean_start=False,
      ▼                                │   SessionExpiryInterval=3600)
ingest/worker.py  ─── queue.Queue ────►│  Paho network thread enqueues
      │                                │  single writer thread drains
      ▼                                │
PostgreSQL  :5432  (sessions, readings, alerts, session_stats; devices, watches, watch_sources; garmin_keys; ciq_pairing_requests, ciq_device_tokens)
```

The topic patient UUID is authoritative for attribution (`ingest/worker.py:287-319`);
the payload `patientId` must match the topic or the message is dropped, and the
`devices` registry is cross-checked (warn-keep).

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
| `MQTT_AUTH_SECRET` | api, worker, publisher, echo, ai | Per-account broker credential secret (`api/config.py:41-43`; `api/mqtt_auth.py:48-57`). Empty = anonymous local dev; on the container stack it derives `p-<uuid>` / `d-<uuid>` / `a-<uuid>` / `svc-*` passwords and the sync script writes `mosquitto/passwd` + `mosquitto/acl` (`docs/MQTT_SETUP.md` §6) |
| `MQTT_USER` / `MQTT_PASSWORD` | worker, publisher, echo, ai | **Optional ad-hoc override only** — normally unset (accounts derive their own credentials from `MQTT_AUTH_SECRET`); empty for the anonymous local broker |
| `GARMIN_KEY_ENC_KEY` | api, host Garmin job | Fernet key (urlsafe-base64 32 bytes) encrypting `garmin_keys.api_key_enc` (`api/config.py:45-47`). Unset/invalid → `/garmin/*` answers 503; login unaffected |
| `CIQ_PUBLIC_BASE_URL` | api | Optional public HTTPS base returned by `POST /ciq/pair/claim` as `endpoint`/`sessionEndpoint` (`api/config.py:58`; committed empty in `.env.example:31`). Empty falls back to the incoming request origin — set it for a staging tunnel or production domain so the claimed endpoints are stable |
| `INGEST_CLIENT_ID` | worker | Fixed client ID required to resume the persistent session |
| `SESSION_EXPIRY` | worker | MQTTv5 `SessionExpiryInterval` (seconds) — how long the broker queues QoS 1/2 while the worker is down |
| `FLUSH_INTERVAL` / `FLUSH_MAX` | worker | Batch flush trigger (seconds / rows) |
| `PATIENT_UUID` | *(legacy)* | Still present in the env templates (`…0002`) but no longer read by the ingest worker — the old unbound-device fallback was removed; the topic patient is authoritative (`ingest/worker.py:287-319`) |
| `DEVICE_ID` | worker, publisher | Session device label (only the payload fallback; attribution is from the topic) |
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
(`…0001`) to the seeded patient (`…0002`) by default (`01_schema.sql:219-220`);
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

### Devices & Garmin keys

`devices` is the same `device_id` → `patient_id` registry
(`01_schema.sql:56-61`, `api/db.py:120-129`; one patient may own several
devices). `POST /devices/bind` refuses cross-patient rebinds with 409
(`api/db.py:544-587`) and attaches the bound device as a `demo_band` watch
source (`api/main.py:528`), `GET /devices` lists only the caller's rows
oldest-first plus the additive `watches` grouping (`api/db.py:761-814`), and
`DELETE /devices/{device_id}` removes a caller-owned row — deleting the
caller's derived `garmin-<patient_uuid>` row also deletes their `garmin_keys`
row in the same transaction, and deleting a Connect IQ device revokes its
device tokens and prunes an emptied watch (`api/main.py:554-568`,
`api/db.py:860-888`). `PUT /garmin/key` auto-binds the caller's
`garmin-<patient_uuid>` device (`Garmin Connect`) so the watch is listed
immediately and attaches it as a `garmin_connect` watch source; a conflicting
row owned by another patient is left untouched and the key still saves
(`api/main.py:617-646`). Ingest uses the registry as a cross-check only; the
MQTT topic namespace identifies the patient (`docs/DATA_MODEL.md`).

### Unified watch / source model and Connect IQ pairing

Four additive tables (`postgres/init/01_schema.sql:63-85,181-208`; mirrored
with `CREATE TABLE IF NOT EXISTS` in `api/db.py:130-156,216-249` so existing
databases upgrade on API start). `devices` keeps its exact shape and
`ingest/` is untouched — `watches`/`watch_sources` are read/written only by
the API.

| Table | Columns / keys | Notes |
|---|---|---|
| `watches` | `watch_id` UUID PK default `uuid_generate_v4()`, `patient_id` UUID NOT NULL FK `users(user_id)` `ON DELETE CASCADE`, `display_name` VARCHAR(100), `created_at` TIMESTAMPTZ | One row per physical watch; `idx_watches_patient` on `patient_id` (`01_schema.sql:74`). `display_name` stays NULL unless the patient supplies one at pairing (the app renders “My watch”). |
| `watch_sources` | `watch_id` UUID NOT NULL FK `watches(watch_id)` `ON DELETE CASCADE`, `kind` VARCHAR(20) NOT NULL `CONSTRAINT watch_sources_kind_check CHECK (kind IN ('garmin_connect', 'connect_iq', 'demo_band'))`, `device_id` VARCHAR(100) NOT NULL **UNIQUE** FK `devices(device_id)` `ON DELETE CASCADE`, `created_at` TIMESTAMPTZ; PK `(watch_id, kind)` | One ingestion `device_id` per source kind per watch; deleting the `devices` row cascades the source row. Named three-kind check (`postgres/init/01_schema.sql:79-80`; mirrored `api/db.py:148-149`); `_WATCH_KINDS` lists the same three (`api/db.py:605`). PK `(watch_id, kind)` allows one `demo_band` per watch — a second demo device id creates a second watch (accepted, `docs/DATA_MODEL.md`). |
| `ciq_pairing_requests` | `request_id` UUID PK default `uuid_generate_v4()`, `code_hash` CHAR(64) NOT NULL UNIQUE, `device_id` VARCHAR(100) NOT NULL UNIQUE, `status` VARCHAR(16) NOT NULL default `'pending'` `CHECK (status IN ('pending', 'confirmed', 'consumed'))`, `patient_id` UUID FK `users(user_id)` `ON DELETE CASCADE`, `created_at`, `expires_at` NOT NULL, `confirmed_at`, `consumed_at` | Only `SHA-256(code)` is stored; `device_id` is the reserved `ciq-<uuid4>` (the `devices` row is created at confirm). `idx_ciq_pairing_expires` on `expires_at` (`01_schema.sql:197-198`); expired pending rows are pruned opportunistically when a new code is minted (`api/db.py:906-954`). |
| `ciq_device_tokens` | `token_hash` CHAR(64) PK, `device_id` VARCHAR(100) NOT NULL UNIQUE FK `devices(device_id)` `ON DELETE CASCADE`, `created_at` TIMESTAMPTZ, `last_used_at` TIMESTAMPTZ, `revoked_at` TIMESTAMPTZ | One long-lived device-scoped token per device (`smon_ciq_v1_…`, stored only as SHA-256 hex); lookup touches `last_used_at` and requires a live `devices` row and `revoked_at IS NULL` (`api/db.py:1129-1147`). |

**Constraint migration (idempotent widening, before the backfill).**
Existing databases created with the old two-kind check are widened by a
DO-block in `ensure_setup()` (`api/db.py:157-198`): any
`watch_sources_kind_check(_[0-9]+)?` or kind-related `CHECK` constraint is
dropped and the named
`watch_sources_kind_check CHECK (kind IN ('garmin_connect','connect_iq','demo_band'))`
is added; a constraint that already admits all three kinds is left untouched
(re-running startup is a no-op). Widening only — no existing row can fail
revalidation.

**Backfill (idempotent, runs on every API start after DDL).**
`ensure_setup()` calls `_backfill_watches` (`api/db.py:199,672-722`), which
takes transaction-scoped advisory locks and only touches `devices` rows that
have no `watch_sources` row yet:

1. `devices.device_id LIKE 'garmin-%'` → attach as `garmin_connect` to the
   patient's oldest watch lacking that source, else create a watch;
2. the known legacy CIQ id `venu3-ciq-001` → attach as `connect_iq` the same
   way (Garmin rows are processed first, so a patient holding both gets one
   watch with two sources);
3. every remaining un-sourced `devices` row (`sleepband-001`, `venu3-001`,
   custom binds) → attach as `demo_band` (oldest watch lacking that kind,
   else a new watch; ordered by `created_at, device_id`) — every bound device
   now belongs to a watch, and “Other devices” is only a fallback for
   old-API/unmapped rows;
4. re-running startup is a no-op (NOT EXISTS + unique keys).

**Attach / detach paths.** `PUT /garmin/key` calls
`ensure_watch_source(patient_id, "garmin_connect", garmin-<uuid>)`
(`api/main.py:640-641`, `api/db.py:744-758`); `POST /devices/bind` calls
`ensure_watch_source(patient_id, "demo_band", device_id)` after
`bind_device` succeeds (`api/main.py:513-530`, `api/db.py:744-758`) —
creating the patient's watch if none exists, idempotent on same-patient
rebind, cross-patient still 409 with no source; `POST /ciq/pair/confirm`
creates the `devices` row (display name `Connect IQ`), the `connect_iq`
source and the watch atomically (`api/db.py:980-1065`); `DELETE
/devices/{device_id}` deletes the device's CIQ token rows and prunes any
watch left with no sources (`api/db.py:860-888,824-835`). The new pairing flow
never mints `venu3-ciq-001`: each pairing request reserves a unique
`ciq-<uuid4>` (`api/db.py:906-954`); the old id remains only as a legacy
staging backfill/fallback.

**Queries stay additive.** `GET /devices` returns the flat `devices` array
unchanged plus `watches` (`api/main.py:532-542`); `GET /patients` keeps every
existing roster field including flat `devices` and adds per-patient `watches`
(`api/db.py:1325-1348,1386`). `ingest/db.py:ensure_registry()` and
`ingest/worker.py` attribution are unchanged — `devices` remains the flat
attribution map, and `watches`/`watch_sources` are API-only presentation
grouping.

`garmin_keys` is the pilot table for per-patient Garmin Personal API keys
(`postgres/init/01_schema.sql:168-179`; mirror migration in
`api/db.py:200-215` with `CREATE TABLE IF NOT EXISTS`, so existing databases
upgrade on API start):

| Column | Type | Notes |
|---|---|---|
| `patient_id` | UUID (PK), FK `users(user_id)` `ON DELETE CASCADE` | One key row per patient |
| `api_key_enc` | BYTEA NOT NULL | **Fernet** token of the Personal API key (`GARMIN_KEY_ENC_KEY`); never selected into API responses and never logged |
| `key_last4` | VARCHAR(4) | Display hint only (`•••• 1234`), never the key |
| `expires_on` | DATE, nullable | Optional patient-supplied advisory expiry |
| `status` | VARCHAR(16) NOT NULL, default `'active'` | `CHECK (status IN ('active', 'invalid'))` — `invalid` only after HTTP 401/403 from Garmin; re-saving the key resets to `active` |
| `updated_at` | TIMESTAMPTZ NOT NULL | Last key save |
| `last_fetch_at` / `last_fetch_night` | TIMESTAMPTZ / DATE | Last nightly job attempt and its sleep calendar date |
| `last_fetch_status` | VARCHAR(120) | Bounded code: `queued` (set on save/re-save by `PUT /garmin/key`, `api/db.py:1164-1199`), then `ok`, `no_data`, `auth_failed`, `rate_limited`, `adapter_refused:<Class>`, `publish_failed` (`garmin/patient_job.py:135-150,270-286,289-443`). The every-minute host worker consumes `queued` via `status='active' AND last_fetch_status='queued'` (`garmin/patient_job.py:225-237,501-508,605-606`; `docs/DEMO_SETUP.md` §6.2). The three morning `--all` retries select only due rows via `list_due_keys(night)` (`status='active' AND (last_fetch_night IS DISTINCT FROM <night> OR last_fetch_status IS DISTINCT FROM 'ok')`; `garmin/patient_job.py:70-71,207-223,607-608`): rows already `ok` for that night are skipped, `no_data`/failures/other nights retry, and an empty due set prints `no due garmin_keys rows for <night> — nothing to do` exit 0 (`:613-618`). |

The API's `/garmin/key|status` endpoints are patient-only and return only
`key_last4` + status fields (`api/main.py:617-667`, `api/db.py:1164-1263`); the
plaintext key exists only inside the PUT request (encrypted immediately) and
inside the nightly host job (decrypted in memory just before the token
exchange, `garmin/patient_job.py:116-132`). Secrets env names:
`MQTT_AUTH_SECRET` and `GARMIN_KEY_ENC_KEY` (`api/config.py:41-47`,
`.env.example:45-49,89-92`).

---

## Publisher Changes

The publisher now owns the session lifecycle. This was a deliberate choice:
the device is the only party that knows when a session truly begins and ends.

### New payload fields (every `patient/<uuid>/sleep/*` reading)

| Field | Type | Purpose |
|---|---|---|
| `sessionId` | UUID string | Groups readings into a session; minted per process run |
| `seq` | integer | Monotonic per-session counter starting at 0; enables gap detection |
| `publishedAt` | integer (epoch ms) | Send time; the basis for real latency (`ts - published_at`) |

Background (`patient/<uuid>/sleep/background`) messages carry `sessionId` and `publishedAt` but
**no `seq`** — they are statistics, not sensor readings, and the worker ignores
them entirely.

### Session events

| Topic | QoS | Payload |
|---|---|---|
| `patient/<uuid>/session/start` | 1 | `{sessionId, event, patientId, deviceId, startedAt}` |
| `patient/<uuid>/session/end` | 1 | `{sessionId, event, patientId, deviceId, endedAt, totalReadings, reason?}` |

`totalReadings` is `stats.total` — the exact number of readings the publisher
sent. The worker uses it as `expected_readings` so a dropped **trailing** run of
QoS 0 packets is still counted (deriving `expected` from `max(seq)+1` cannot see
them).

A **Last Will** is registered on `patient/<uuid>/session/end` (QoS 1, retain
off; `publisher/publisher.py:135-138`). If the publisher process dies, the
broker publishes it on the publisher's behalf, so the session is still closed.

### Callback API fix

`mqtt.Client(...)` now receives `mqtt.CallbackAPIVersion.VERSION2` explicitly.
Paho 2.x otherwise defaults to VERSION1 and emits a `DeprecationWarning` — and
the existing `on_disconnect` signature is VERSION2-shaped, so under VERSION1 it
silently received the wrong arguments. `on_connect`/`on_disconnect` now test
`reason_code.is_failure`.

Authentication is resolved per service: an explicit `MQTT_USER`/`MQTT_PASSWORD`
override wins; otherwise the publisher derives `p-<PATIENT_ID>`, the ingest
worker `svc-ingest`, echo `svc-echo` and the AI publisher `svc-ai` from
`MQTT_AUTH_SECRET` (`publisher/publisher.py:68-81`, `ingest/worker.py:115-126`,
`publisher/echo.py:71-85`, `ai/mqtt.py:33-46`). When `MQTT_AUTH_SECRET` is unset
the connection is anonymous, so the local broker needs no credentials.

---

## Ingest Worker Design

### Subscriptions and attribution

The worker subscribes `patient/+/sleep/#` at QoS 2 and `patient/+/session/#` at
QoS 1 (`ingest/worker.py:136-144`). `parse_topic` (`ingest/worker.py:104-112`)
extracts the patient UUID from the topic; an unknown/malformed topic is dropped
with a warning, and a payload `patientId` that contradicts the topic patient is
dropped without persisting either identity (`ingest/worker.py:166-172`). The
topic patient is verified against `users` before inserts (`ingest/db.py:79-85`),
and the device registry is cross-checked — a mismatched or unbound device warns
while the topic patient still wins (`ingest/worker.py:287-319`). The old
unbound-device fallback to seeded `PATIENT_UUID` is removed.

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
| `postgres/init/01_schema.sql` | modified | `seq`, `published_at`, unique keys, delivery columns; additive `watches`/`watch_sources`/`ciq_pairing_requests`/`ciq_device_tokens` |
| `publisher/publisher.py` | modified | Session lifecycle, `seq`/`publishedAt`, VERSION2, LWT |
| `api/` | new | Auth backend: `main.py` (FastAPI), `ciq.py` (Connect IQ bridge + pairing), `db.py` (users/devices/watches/pairing access + seeding), `security.py` (bcrypt + JWT), `config.py` (env) |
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
* **Broker auth files are synced, not live.** `mosquitto/passwd` + `mosquitto/acl`
  are generated from `users` + `doctor_patients` by `./deploy/sync-mqtt-auth.sh`;
  account/link changes take effect only after the next sync + reload
  (`docs/MQTT_SETUP.md` §6.3, `docs/DEMO_SETUP.md` §6.1). The laptop dev broker
  stays anonymous with no isolation.
* **No automated tests.** Verified manually via the two scenarios above
  *(historical note: a pytest suite now covers the server logic — see
  `docs/NFR_EVIDENCE.md` §4).*
