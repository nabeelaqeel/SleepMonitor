# Project Overview

A QoS-aware real-time sleep monitoring system built as a Final Year Project (FYP).

**Last updated:** 2026-12-31

---

## What It Is

A Python publisher reads a dataset (`data/sleep_data_realistic.csv` for demos),
uses `publisher/tier_rules.py` to assign each reading to one of four
clinical tiers, and publishes it over MQTT at a Quality-of-Service level matching
that tier's urgency. An Expo React Native app (`app/`) subscribes to the broker
over WebSocket and renders patient and doctor dashboards.

The synthetic dataset remains the evaluation corpus. The demo additionally
supports a **dual-stream, two-patient** setup: the seeded synthetic patient and
a second patient on an optional **recorded Garmin Venu 3 overnight session**
replayed through the same MQTT pipeline (`data/garmin/<night>.csv` or the
per-patient `data/garmin/patients/<uuid>/<night>.csv`, normalised by
`garmin/adapter.py`; recorded batch replay, not live wearable monitoring;
`event = unlabeled`, no apnea claim). Since `feature/real-use` each patient can
store their own Garmin Personal API key (Fernet-encrypted) and a nightly host
job (`garmin/patient_job.py`) pulls that patient's previous night — an approved
pilot scope expansion ([`docs/design/real-use-hardening.md`](design/real-use-hardening.md);
earlier scope: [`docs/design/garmin-venu3-integration.md`](design/garmin-venu3-integration.md)).

Optionally, a **Connect IQ foreground collector** on the Venu 3 (Monkey C,
`connectiq/collector/`) relays live vitals through the `api/ciq.py` bridge
(`POST /ciq/reading` + `POST /ciq/session`) into the same MQTT pipeline — an
additive **live vitals relay**, not the evaluation path. A watch can now be
paired from inside the SleepMonitor app (code shown on the watch → entered in
My Device; `POST /ciq/pair/*`), receiving a server-minted `ciq-<uuid4>`
device id and a long-lived device-scoped token; one physical watch is modelled
as `watches` with `garmin_connect` / `connect_iq` / `demo_band` source rows
(one consolidated **Add a connection** card on My Device; addendum:
[`docs/design/devices-page-cleanup.md`](design/devices-page-cleanup.md)),
while `devices`
stays the flat attribution map (design:
[`docs/design/ciq-in-app-onboarding-and-unified-devices.md`](design/ciq-in-app-onboarding-and-unified-devices.md)).
The watch→phone→HTTPS leg sits **outside the MQTT QoS evaluation** (QoS 2
delivery claims remain proven only on the synthetic corpus per
`benchmark/README.md`), `event = unlabeled` with no apnea labels, SpO2 stays
hourly (no SpO2 gain), motion is recorded but ignored by tier rules, and the
recorded-night dual-stream replay remains the demo backbone/fallback
([`docs/design/ciq-venu3-live-source.md`](design/ciq-venu3-live-source.md)).

Every MQTT stream lives under the patient's account namespace
(`patient/<patient_uuid>/...`) and the container broker enforces per-account
credentials + topic ACLs (`docs/MQTT_SETUP.md` §6).

| Tier | Trigger Condition | MQTT Topic | QoS | Colour |
|---|---|---|---|---|
| Critical | SpO2 < 90% OR HR < 40 OR HR > 100 bpm | `patient/<uuid>/sleep/critical` | 2 — Exactly once | Red |
| Important | 90 ≤ SpO2 < 95% OR 40 ≤ HR < 50 OR 90 < HR ≤ 100 bpm OR HRV < 20 ms | `patient/<uuid>/sleep/important` | 1 — At least once | Amber |
| Normal | 95 ≤ SpO2 ≤ 100% AND 50 ≤ HR ≤ 90 bpm AND HRV ≥ 20 ms | `patient/<uuid>/sleep/normal` | 0 — Best effort | Green |
| Background | All other readings + periodic session stats | `patient/<uuid>/sleep/background` | 0 — Best effort | Grey |

**Thesis claim:** routing clinically urgent data at higher QoS improves the
reliability of critical-event delivery compared with uniform (non-prioritised)
transmission.

---

## Architecture

```
data/sleep_data_realistic.csv           (evaluation corpus, synthetic stream)
data/garmin/<night>.csv                 (optional recorded Venu 3 replay stream)
data/garmin/patients/<uuid>/<night>.csv (nightly per-patient job output, gitignored)
      │                                  ↑ garmin/adapter.py ← <night>.json (raw under data/garmin/raw/)
      ▼  classifies tier → selects QoS
publisher/ (publisher.py + tier_rules.py)   — one instance per patient/stream
      │  patient/<PATIENT_ID>/... topics; per-account creds from MQTT_AUTH_SECRET
      │  TCP :1883
      ▼
Mosquitto broker  (locked container stack: per-account passwd + mosquitto/acl;
                   laptop dev: anonymous native broker, no ACL isolation)
      │
      │  WebSocket :9001 (client gets its mqtt credential at login)
      ▼
app/services/mqttService.js  (Paho JS client — per-role topic subscriptions)
      │
      ▼
app/context/SleepContext.js  (React Context — parseTopic + per-patient state + persisted latest-session seed + per-session delivery)
      │
      ├── HomeScreen     live vitals + SpO2 sparkline + last-persisted-night seed on focus
      ├── DeviceScreen   unified watch cards/source rows + Connect IQ pairing form + doctor link + Garmin Connect key card
      ├── AlertsScreen   filterable Critical/Important event log
      ├── ReportScreen   session statistics + timeline + PDF export
      ├── ProfileScreen  rename + logout
      ├── AdminNavigator → System (NetworkScreen: broker status + delivery/latency) + Users
      └── DoctorNavigator → tabs: Patients (list → detail) + Alerts + Profile

optional live branch (outside the MQTT QoS evaluation — live vitals relay only):
connectiq/collector/ (Venu 3 foreground app) ─ HTTPS POST /ciq/pair/* (code claim) + /ciq/reading|session
      → api/ciq.py ─ publish → Mosquitto broker
      ↑ app confirms code: POST /ciq/pair/confirm (patient JWT) → watches / watch_sources
```

