# SleepMonitor

A QoS-aware real-time sleep monitoring system built as a Final Year Project (FYP). The mobile app receives live physiological data (SpO2, heart rate, HRV, motion) from a Python publisher (`publisher/`) via MQTT and displays it to patients and doctors with role-based dashboards.

---

## Table of Contents

- [Run the demo](#run-the-demo)
- [Overview](#overview)
- [Architecture](#architecture)
- [Prerequisites](#prerequisites)
- [Installation](#installation)
- [Run the full stack](#run-the-full-stack)
- [Running the app](#running-the-app)
- [Test credentials](#test-credentials)
- [MQTT messages and QoS](#mqtt-messages-and-qos)
- [Project structure](#project-structure)
- [Documentation](#documentation)
- [Known limitations](#known-limitations)

---

## Run the demo

Server side is **one command** — Mosquitto broker, PostgreSQL, Auth API, ingest worker, publisher, and echo responder all start as one containerized stack. The Expo app is the only process you start by hand.

**First time on this machine?** Do the [one-time setup](#one-time-setup-fresh-laptop) below (env files + broker credentials), then come back here.

```bash
# Server — returns immediately; the first run builds the image (~2 min)
docker compose -f docker-compose.aws.yml --env-file .env.development \
  --profile local-db up -d --build

# Client
cd app && npx expo start
```

Scan the QR code with Expo Go (same Wi-Fi), then log in as `patient@sleep.com` / `1234` or `doctor@sleep.com` / `1234` (the seeded `patient2@sleep.com` / `1234` is the second patient for the optional dual-stream Garmin replay). Verify with `docker ps` — `sleep-postgres` must report `healthy` and every `sleep-*` container `Up`.

### Docker-free alternative

Prefer running each service by hand, one terminal at a time from a host venv? The complete flow — including system Mosquitto setup — lives in [`docs/RUN_TERMINAL.md`](docs/RUN_TERMINAL.md).

### AI recommendation demo

The AWS compose stack always includes `sleep-ai-demo`: every `AI_DEMO_INTERVAL`
seconds (default 60) it publishes a retained band per `role='patient'` account,
so the Home screen shows the band with no extra flag. The demo patient
(`AI_DEMO_PATIENT_ID`, default seeded `patient@sleep.com`) receives the rotating
synthetic band (`healthy → monitor → apnea`); every other patient —
`patient2@sleep.com` once their recorded night is ingested, and newly
registered accounts after their first stored session — receives the band
computed by the real model from that patient's most recent stored sleep session
in Postgres. Stored readings are evaluated on a row-order epoch timeline (30 s
per row) so dense nights pass the normal gates; a night that still fails the
full-night gates (e.g. the sparse 41-row Garmin replay) is published as a
best-effort band with `limitedData: true` + `quality` metadata and a visible
limited-data caveat in the app and Sleep Pattern Report/PDF. Only an account
with no stored session at all is skipped (app keeps `Awaiting nightly
analysis.`); no synthetic data is generated for non-demo patients.

```bash
# Print what the model says for a synthetic night (healthy | monitor | apnea | rotate)
.venv-dev/bin/python -m ai.demo --scenario apnea

# Or publish the synthetic band for one account (single-account synthetic mode)
.venv-dev/bin/python -m ai.demo --scenario monitor --publish \
  --patient-id 00000000-0000-0000-0000-000000000002 --host localhost

# Or one-shot --all-patients fan-out (needs DATABASE_URL): demo patient gets
# the synthetic scenario, other patients their latest stored-session band
.venv-dev/bin/python -m ai.demo --scenario apnea --publish --all-patients
```

Details: [`ai/README.md`](ai/README.md).

---

## Overview

SleepMonitor classifies sleep readings into four tiers and transmits them over MQTT with different Quality-of-Service (QoS) levels matching the clinical urgency of each event:

| Tier | Trigger Condition | MQTT Topic | QoS | Colour |
|---|---|---|---|---|
| Critical | SpO2 < 90% OR HR < 40 OR HR > 100 bpm | `patient/<uuid>/sleep/critical` | 2 — Exactly once | Red |
| Important | 90 ≤ SpO2 < 95% OR 40 ≤ HR < 50 OR 90 < HR ≤ 100 bpm OR HRV < 20 ms | `patient/<uuid>/sleep/important` | 1 — At least once | Amber |
| Normal | 95 ≤ SpO2 ≤ 100% AND 50 ≤ HR ≤ 90 bpm AND HRV ≥ 20 ms | `patient/<uuid>/sleep/normal` | 0 — Best effort | Green |
| Background | All other readings + periodic session stats | `patient/<uuid>/sleep/background` | 0 — Best effort | Grey |

`<uuid>` is the patient account UUID (`PATIENT_ID`). The Python publisher reads `data/sleep_data_realistic.csv`, assigns a tier, and publishes JSON payloads to the Mosquitto broker. The React Native app in `app/` subscribes over WebSocket (role-scoped namespaced topics, per-account credentials from login) and renders live vitals, an event log, session reports, and network diagnostics.

---

## Architecture

```
data/sleep_data_realistic.csv
      │
      ▼
Python Publisher  (publisher/)
  Reads rows → applies tier rules → publishes JSON to patient/<uuid>/...
      │
      │  TCP :1883 (per-account credentials on the locked stack)
      ▼
Mosquitto Broker  (locked container stack: passwd + ACL; laptop dev: anonymous)
      │
      │  WebSocket :9001 (client gets its mqtt credential at login)
      ▼
app/services/mqttService.js  (Paho JS client — per-role topic subscriptions)
      │
      ▼
app/context/SleepContext.js  (React Context — parseTopic + per-patient state)
      │
      ├── HomeScreen    — live vitals + SpO2 sparkline
      ├── DeviceScreen  — watch binding + Garmin Connect key card
      ├── AlertsScreen  — filterable Critical/Important event log
      ├── ReportScreen  — session statistics + tier distribution
      └── AdminNavigator — System (NetworkScreen: broker status + delivery/latency) + Users
```

### Role-based routing

`App.js` checks `AsyncStorage` / SecureStore for a persisted session on launch, then renders one of four branches:

| State | Rendered UI |
|---|---|
| Not logged in | `LoginScreen` |
| `role === 'doctor'` | `DoctorNavigator` — tabs: Patients (list → detail), Alerts, Profile |
| `role === 'admin'` | `AdminNavigator` — System (live Network view), Users, Profile |
| `role === 'patient'` | `PatientNavigator` — bottom tabs: Home / Device / Alerts / Report / Profile |

---

## Prerequisites

- **Node.js** ≥ 18
- **Expo CLI** — use `npx expo` (no global install needed)
- **Expo Go** app on your phone (iOS / Android), or an emulator
- **Docker** + **Docker Compose** — runs the entire server-side stack with one command
- Your laptop and phone must be on the **same Wi-Fi network**

Only the Docker-free [terminal-by-terminal flow](docs/RUN_TERMINAL.md) additionally needs **Mosquitto** as a system service and a **Python venv** with `paho-mqtt` / `uvicorn` installed manually.

---

## Installation

```bash
# Clone the repo
git clone <repo-url>
cd SleepMonitor

# Install app dependencies (the Expo project lives in app/)
cd app
npm install
```

The repository has **two runtimes**:

| Runtime | Where | How to run |
|---|---|---|
| Expo app | `app/` | `cd app && npx expo start` |
| Python (publisher, echo, ingest) | repo root | `.venv-dev/bin/python <script>` |
| Auth API (`api/`) | repo root | `.venv-dev/bin/uvicorn api.main:app --host 0.0.0.0 --port 8000` |

The containerized stack in [Run the full stack](#run-the-full-stack) replaces
the last two rows: one shared image runs the publisher, echo, ingest worker,
and Auth API as separate containers.

---

## Run the full stack

One command brings up **everything server-side** — Mosquitto broker,
PostgreSQL, Auth API, ingest worker, publisher, and echo responder — as one
containerized stack (`docker-compose.aws.yml`: the same compose file that
deploys to AWS, so a laptop rehearsal exercises the real deployment). The
only process you still run by hand is the Expo app.

**Prerequisites:** Docker is running, and the one-time setup below is done
(`.env.development` with `MQTT_AUTH_SECRET` + `GARMIN_KEY_ENC_KEY`,
`mosquitto/passwd` + `mosquitto/acl`, `app/.env.development`).

> The app **cannot log in unless Postgres and the Auth API are up** —
> credentials are bcrypt-verified against the database. The stack starts
> both. Everything past the login screen (MQTT streaming) is unaffected.

### One-time setup (fresh laptop)

> **One command does all of the below *and* starts the whole stack**
> (generates fresh secrets, syncs the broker auth files from the seeded
> accounts, never overwrites an existing env):
> `./deploy/bootstrap.sh`
> The script prints the `app/.env.development` values to paste (broker IP +
> API URL only — MQTT credentials are issued per account at login). The manual
> recipe below is kept for reference.

```bash
# 0. No system Mosquitto may hold ports 1883/9001 — retire it (sudo, once):
sudo systemctl disable --now mosquitto

# 1. Repo env (gitignored — see .env.example). Set POSTGRES_PASSWORD,
#    JWT_SECRET, MQTT_AUTH_SECRET (per-account broker credential secret),
#    GARMIN_KEY_ENC_KEY (Fernet key for patient Garmin keys):
cp .env.example .env.development
#   generate: JWT_SECRET / MQTT_AUTH_SECRET via `openssl rand -hex 32`;
#             GARMIN_KEY_ENC_KEY via `openssl rand -base64 32 | tr '+/' '-_'`

# 2. Broker auth files — the stack's broker is LOCKED (allow_anonymous false,
#    password_file + acl_file), so it refuses to start without
#    ./mosquitto/passwd AND ./mosquitto/acl. They are generated from the
#    database's users + doctor_patients rows (not hand-written):
docker compose -f docker-compose.aws.yml --env-file .env.development \
  --profile local-db up -d postgres
./deploy/sync-mqtt-auth.sh --no-reload    # DB → passwd + acl (owner 1883, mode 600)

# 3. App env (copy app/.env.example → app/.env.development): set
#    EXPO_PUBLIC_BROKER_IP + EXPO_PUBLIC_API_URL to this laptop's LAN IP.
#    No MQTT user/password keys — the login response supplies each account's
#    derived broker credential; the laptop's anonymous broker needs none.
```

Re-run `./deploy/sync-mqtt-auth.sh` after creating/linking accounts (then
reload the broker — the script does it by default; `--no-reload` skips).
`./deploy/bootstrap.sh --rotate-mqtt-password` rotates `MQTT_AUTH_SECRET` and
resyncs the broker files.

### Every run

```bash
# server side (returns immediately; the first run builds the image, ~2 min):
docker compose -f docker-compose.aws.yml --env-file .env.development \
  --profile local-db up -d --build

# client side (the only terminal):
cd app && npx expo start
```

`--profile local-db` starts the bundled Postgres service, and `--env-file` is
required on every compose call (compose auto-loads only `.env`, and profile
interpolation needs the file regardless).

Scan the QR code with Expo Go, log in as `patient@sleep.com` / `1234`, and
verify with `docker ps` — `sleep-postgres` must report `healthy` and every
`sleep-*` container `Up`. Home shows live vitals; the Network screen shows
measured delivery and estimated latency.

### Stack operations

| Action | Command |
|---|---|
| Replay the demo CSV fast (DB demos) | Set `PUBLISH_INTERVAL=0.05` in `.env.development`, then re-run `up -d` — only the publisher recreates |
| Watch a service | `docker logs -f sleep-publisher` (also `sleep-ingest`, `sleep-echo`) |
| Stop the stack | `docker compose -f docker-compose.aws.yml --env-file .env.development --profile local-db down` |
| Reset the database | Same `down -v` — schema reapplies from `postgres/init/` on the next boot |
| Recreate after env/code edits | Re-run `up -d --build` — compose only remakes changed containers |
| After account/link changes | `./deploy/sync-mqtt-auth.sh` (regenerates `mosquitto/passwd` + `mosquitto/acl`, SIGHUP reload; `--dry-run` / `--no-reload` flags) |
| Start/stop simulated watches | `./deploy/watch-up.sh --all` / `./deploy/watch-down.sh --all` (`deploy/watches.conf`, containers `sleep-pub-<device>`) |
| Garmin nightly pull (host cron) | `.venv-dev/bin/python -m garmin.patient_job --all --date YYYY-MM-DD` — date-idempotent: skips patients already `ok` for that date; managed cron retries at 07:17/09:17/12:17 `Asia/Kuala_Lumpur` (UTC box `17 23,1,4 * * *`, MYT `17 7,9,12 * * *`; see `docs/DEMO_SETUP.md` §6.2) |
| Install/repair Garmin worker + cron lines | `./deploy/garmin-worker-setup.sh [--dry-run]` — runs automatically in `deploy-staging` on each push to `staging`; installs `api/requirements.txt` + `publisher/requirements.txt` into `.venv-dev`; logs to repo-local `logs/garmin-worker.log` (see `docs/DEMO_SETUP.md` §6.2, `docs/CI_CD.md`) |

Authenticated tap of the live pipeline (the broker is locked, so anonymous
`mosquitto_sub` is refused; topics are namespaced per patient):

```bash
SECRET="$(grep '^MQTT_AUTH_SECRET=' .env.development | cut -d= -f2-)"
PW="$(MQTT_AUTH_SECRET="$SECRET" .venv-dev/bin/python -c \
  'import os; from api.mqtt_auth import credentials_for_service; print(credentials_for_service("ingest", os.environ["MQTT_AUTH_SECRET"])["password"])')"
docker run --rm --network host eclipse-mosquitto:2.1.2-alpine \
  mosquitto_sub -h 127.0.0.1 -p 1883 -u svc-ingest -P "$PW" -t 'patient/+/sleep/#' -v
```

(`svc-ingest` is read-only for `patient/+/sleep/#` + `patient/+/session/#`; the
credential is derived from `MQTT_AUTH_SECRET` — see `docs/MQTT_SETUP.md` §6.)

To run any service by hand instead (host venv, system Mosquitto), follow
[`docs/RUN_TERMINAL.md`](docs/RUN_TERMINAL.md) — including switching the
active `DATABASE_URL` and `MQTT_HOST` lines in `.env.development` to their
`localhost` variants after you `docker compose down`.

---

## Running the app

```bash
cd app

# Start the Expo dev server
npx expo start

# Or run directly on a platform
npx expo run:android
npx expo run:ios
npx expo start --web
```

Scan the QR code with Expo Go on your phone, or press `a` for Android emulator / `i` for iOS simulator.

---

## Test credentials

| Role | Email | Password |
|---|---|---|
| Doctor | `doctor@sleep.com` | `1234` |
| Patient | `patient@sleep.com` | `1234` |
| Admin | `admin@sleep.com` | `1234` |
| Patient 2 (Garmin replay) | `patient2@sleep.com` | `1234` |

Password `1234` is stored as a **bcrypt hash (cost 12)** in
`users.password_hash` and verified server-side by the Auth API —
[`docs/AUTH_API.md`](docs/AUTH_API.md) covers endpoints, JWT claims, and the
security matrix. All four accounts are fixed as the seeded demo accounts; the
project monitors a single patient with a single watch in evaluation, while
the optional dual-stream demo uses the seeded second patient
`patient2@sleep.com` (`00000000-0000-0000-0000-000000000004`, unlinked until
`POST /auth/link-doctor`) with a bound device for a recorded Garmin Venu 3
replay (`docs/design/garmin-venu3-integration.md`).

Sessions persist across app restarts: the user object via `AsyncStorage`
and the 12-hour JWT + per-account MQTT credential via `expo-secure-store`
(device Keychain/Keystore, with an AsyncStorage fallback on web). Logout clears
them. On the locked stack each login also returns that account's derived MQTT
credential (`mqtt: {username, password}` — no broker password is baked into
the app); re-run `./deploy/sync-mqtt-auth.sh` after creating or linking
accounts so the broker accepts them.

---

## MQTT messages and QoS

Every reading is classified into one of four tiers (see the table in
[Overview](#overview)) and published as a JSON payload containing the vitals,
a classifier `reason` for alerts, cumulative session stats, and the QoS level
used. Topics are namespaced per patient (`patient/<uuid>/sleep/<tier>`); the
app subscribes its role's namespaced topics at QoS 2 with
`cleanSession: false`, so the broker never downgrades critical traffic and
queues QoS 1/2 messages while the app is offline. On the locked stack the
broker enforces per-account ACLs (patient own namespace; doctor linked
patients; admin read-only; service accounts per topic).

Full payload schema, field reference, topic map, credential/ACL model, and
reconnection behaviour: [`docs/MQTT_SETUP.md`](docs/MQTT_SETUP.md).

---

## Project Structure

```
SleepMonitor/
├── app/                              # Expo React Native app (own project root)
│   ├── App.js                        # Root — auth state, role-based routing
│   ├── index.js                      # Expo entry point
│   ├── app.json                      # Expo config (new arch enabled, package IDs)
│   ├── .env.example                  # EXPO_PUBLIC_BROKER_IP + EXPO_PUBLIC_API_URL templates
│   ├── auth/
│   │   └── apiAuth.js                # DB-backed login (POST /auth/login via api/), AsyncStorage session + JWT, latest-readings fetch
│   ├── context/
│   │   └── SleepContext.js           # Global MQTT state + persisted latest-session seed — useSleep() hook
│   ├── services/
│   │   ├── mqttService.js            # Paho WebSocket MQTT client + publish()
│   │   ├── exportSessionReport.js    # Session PDF builder + native share (patient + doctor)
│   │   ├── exportPatternReport.js    # Nightly pattern PDF builder + native share
│   │   └── saveToDevice.js           # SAF download of a built PDF (Android, one-time folder grant)
│   ├── data/
│   │   └── patients.js               # Seeded roster; one entry carries a patientId
│   ├── navigation/
│   │   └── DoctorNavigator.js        # Doctor tabs: Patients stack + Alerts
│   ├── components/
│   │   ├── VitalCard.js              # Reusable vital metric display card
│   │   └── EventLog.js               # Shared alert/event list (patient + doctor)
│   ├── hooks/
│   │   └── useNow.js                 # 1 s re-render tick (LIVE badges, last seen)
│   └── screens/
│       ├── LoginScreen.js
│       ├── HomeScreen.js             # Live vitals + SpO2 sparkline; persisted last night on focus (patient)
│       ├── AlertsScreen.js           # Event log (thin wrapper around EventLog)
│       ├── ReportScreen.js           # Session statistics + PDF export (patient)
│       ├── NetworkScreen.js          # Broker status + measured metrics (patient)
│       └── doctor/
│           ├── PatientListScreen.js  # Roster — live values for the streaming patientId
│           ├── PatientDetailScreen.js# Patient detail — live overlay + report export
│           └── DoctorAlertsScreen.js # Alert inbox for the live session
│
├── data/                             # Datasets
│   ├── sleep_data.csv                # ML/training set (has sleep-stage labels)
│   ├── sleep_data_realistic.csv      # Demo + DB ingestion set
│   └── generate_data.py              # Writes sleep_data_realistic.csv
│
├── publisher/                 # MQTT publisher
│   ├── publisher.py                  # Namespaced topics, session lifecycle, seq/publishedAt, derived creds
│   ├── tier_rules.py                 # Single source of truth: tier thresholds + QoS
│   └── echo.py                       # patient/<uuid>/qos/ping → qos/pong latency relay
│
├── ingest/                           # MQTT patient/+/... → PostgreSQL ingest worker
├── api/                              # Auth backend — FastAPI, bcrypt + JWT, MQTT creds, Garmin keys (docs/AUTH_API.md)
├── garmin/                           # Recorded-night adapter, Personal API fetcher, nightly patient_job.py
├── deploy/                           # bootstrap, deploy-update, sync-mqtt-auth, garmin-worker-setup, watch-up/down + watches.conf, build-apk
├── mosquitto/                        # Locked broker config (server-local passwd + acl generated, gitignored)
├── postgres/init/01_schema.sql       # Database schema (applied on first boot; incl. devices, garmin_keys)
├── benchmark/                        # Latency benchmark harness (single-clock)
├── docker-compose.yml                # PostgreSQL service (Docker, host-venv dev)
├── docker-compose.aws.yml            # Full server-side stack (broker + Postgres + services)
├── .env.example                      # Python env template (copy to .env.development)
└── docs/                             # ARCHITECTURE, DATA_MODEL, DATABASE, AUTH_API, MQTT_SETUP, DEMO_SETUP, …
```

---

## Documentation

| Doc | Contents |
|---|---|
| [`docs/PROJECT_OVERVIEW.md`](docs/PROJECT_OVERVIEW.md) | Project status, verification results, roadmap |
| [`docs/DEMO_SETUP.md`](docs/DEMO_SETUP.md) | Demo accounts, data path, runbook, env, limitations |
| [`docs/DEVICE_TESTING.md`](docs/DEVICE_TESTING.md) | Manual on-device QA checklist (incl. isolation, Garmin card, launcher) |
| [`docs/ARCHITECTURE.md`](docs/ARCHITECTURE.md) | App bootstrapping, state shape, component responsibilities |
| [`docs/DATA_MODEL.md`](docs/DATA_MODEL.md) | Payload fields, topic namespace, app state mapping |
| [`docs/MQTT_SETUP.md`](docs/MQTT_SETUP.md) | Broker configuration, topic map, credentials/ACLs, payload schema, QoS rationale |
| [`docs/DATABASE.md`](docs/DATABASE.md) | Postgres schema, ingest worker, QoS delivery accounting; users + garmin_keys |
| [`docs/AUTH_API.md`](docs/AUTH_API.md) | Login API: endpoints (incl. MQTT creds + Garmin key), JWT design, security matrix |
| [`docs/RUN_TERMINAL.md`](docs/RUN_TERMINAL.md) | Docker-free, one-terminal-each run (host venv), incl. Mosquitto broker setup |
| [`docs/NFR_EVIDENCE.md`](docs/NFR_EVIDENCE.md) | Citable NFR evidence and stated limitations |
| [`docs/CI_CD.md`](docs/CI_CD.md) | CI/CD pipeline, server setup, deploy/rollback |
| [`docs/BENCHMARK_V1_HISTORY.md`](docs/BENCHMARK_V1_HISTORY.md) | History of the v1 latency benchmark |
| [`docs/design/real-use-hardening.md`](docs/design/real-use-hardening.md) | Pilot hardening design (isolation, launcher, Garmin per-user pull) |
| [`ai/README.md`](ai/README.md) | AI recommendation module: nightly guidance bands + demo mode |
| [`benchmark/README.md`](benchmark/README.md) | Latency benchmark harness: single-clock methodology, results |

---

## Known Limitations

| Issue | Impact | Planned Fix |
|---|---|---|
| ~~Mock authentication~~ | **Fixed — DB-backed login** (`api/` FastAPI): bcrypt (cost 12) in `users.password_hash`, 12h HS256 JWT, per-account MQTT credentials at login; demo password `1234` is still weak, and dev transport is plain HTTP | Change demo password + rotate `JWT_SECRET`/`MQTT_AUTH_SECRET` + add TLS (reverse proxy or `uvicorn --ssl-*`) before a real deployment |
| Broker ACLs are a static snapshot | New accounts cannot connect and new doctor links cannot read until `./deploy/sync-mqtt-auth.sh` runs; an unlinked doctor keeps read access until the same re-sync; one shared `MQTT_AUTH_SECRET` mitigates to coarse revocation | Run the sync after onboarding changes (closed-pilot runbook, `docs/DEMO_SETUP.md` §6.1); dynamic auth deferred |
| Local dev has no MQTT isolation | The laptop native broker is anonymous with no ACLs; per-patient isolation is enforced on the locked container stack only | Verify isolation on the stack (`docs/DEVICE_TESTING.md` §I); local dev pattern stays documented |
| Garmin is nightly batch, not live | Each patient's own Personal API key is stored Fernet-encrypted and pulled by a host-cron job after the night (`garmin/patient_job.py`); `garmin/` stays out of the public image and the job needs the host venv | Approved pilot scope expansion; recorded/batch replay only, never a live-wearable claim |
| Two-account on-device checklist pending | Roster is API-backed (`GET /patients`) with a device-bound live overlay, per-patient state/alerts and linked-patient MQTT subscriptions; two concurrent patients/streams are covered by `tests/test_dual_stream.py`, but the two-account on-device checklist has not been run | Run the checklists in `docs/DEVICE_TESTING.md` before demo day |
| No app tests | No JS safety net for regressions (server logic has pytest suites) | Add Jest unit tests + Maestro E2E |
| Android package is `com.anonymous.*` | Cannot be submitted to Play Store | Update `app.json` before release |