### Role-based routing

`App.js` reads `AsyncStorage` (user) and SecureStore (JWT + MQTT credential) on launch, then renders one
of four branches:

| State | Rendered UI |
|---|---|
| Not logged in | `LoginScreen` |
| `role === 'doctor'` | `DoctorNavigator` — tabs: Patients (list → detail, PDF export), Alerts, Profile |
| `role === 'admin'` | `AdminNavigator` — System (live Network view), Users, Profile |
| `role === 'patient'` | `PatientNavigator` — bottom tabs: Home / Device / Alerts / Report / Profile |

---

## Repository Map

```
app/                        Expo React Native app (own project root)
  App.js                    auth gate → Login / PatientTabs / DoctorStack
  index.js                  Expo entry point
  app.json                  Expo config (new arch, package IDs)
  .env.example              EXPO_PUBLIC_BROKER_IP template (copy to .env.development)

  auth/apiAuth.js           database-backed login (bcrypt + JWT + mqtt creds via api/), AsyncStorage session + SecureStore token/creds, Garmin key + latest-readings calls, CIQ pair confirm
  services/mqttService.js   Paho WebSocket client (credentials + per-role topics passed by SleepContext)
  context/SleepContext.js   parseTopic + per-patient live state + persisted latest-session seed (`GET /readings/latest`) + per-session delivery, useSleep() hook

  screens/
    LoginScreen.js
    HomeScreen.js           live vitals + SpO2 sparkline + persisted seed on focus
    DeviceScreen.js         unified watch cards (Garmin/Connect IQ/Demo band source rows), consolidated "Add a connection" card (expandable method forms), doctor link
    AlertsScreen.js         Critical/Important event log
    ReportScreen.js         session stats, timeline, PDF export
    ProfileScreen.js        rename + logout
    AcknowledgementScreen.js first-launch disclaimer
    admin/NetworkScreen.js  broker status + measured per-stream delivery/latency
    admin/AdminUsersScreen.js  admin user list/create
    doctor/PatientListScreen.js    seeded patient list + live overlay
    doctor/PatientDetailScreen.js  patient detail + session PDF export
    doctor/DoctorAlertsScreen.js   per-patient live-session alert inbox
    doctor/alertHistory.js    live/persisted alert merge (patient-scoped dedupe)
    doctor/rosterLive.js      roster LIVE overlay join

  components/VitalCard.js   reusable vital metric card
  components/EventLog.js    shared event list (patient + doctor)
  components/ReportExportSheet.js  export sheet — per-report Share + Save actions
  services/exportSessionReport.js  session PDF builder + native share
  services/exportPatternReport.js  nightly pattern PDF builder + native share
  services/saveToDevice.js         SAF download of a built PDF (Android)
  data/patients.js          seeded doctor roster
  navigation/DoctorNavigator.js   doctor tabs (Patients stack + Alerts + Profile)
  navigation/AdminNavigator.js    admin tabs (System stack + Users + Profile)

data/                       datasets + generator
  sleep_data.csv            primary ML/training dataset (sleep-stage labels)
  sleep_data_realistic.csv  demo + DB-ingestion dataset (no stage labels); evaluation corpus
  generate_data.py          writes sleep_data_realistic.csv
  garmin/<night>.json       redacted recorded-night fixture (real night 2026-12-23 held local-only, not committed)
  garmin/<night>.csv        adapter output replayed by the second publisher (local-only for the real night)
  garmin/sample_night.json  12-minute hand-written SAMPLE fixture (committed; not a real recording)
  garmin/raw/<uuid>/        per-patient raw Personal API responses (gitignored)
  garmin/patients/<uuid>/   per-patient fixtures/CSVs from garmin/patient_job.py (gitignored)

garmin/                     OPTIONAL RECORDED-NIGHT REPLAY ADAPTER + FETCHER
  adapter.py                redacted fixture JSON → minute-level CSV (resample, 5-min fill bound, refusals)
  fetch_personal_api.py     Personal API fetcher (manual per-night; raw responses gitignored)
  patient_job.py            nightly per-patient job: decrypt key → fetch/adapt → bind device → publish once

connectiq/                  OPTIONAL CONNECT IQ LIVE WATCH SOURCE (Venu 3, Monkey C)
  collector/                foreground collector: pairing state machine (code request/claim) + 1-min rows + session events over HTTPS
  spike/                    Stage 0 feasibility spike (archived)

tests/                      pytest suites (incl. test_ciq_pairing.py, test_ciq_bridge.py, test_ciq_provision.py, test_garmin_patient_job.py, test_mqtt_auth.py, test_mqtt_sync.py, test_echo.py; DB-backed tests self-skip without Postgres)

publisher/           THE REAL PIPELINE
  publisher.py              reads CSV, owns namespaced topics + session lifecycle, derived broker creds
  tier_rules.py             single source of truth: tier thresholds + QoS
  echo.py                   patient/<uuid>/qos/ping → qos/pong relay for the app latency probe
  requirements.txt

ingest/                     DATABASE INGEST
  worker.py                 MQTT patient/+/... → Postgres, topic-patient attribution, persistent session, single writer
  db.py                     idempotent Postgres access layer
  requirements.txt

api/                        AUTH (FASTAPI, HOST VENV) — see docs/AUTH_API.md
  main.py                   FastAPI app — auth endpoints, mqtt creds block, /readings/latest, /garmin/*, /devices* (with additive watches), /ciq/* router
  ciq.py                    Connect IQ bridge + pairing endpoints (`/ciq/pair/request|claim|confirm`, `/ciq/reading`, `/ciq/session`), device-token auth
  db.py                     users/devices/watches+watch_sources/roster/garmin_keys/CIQ pairing+tokens + latest-session snapshot access, idempotent seeding/migrations/backfill
  security.py               bcrypt hash/verify, HS256 JWT (12h expiry)
  mqtt_auth.py              per-account MQTT credential derivation + broker ACL generation (stdlib)
  config.py                 loads .env.development first (DATABASE_URL, JWT_SECRET, MQTT_AUTH_SECRET, GARMIN_KEY_ENC_KEY, CIQ_PUBLIC_BASE_URL)
  requirements.txt

deploy/                     SERVER OPERATIONS
  bootstrap.sh              fresh server: env + secrets + broker auth sync + stack start
  deploy-update.sh          update an existing stack + verification (namespaced broker tap)
  sync-mqtt-auth.sh         DB users/doctor_patients → mosquitto/passwd + mosquitto/acl + broker reload
  watches.conf              multi-watch registry (device_id | patient_id | csv | loop | interval)
  watch-up.sh / watch-down.sh  start/stop sleep-pub-<device> publisher containers
  ciq-provision.py          SleepCollector.SET writer: standalone --api-base = pairing-only SET (no login); legacy --base-url/--endpoint staging provisioning unchanged
  build-apk.sh              EAS/APK build helper

mosquitto/                  broker config (locked) + generated passwd/acl (gitignored, server-local)
postgres/init/01_schema.sql database schema (seq, published_at, password_hash, delivery columns, garmin_keys, watches/watch_sources, CIQ pairing/token tables)
docker-compose.yml          postgres only (host-venv dev)
docker-compose.aws.yml      full server-side stack (broker + Postgres/TEST + api/ingest/publisher/echo + always-on ai-demo)
Makefile                    common dev tasks

benchmark/                  single-clock MQTT QoS benchmark (v2, measured)
  run_benchmark.py          real publisher/subscriber, netem, outage, resume, wire counters
  analyze_benchmark.py      join/dedupe, gates, recovery metrics, summaries, plots
  results_v2/               canonical 75-run main study (v2)
  results_v2_sensitivity/   canonical 12-run 1 msg/s study
  calibration_v2/           B/C stock-vs-AF_UNIX calibration (gate PASS)

.env.example                environment template (no secrets)
docs/                       ARCHITECTURE, DATA_MODEL, DATABASE, AUTH_API, MQTT_SETUP, PROJECT_OVERVIEW
  design/garmin-venu3-integration.md  Garmin Venu 3 replay + dual-stream design
```

---

## Component Status

| Component | Status | Notes |
|---|---|---|
| App authentication | Working | DB-backed login: bcrypt in `users.password_hash`, 12h JWT from the `api/` FastAPI service; session persisted via `AsyncStorage` + SecureStore. Login/register/Google now also return the account's derived `mqtt` credential block (`docs/AUTH_API.md`). API must be running before login |
| Per-account MQTT isolation (pilot hardening, B-lite) | Working (offline-tested; on-device pending) | Namespaced topics `patient/<uuid>/...`; HMAC-derived credentials (`api/mqtt_auth.py`), generated `mosquitto/passwd` + `mosquitto/acl` (`deploy/sync-mqtt-auth.sh`), `acl_file` added to the locked broker config; publisher/echo/ingest/AI/app updated. Offline tests: `tests/test_mqtt_auth.py`, `tests/test_mqtt_sync.py`, `tests/test_api_mqtt_credentials.py`, `tests/test_echo.py`, extended `tests/test_publisher_contract.py` / `tests/test_ingest_worker.py` / `tests/test_dual_stream.py`. On-device two-account isolation checklist pending (`docs/DEVICE_TESTING.md` §I); static ACL sync limitation (`docs/DEMO_SETUP.md` §6.1) |
| Watch launcher (pilot hardening, A) | Working (dry-run tested) | `deploy/watches.conf` + `deploy/watch-up.sh` / `watch-down.sh`: one config line per simulated watch, one detached `sleep-pub-<device>` container, host Garmin CSV bind-mounted read-only at `/data/watch.csv`, publisher derives credentials from `PATIENT_ID` + `MQTT_AUTH_SECRET` (no credential edits). Server-side run verified via `--dry-run`; end-to-end launcher run on the stack pending |
| Patient — Home | Working | Live vitals, SpO2 sparkline, tier card; on patient mount / Home focus `GET /readings/latest` seeds the last persisted session from Postgres (`currentData.lastUpdated: 'Last synced'`, stats, last-10 SpO2, last-120 timeline, Critical/Important eventLog cap 50; `lastPublishedAt` guard keeps newer live MQTT; `docs/ARCHITECTURE.md`) |
| Patient — Device screen | Partial | Unified watch cards (one per watch: `Garmin Connect — nightly recorded` / `Connect IQ — live relay` / `Demo band — simulated/replay` source rows with per-source Remove; “Other devices” only as old-API/unmapped fallback), one consolidated **Add a connection** card listing only missing source kinds — every method row starts collapsed; tap to expand one at a time, a method hides once bound and returns after its source Remove, all three attached → card hidden + “All connection methods added — remove a source to change it” hint (`docs/design/devices-page-cleanup.md`); Connect IQ code form (`POST /ciq/pair/confirm`), demo-band bind (`POST /devices/bind`, now attaches a `demo_band` source), Garmin key form (`PUT /garmin/key`, attaches `garmin_connect`), doctor pairing (`POST /auth/link-doctor`; once linked the My Doctor card hides the pairing form and offers **Remove** → `DELETE /auth/my-doctor`). API endpoints offline/DB-tested (`tests/test_api_devices.py`, `tests/test_api_garmin.py`, `tests/test_api_pairing.py`, `tests/test_ciq_pairing.py`); manual checklist `docs/DEVICE_TESTING.md` §I/§K — on-device CIQ pairing A4 passed 2026-12-31; app-UI screenshot items (§K K11–K17) pending app rebuild (`./deploy/build-apk.sh --staging --install`) |
| Patient — Alerts | Working | Filterable event log |
| Network diagnostics (admin System tab) | Working | Delivery measured from `seq` vs publisher `stats`; latency is estimated `RTT/2` via `echo.py` (patient probes only; admin/doctor show `—`) |
| Patient — Report | Untested | Timeline chart + PDF export (`expo-print` / `expo-sharing`); PDF tiers render display labels (`TIER_LONG_LABELS`: Critical Events / Moderate Events / Low Priority Readings; Important→Moderate, Normal→Low Priority, raw QoS topic strings kept; `app/services/exportSessionReport.js:39,91-142`); export sheet offers Share + Save to device (`expo-file-system` SAF, Android: first save opens a one-time Downloads-folder grant then saves silently — on Android 11+ the system picker may refuse to select the Downloads root, so select or create a subfolder inside it instead; the grant works identically). On-device check pending |
| Doctor dashboards | Partial | Roster with a live overlay, Alerts tab and session PDF export; per-patient state and patient-scoped alert dedupe/labels support two concurrent patients (synthetic + Garmin replay) with their own bound devices and linked-patient MQTT subscriptions; detail chips render one per unified watch from additive `watches` (`PatientDetailScreen.js`, roster passes it through) with flat `devices` fallback and live mapping unchanged; stages 3–4 covered by `tests/test_dual_stream.py`, two-account on-device checklist pending |
| Garmin Venu 3 replay (optional) | Partial | `garmin/adapter.py` normalises a redacted night fixture to the minute-CSV contract (`event = unlabeled`, 5-min fill bound, named refusals), covered by `tests/test_garmin_adapter.py`. Personal API path: manual `garmin/fetch_personal_api.py` (`tests/test_fetch_personal_api.py`) **plus** the per-patient nightly job `garmin/patient_job.py` (decrypt stored key → fetch/adapt → bind `garmin-<full-uuid>` → publish once; statuses `ok\|no_data\|auth_failed\|rate_limited\|adapter_refused\|publish_failed`, `tests/test_garmin_patient_job.py`). Real night 2026-12-23 is captured and adapted **local only** (not committed; 41-row sparse replay — its AI last-sleep band is best-effort, flagged `limitedData` with the app/report caveat); committed fixture is the 12-minute hand-written sample (`data/garmin/sample_night.json`). Host cron lines are auto-installed/updated by `deploy-staging` via `deploy/garmin-worker-setup.sh` (`.github/workflows/ci.yml:270-287`), logging to repo-local `logs/garmin-worker.log` (`docs/DEMO_SETUP.md` §6.2, `docs/CI_CD.md`): every-minute `--queued` plus three morning `--all` retries at 07:17/09:17/12:17 `Asia/Kuala_Lumpur` (converted to server-local cron hours; UTC box `17 23,1,4 * * *`), date-idempotent via `list_due_keys(night)` so retries skip patients already `ok` for the date; dual-stream E2E/QA pending; recorded batch replay, not live wearable, not evaluation corpus (`docs/design/real-use-hardening.md`) |
| Connect IQ live source (optional) | Partial (in-app pairing + unified watch/source model implemented; on-device acceptance A4 passed 2026-12-31) | `connectiq/collector/` foreground Venu 3 app (pairing state machine: code request/claim, `ciq_*` Storage keys, 401 → re-pair; numeric mode enum + `.equals` string comparisons after the `25cd35f` Monkey C fix) + `api/ciq.py` bridge (`POST /ciq/pair/request|claim|confirm`, `/ciq/reading`, `/ciq/session`): device-scoped `smon_ciq_v1_…` tokens stored SHA-256-hashed, legacy 12 h patient-JWT path transitional; classify via `publisher/tier_rules.py`, publish at `TIER_QOS`; `tests/test_ciq_pairing.py`, `tests/test_ciq_bridge.py`, `tests/test_ciq_provision.py`. Unified `watches`/`watch_sources` schema (+ idempotent legacy backfill) with additive `watches` on `GET /devices`/`GET /patients` (`docs/DATABASE.md`); API + app + collector test/compile-verified; **on-device A4 passed 2026-12-31** (pair → 7 rows accepted; delete source → 401 → re-pair; code legibility confirmed; design note §10; app-side screenshot checklist items still manual in `docs/DEVICE_TESTING.md` §K). Additive **live vitals relay** — the watch→phone→HTTPS leg is outside the MQTT QoS evaluation, `event = unlabeled` (no apnea labels), SpO2 hourly, motion recorded but ignored by tier rules; the recorded-night dual-stream replay remains the demo backbone/fallback. Evidence/caveats: `docs/design/ciq-venu3-live-source.md`, `docs/design/ciq-in-app-onboarding-and-unified-devices.md` |
| MQTT client | Working | Per-install persisted client ID, `cleanSession: false`, per-role namespaced topic subscriptions at QoS 2 (patient own namespace; doctor per linked patient; admin read grants), credentials from login/refresh, exponential-backoff reconnect |
| Python publisher | Working | Runs; namespaced topics + LWT `patient/<id>/session/end`, `seq`/`publishedAt`, derived `p-<uuid>` credentials. HRV restored — the demo dataset's third vital was mislabeled `rr` and every reading fell back to 35 ms (Issue 3, resolved). One instance per patient/stream (`PATIENT_ID`, `DEVICE_ID`, `CSV_PATH`, `LOOP_CSV`) |
| Classifier | Working | The real pipeline uses `publisher/tier_rules.py` — SpO2 + HR + HRV thresholds in one shared module; the legacy simulation classifier is retired (removed) |
| Mosquitto broker | Working | Container stack: `eclipse-mosquitto:2.1.2-alpine` with locked `mosquitto.conf` (per-account `passwd` + `acl`, `docs/MQTT_SETUP.md` §6). Laptop dev: native system broker on `:1883`/`:9001`, anonymous (no isolation) |
| PostgreSQL schema | Working | Extended with `seq`, `published_at`, unique keys, delivery columns, `devices`, `watches`/`watch_sources` (named `watch_sources_kind_check` on `garmin_connect`/`connect_iq`/`demo_band` with idempotent widening migration + three-pass backfill), `ciq_pairing_requests`/`ciq_device_tokens`, and `garmin_keys` (`docs/DATABASE.md`) |
| Ingest worker | Working | `ingest/worker.py` — subscribes `patient/+/sleep/#` (Q2) + `patient/+/session/#` (Q1); topic patient authoritative, payload `patientId` mismatch dropped, device registry cross-check warns; verified end-to-end (see `docs/DATABASE.md`), dual-session covered by `tests/test_dual_stream.py` |
| Single-clock benchmark | Complete (v2) | 75/75 main + 12/12 sensitivity runs; 0 hard-gate failures; 7 netem band warnings + 1 `$SYS` note; paho wake-up offset calibrated (AF_UNIX, gate PASS) |
| Benchmark v1 (simulation + frozen stock-paho runs) | Removed | Code and results deleted from `main`; frozen at the `benchmark-v1-frozen` tag, history in `docs/BENCHMARK_V1_HISTORY.md` |
| Repository hygiene | Clean | `.venv/` untracked, 1060 → ~40 tracked files, app moved to `app/`, datasets to `data/` (with the generator); benchmark reduced to the canonical v2 study |
| Docker / compose | Working | `docker-compose.aws.yml` runs the full server-side stack (broker, optional `--profile local-db` Postgres, api/ingest/publisher/echo, and the always-on `ai-demo` service — no profile — publishing a retained band per `role='patient'` account each `AI_DEMO_INTERVAL` seconds: the demo patient (`AI_DEMO_PATIENT_ID`, default seeded `patient@sleep.com`) from the rotating synthetic night, every other patient from their latest stored sleep session on a row-order 30 s/row epoch timeline, skipped/logged only while none exists, sparse nights yielding a best-effort band flagged `limitedData` with the app/report caveat); `docker-compose.yml` runs Postgres only for the host-venv flow; deploy scripts in `deploy/` (`docs/CI_CD.md`) |
| CI/CD pipeline | Working | `.github/workflows/ci.yml` + `docs/CI_CD.md`: checks/test/build-push, staging auto-deploy (syncs `/opt/SleepMonitor` + runs `deploy/garmin-worker-setup.sh` before `deploy-update.sh --image`), prod tag-gated deploy; image = code + demo CSV + the tracked AI demo model (secrets stay server-local) |
| Latency metrics | Measured (two levels) | App shows the live `RTT/2` estimate; authoritative one-way numbers come from the single-clock benchmark v2 |

Status legend: **Working** · **Partial** · **Untested** · **Stub** · **Retired** · **Complete** · **Misleading** · **Fabricated** · **Not live** · **Parked**

---

## Repository State

```
master (f37f470)                            pushed (tag fyp1 at 557e0d7)
  └── staging (33d826c)                     integration branch
        └── feature/real-use                active work branch (HEAD; pilot-hardening edits uncommitted)
feature/garmin-source                        merged to staging (Garmin replay design + adapter/fetcher)
project/phase2 (059e724)                    earlier phase-2 branch (ancestor of feature/garmin-source)
feature/docker-cicd-infra (fcd4fcc)         parked archive (Docker / CI / AWS)
```

- Remote is named **`SleepMonitor`** — matching the GitHub repo name. There is no `origin`.
- Tag `fyp1` → `557e0d7` (tested prototype; contains no Docker, CI, or AWS).
- `feature/real-use` branches from `staging` (`33d826c`, which carries the
  Docker/CI/CD stack and the Garmin Venu 3 replay work) and carries the
  pilot-hardening changes uncommitted — per-patient MQTT isolation (B-lite),
  watch launcher (A), per-patient Garmin keys + nightly job (C), and docs.
  Integration goes via `staging → master` PR.
- `project/phase2` branches from `master` and carries the project files forward from
  `fcd4fcc`: the Report timeline + PDF export, doctor screens, `sleepTimeline` state,
  the `publisher/` pipeline, and project docs.
- Cleanup done: `.venv/` is untracked and gitignored (files kept locally),
  `CLAUDE.md` is untracked (like `.claude/`), and the legacy root files
  (`classifier.py`, `test.py`, `evaluation_results.json`) plus the stub
  `backend-api/` are deleted. The repo is reorganised: `app/`, `data/`
  (datasets + generator), `benchmark/`.
- Benchmark v2 is the canonical study (`results_v2/`,
  `results_v2_sensitivity/`); the v1 code and frozen outputs were removed
  from `main` and preserved at the `benchmark-v1-frozen` tag — see
  `docs/BENCHMARK_V1_HISTORY.md`.

---

## Known Issues

Ranked by impact on the FYP.

### 1. Latency values are fabricated and directionally wrong — ✅ Resolved
Previously `app/context/SleepContext.js:117` hardcoded `12 / 28 / 45 ms` (and inverted
vs real MQTT behaviour), with the same figures in `NetworkScreen.js` and `README.md`.

**Fix:** the app now samples round-trip time via a ping/echo probe. It publishes a `patient/<own-uuid>/qos/ping` every second (cycling QoS 2 → 1 → 0; patient accounts only), `publisher/echo.py` replies on `patient/<uuid>/qos/pong`, and the context times the trip with the monotonic `performance.now()`
clock and stores the window **median** of `RTT/2`. Both timestamps are on the phone, so
clock skew cancels. Delivery is likewise measured from distinct `seq` vs the publisher's
`stats` delta. The app labels these strictly as **estimates**; the thesis figures come
from the single-clock benchmark.

### 2. Evaluation measures a different classifier than the app runs — ✅ Resolved by replacement
The retired simulation (`evaluation.py` — line refs preserved at the
`benchmark-v1-frozen` tag; history in `docs/BENCHMARK_V1_HISTORY.md`)
classified using SpO2 **and** heart rate **and**
HRV. `publisher/tier_rules.py` now implements the same three signals
in one shared module, so the shipped rules and the simulated evaluation agree.
The simulated evaluation is retired;
the single-clock benchmark imports `publisher/tier_rules.py`, so its
tiers describe the pipeline that actually runs.

**Impact:** none on v1 benchmark results; no shared-classifier extraction is
needed for the thesis measurement. The stale classifier remains only in the
historical simulation.

### 3. HRV is always 35 — ✅ Resolved
`publisher/publisher.py` extracts

```python
hrv = float(row.get("hrv", 35))
```

and the committed `data/sleep_data_realistic.csv` had **no `hrv` column** — its
third vital was labeled `rr`, a leftover of an earlier generator version that
misnamed the HRV series (apnea episodes push it to 10–18: exactly the RMSSD ms
pattern; a respiration rate never behaves that way). The generator source was
later renamed to `hrv`, but the CSV was never regenerated, so every published
reading carried the constant fallback `35` — from 2026-10-16 to 2026-11-05 —
while SpO2/HR/motion kept varying normally, hiding the miss.

**Resolution:** the file was regenerated in place with `data/generate_data.py`
(seed 42). The value stream is byte-identical to the old file — only the header
changed, to `minute,spo2,hr,hrv,motion,event` (`bo`→`spo2`, `rr`→`hrv`). The
publisher default `CSV_PATH` now points at this file, `.env.development` loading
is anchored at the repo root (it used to load only when launched from the repo
root), `load_csv` warns loudly when a loaded CSV has no `hrv` column, and
`EXPECTED_DATASET_SHA256` in `benchmark/run_benchmark.py` was updated
deliberately (the completed calibration runs recorded under
`benchmark/calibration_v2/` keep the old hash as history). The tier
distribution is unchanged (57 Critical / 191 Important / 278 Normal): in this
dataset HRV < 20 ms always coincides with the apnea SpO2 drop that already
triggers the tier, but real `hrv` values now reach the payload, the database
and the nightly `rmssd_*` features. The earlier suggestion `row.get("rr", 35)`
relied on the mislabeled column name and is superseded.

> True HRV (RMSSD) is a watch-side computation from beat-to-beat intervals.
> The pipeline treats `hrv` as pass-through everywhere (payload schema,
> `tier_rules`, `SleepContext`, `ai/features.py`); when a real watch streams,
> only field mapping is needed — an RMSSD computation module is added only if
> it reports raw IBI/PPG instead of a ready-made value.

### 4. `backend-api` is a stub but is wired into compose — ✅ Resolved
`backend-api/` contained only a `Dockerfile` and `.dockerignore`; `src/` was empty
and there was no `package.json`. It has been deleted as part of the repository
cleanup. The Docker/CI stack now lives on `staging` (`docker-compose.aws.yml`,
`deploy/`, `.github/workflows/ci.yml`, `docs/CI_CD.md`) and carries into
`feature/real-use`, so nothing references the deleted stub.

### 5. End-to-end QoS is not actually enforced — ✅ Resolved
`app/services/mqttService.js` previously subscribed without a QoS option (defaulting to QoS 0).

**Fix:** the client now subscribes its role's namespaced topics at QoS 2 (effective QoS = min(publish QoS, 2))
and connects with `cleanSession: false`, so QoS 1/2 messages are queued while the app is
offline and redelivered on reconnect. Delivery is measured per tier, so the end-to-end
guarantee is visible in the app and verifiable by disconnecting/reconnecting the app
while the publisher runs. Since `feature/real-use` the container broker enforces the
namespace with per-account ACLs (`docs/MQTT_SETUP.md` §6).

### 6. Evaluation runs against unused topics — ✅ Resolved by replacement
The retired simulation published and subscribed on `eval/*`
(`evaluation.py:81-85` at the `benchmark-v1-frozen` tag). The app subscribes its
namespaced `patient/<uuid>/...` topics. The legacy simulation is retired; the benchmark
uses `bench/*` topics and a dedicated measuring subscriber, so benchmark
traffic never enters the app topics. End-to-end app delivery is checked
separately on-device.

**Impact:** none on v1 benchmark results. Benchmark and product traffic are
deliberately isolated.

### 7. Payload timestamp cannot be used for timing — ✅ Resolved
`publisher/publisher.py` now emits an epoch-millisecond `publishedAt` field
alongside the human-readable `timestamp`. The app's live latency uses the ping/echo
probe rather than `publishedAt`, because the phone and laptop clocks are not
synchronised and one-way deltas would be dominated by skew.

### 8. Connection state is never invalidated — ✅ Resolved
`onConnectionLost` now sets `connected = false`, the status is surfaced to the context,
and the client reconnects with exponential backoff (1 s → 10 s cap) on a stable per-install
client ID.

### 9. Repository clutter — ✅ Resolved
Root `classifier.py` (a misnamed MQTT experiment script, not a classifier),
`test.py` (a 5-line scratch file), `evaluation_results.json` (simulated
constants), the stub `backend-api/`, and the Docker leftovers were deleted.
`.venv/` (1013 files, committed by accident) is untracked and gitignored, the
Expo app moved to `app/`, datasets to `data/` (with `generate_data.py`), and
`evaluation.py` to `benchmark/` (later removed entirely with v1 — see
`docs/BENCHMARK_V1_HISTORY.md`). The unused `mqtt` and
`react-native-vector-icons`
npm dependencies were removed. Tracked files: 1060 → ~40.

### 10. No automated tests — ⚠️ Partially resolved
Python server logic now has a pytest suite (`tests/`, `benchmark/tests/`,
`ai/tests/`; full sweep `.venv-dev/bin/python -m pytest tests/ benchmark/tests/ ai/tests/ -q`
— 718 passed at the last run, 2026-12-31, local Postgres up, 0 skipped). The
app still has **no Jest unit tests and no Maestro E2E suite**; on-device
behaviour rests on the manual checklist in `docs/DEVICE_TESTING.md`.

### 11. Netem absolute latency includes a paho wake-up offset — ✅ Measured, bypassed in v2
`paho-mqtt 2.1.0` uses an internal AF_INET socketpair on `127.0.0.1` for
cross-thread wake-ups. With `tc netem` on `lo`, the one-byte wake-up is delayed
too, so v1 (stock paho) netem absolute latency included roughly **23 ms** of
client-side offset. The cause is supported by source inspection, a runtime
check and a calibration: the v2 stock-vs-AF_UNIX B/C calibration measured the
offset at **22.9–24.0 ms** for every QoS level and switched the harness to a
non-loopback **AF_UNIX** socketpair by default, so v2 netem values carry no
client-side offset. Clean latency was never affected. See
`benchmark/README.md` §16 and `docs/BENCHMARK_V1_HISTORY.md`.

### 12. Global MQTT topics + one shared broker credential — ✅ Resolved (pilot hardening, with limits)
Previously every topic was global (`sleep/#`, `session/#`, `qos/ping|pong`,
`sleep/recommendation`) and all clients (publisher/ingest/echo/AI/app) shared a
single `sm` broker user baked into the app and `.env.development`; the broker
had no ACL file, so any client could read or write any stream.

**Fix (B-lite on `feature/real-use`):** topics are namespaced
`patient/<patient_uuid>/...`; broker credentials are per-account HMAC-derived
from a server-only `MQTT_AUTH_SECRET` (`api/mqtt_auth.py`); `deploy/sync-mqtt-auth.sh`
generates server-local `mosquitto/passwd` + `mosquitto/acl` from `users` +
`doctor_patients`; the locked `mosquitto/mosquitto.conf` gained
`acl_file /mosquitto/config/acl`; publisher/echo/ingest/AI/app and the soak
harness were updated; login returns each caller's own `mqtt` credential.
**Remaining limits:** broker auth is a static snapshot (re-run the sync after
account/link changes; unlinked doctors keep read access until re-sync), one
shared secret derives all credentials (coarse per-user revocation), patient app
and watch share the patient credential, and the laptop dev broker is still
anonymous with no isolation. Isolation is verified on the locked stack only;
on-device two-account checklist pending (`docs/DEVICE_TESTING.md` §I). Details:
`docs/MQTT_SETUP.md` §6, `docs/DEMO_SETUP.md` §6.1, `docs/design/real-use-hardening.md`.

---

## Roadmap

| Priority | Work | Rationale |
|---|---|---|
| 1 | AI recommendation module (`ai/`: Random-Forest risk model — probability → Healthy / Monitor / See Doctor → QoS 0/1/2) | Core deliverable — replaces fixed SpO2 thresholds with a calibrated risk score (`CalibratedClassifierCV`, SpO2 < 88 rule override, hybrid PhysioNet + scaled `data/generate_data.py` data) |
| 2 | Single-clock latency benchmark — ✅ Complete (v2) | The panel's explicit ask — authoritative numbers for the write-up. 75/75 main + 12/12 sensitivity runs, AF_UNIX offset calibrated (gate PASS), 0 hard gates; v1 withdrawn to `benchmark-v1-frozen` |
| 3 | On-device end-to-end demo (app disconnect/reconnect delivery + latency + per-account isolation checklist) | Confirms the QoS claim under interruption and the pilot isolation guarantee (`docs/DEVICE_TESTING.md`) |
| 4 | AWS deployment via GitHub Container Registry + SSH — CI/CD stack landed on `staging` (`.github/workflows/ci.yml`, `docker-compose.aws.yml`, `docs/CI_CD.md`); staging deploy + existing-server env/sync rollout pending | Learner Lab cannot use the legacy ECR pipeline |
| 5 | Automated tests (Issue 10) — ✅ Python suites landed (718 passed, 2026-12-31); Jest/Maestro for the app still pending | Regression safety net |
| 6 | Garmin Venu 3 recorded-night replay (tracked in `docs/design/garmin-venu3-integration.md` + `docs/design/real-use-hardening.md`) — adapter, dual-stream correctness, Personal API fetcher, per-patient encrypted keys + nightly `garmin/patient_job.py` landed; real night 2026-12-23 captured **local only** (not committed). Replay E2E/QA pending; host cron auto-installed by `deploy-staging` (`deploy/garmin-worker-setup.sh`, `.github/workflows/ci.yml:270-287`); once a night is stored, the always-on `sleep-ai-demo` loop computes that patient's post-night recommendation from the latest stored session on a row-order 30 s/row epoch timeline — sparse nights (e.g. the 41-row Garmin replay) yield a best-effort band flagged `limitedData` with the app/report caveat, never a synthetic band | Optional real-data replay source for the live MQTT QoS demo; evaluation corpus stays the synthetic dataset |
| 7 | Pilot hardening (per-patient isolation, watch launcher, per-user Garmin pull) — code + offline tests on `feature/real-use`; docs/QA/staging deploy pending | Credible closed-pilot deployment (`docs/design/real-use-hardening.md`) |

> App-side latency (Issue 1), the `backend-api` stub (Issue 4), end-to-end QoS
> (Issue 5), `publishedAt` (Issue 7), connection state (Issue 8), repository
> clutter (Issue 9), and global topics / shared broker credential (Issue 12)
> are now resolved. The app's `RTT/2` readout is an on-device **indicator**, not
> a thesis result.

### Latency measurement approach

Three properties must hold for the result to be defensible:

1. **A real publish timestamp** (epoch ms) must travel in the payload. ✅ (`publishedAt`)
2. **Clock synchronisation** must be either eliminated (measure round-trip time)
   or bounded (NTP-sync both hosts and report the measured offset as uncertainty).
   The publisher and broker run on the same host, so the only real network hop is
   broker → phone. The app's `RTT/2` probe eliminates skew entirely; the
   single-clock benchmark (producer + consumer timestamps on one host clock) is the
   source of truth for the write-up.
3. **Statistics must be reported, not a single number:** per-run median and p95,
   min–max across repetitions, and delivery/loss by tier. (The app shows a
   window median; the benchmark reports the study-level distribution without
   pooling messages into a false confidence interval.)

The single-clock benchmark now implements the controlled comparison. **v2**
has 75 complete main runs (3 experiments × 5 conditions × 5 repetitions) and
12 sensitivity runs (clean and netem only), with 0 hard-gate failures and
100 % delivery in clean/netem.
The main 10 msg/s study is the stress case; the 1 msg/s sensitivity study is
the production-like pacing check. Netem latencies carry no client-side
wake-up offset in v2 (Issue 11 above); clean values and relative QoS
comparisons are the defensible numbers. The benchmark's `bench/*` traffic
is isolated from the app's namespaced `patient/+/...` topics, and the app's
`RTT/2` readout remains an on-device estimate, not a thesis result.

---

## Related Documents

| Document | Contents |
|---|---|
| `README.md` | Quick start + Docker full-stack run, QoS tier table, structure, limitations |
| `docs/RUN_TERMINAL.md` | Docker-free, terminal-by-terminal run (host venv), incl. Mosquitto setup |
| `docs/DEMO_SETUP.md` | Demo accounts, live data path, runbook, environment, limitations |
| `docs/DEVICE_TESTING.md` | Manual on-device QA checklist (incl. per-account isolation, Garmin card, launcher, Connect IQ onboarding + unified watch/source UI §K) |
| `docs/ARCHITECTURE.md` | App bootstrapping, state shape, component responsibilities, CIQ pairing path + watch/source model |
| `docs/DATA_MODEL.md` | Payload fields, topic namespace, app state mapping, CIQ wire fields + watch grouping |
| `docs/DATABASE.md` | Postgres schema, ingest worker, QoS delivery accounting; users, garmin_keys, watches/watch_sources + CIQ pairing/token tables |
| `docs/AUTH_API.md` | Login API: runbook, endpoints (incl. MQTT creds, Garmin key, CIQ pairing + device-token auth), JWT/security summary |
| `docs/MQTT_SETUP.md` | Broker configuration, topic namespace, per-account credentials/ACLs, payload schema, QoS rationale |
| `docs/NFR_EVIDENCE.md` | Citable NFR evidence + stated limitations |
| `docs/CI_CD.md` | GitHub Actions pipeline, server setup, deploy-time behavior, rollback |
| `docs/design/real-use-hardening.md` | Pilot hardening design: per-patient MQTT isolation, watch launcher, Garmin per-user pull |
| `docs/DOCKER.md` | Containers, image tagging, CI/CD, branching *(on `feature/docker-cicd-infra`)* |
| `docs/AWS_MIGRATION.md` | Target AWS architecture *(on `feature/docker-cicd-infra`)* |
