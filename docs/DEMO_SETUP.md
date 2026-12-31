# Demo Setup — Baked Accounts, Live Data Flow & Demo-Day Runbook

How the evaluation demo works end to end: the baked demo accounts, the CSV →
MQTT → Postgres → app data path, which account sees what on screen, and the
one-server runbook for demo day. Audience: the project owner presenting, and
evaluators reading the repo.

**Last updated:** 2026-12-31
**Branch:** `feature/patient-latest-load` (persisted latest-session load: `GET /readings/latest` + app seed on patient mount / Home focus; base `feature/auto-worker-deploy`)

> **Cross-references:** database/ingest internals live in
> [`DATABASE.md`](DATABASE.md), login + seeded accounts + MQTT credential
> endpoints in [`AUTH_API.md`](AUTH_API.md), the MQTT payload schema in
> [`DATA_MODEL.md`](DATA_MODEL.md), topics/ACLs/latency probe in
> [`MQTT_SETUP.md`](MQTT_SETUP.md), and the server operations runbook in
> [`notes/deployment/WORKFLOW.md`](../notes/deployment/WORKFLOW.md). This page
> only documents what those do not: the demo wiring itself.

---

## 1. The one-sentence model

> **`patient@sleep.com` gets the live data from the CSV file**: a seeded
> generator produces the night, the publisher streams it over MQTT into that
> account's `patient/<uuid>/...` namespace, the ingest worker persists it, and
> the app's patient account sees exactly that stream — the server env sets the
> publisher's `PATIENT_ID` to the demo patient's fixed UUID, which is also the
> topic namespace and the MQTT credential's identity.

Everything below verifies that sentence piece by piece. Since
`feature/garmin-source` the demo can also run a **second patient on a recorded
Garmin Venu 3 replay** (§7.4) — the sentence above still describes the
seeded synthetic stream, and the evaluation/benchmark claims remain
single-stream on it. Since `feature/real-use` the container broker enforces
per-account credentials and topic ACLs (§6), and Garmin capture is per-patient
(encrypted Personal API key + nightly host job, §7.4). The Connect IQ
live-source work adds an optional third demo path on the same Venu 3: a
foreground collector relaying live vitals over HTTPS (`POST /ciq/reading` +
`POST /ciq/session`, `api/ciq.py`, §7.5) — an additive **live vitals relay**;
the watch→phone→HTTPS leg is **outside the MQTT QoS evaluation**,
`event = unlabeled` (no apnea labels), SpO2 stays hourly, motion is recorded
but ignored by tier rules, and the recorded-night dual-stream replay remains
the demo backbone/fallback (`docs/design/ciq-venu3-live-source.md`).

---

## 2. Baked demo accounts

Four accounts are seeded at API startup. They live in `users` only — no client
code contains credentials (`docs/AUTH_API.md`, "Seeded accounts" table).

| Email | Password | Role | `user_id` | Extra |
|---|---|---|---|---|
| `doctor@sleep.com` | `1234` | doctor | `00000000-0000-0000-0000-000000000001` | — |
| `patient@sleep.com` | `1234` | patient | `00000000-0000-0000-0000-000000000002` | Physical profile (below); synthetic demo stream |
| `admin@sleep.com` | `1234` | admin | `00000000-0000-0000-0000-000000000003` | Admin console / provisioning; read-only live MQTT view |
| `patient2@sleep.com` | `1234` | patient | `00000000-0000-0000-0000-000000000004` | `Patient Two`; no physical profile (detail screen shows `—`); Garmin replay stream (§7.4); seeded unlinked |

- Definition: `api/db.py:30-71` (`SEED_USERS`); a fresh Postgres volume also
  seeds the identity rows in `postgres/init/01_schema.sql:160-164`. The
  `patient@sleep.com` entry carries the demo-day profile — `age 34`,
  `weight_kg 78.0`, `height_cm 175.0`, `medical_history "Mild obstructive
  sleep apnea (AHI 14), diagnosed 2024"` (`api/db.py:44-52`) — so the
  doctor's detail screen shows real Age / Weight / Height / History instead
  of `—` (`app/screens/doctor/PatientDetailScreen.js:295-307`).
  `patient2@sleep.com` has no profile, so its detail screen shows the `—`
  placeholders; it is seeded **unlinked** and appears in `GET /patients`
  only after `POST /auth/link-doctor` (`tests/test_api_patients.py:342`,
  `test_seeded_patient2_appears_only_after_link_doctor`).
- Seeding runs in `ensure_setup` (`api/db.py:90-95`), gated by
  `DEMO_SEEDING_ENABLED` — `SEED_DEMO_USERS` env, default `true`
  (`api/config.py:52-54`); the gate is the `for user in SEED_USERS if
  DEMO_SEEDING_ENABLED else []` line (`api/db.py:176`).
- **The fixed UUIDs are deliberate.** `…0002` is the value the server
  environment uses as the publisher's `PATIENT_ID` and the topic namespace for
  the demo patient (§4, §6); the same UUID is the seeded account whose MQTT
  username is `p-00000000-0000-0000-0000-000000000002`. `…0004` is the Garmin
  replay patient's account UUID and namespace (§7.4). The old unbound-device
  fallback to `PATIENT_UUID` is **removed** from the ingest worker
  (`ingest/worker.py:287-319`): the topic patient is authoritative.
- **MQTT broker auth is synced, not seeded live.** `mosquitto/passwd` and
  `mosquitto/acl` are generated from `users` + `doctor_patients` by
  `./deploy/sync-mqtt-auth.sh`; run it after creating/linking accounts and
  before a demo on the locked stack (§6.2).
- Regression-tested: `tests/test_api_register.py:125`
  (`test_seeded_accounts_still_login`, covers `patient2@sleep.com`), roster
  profile surfacing in `tests/test_api_patients.py:279`
  (`test_seeded_patient_profile_reaches_roster`), and seeded patient2
  appearing only after `link-doctor` in `tests/test_api_patients.py:342`.

Verification (needs the stack up):

```bash
.venv-dev/bin/python -m pytest tests/test_api_register.py tests/test_api_patients.py -q
curl -s http://<SERVER_IP>:8000/auth/login -H 'Content-Type: application/json' \
  -d '{"email":"patient@sleep.com","password":"1234"}' | head -c 400
```

On the locked stack the login body now also carries the caller's
`"mqtt":{"username":"p-00000000-0000-0000-0000-000000000002","password":"…"}`
block (`api/main.py:198-215`).

---

## 3. Live data flow (CSV → MQTT → Postgres → API → app)

| Step | File | Fact (cited) |
|---|---|---|
| 1. Generate | `data/generate_data.py:5-8` | `random.seed(42)` / `np.random.seed(42)`, `TOTAL_MINUTES = 480` — one seeded 8-hour synthetic night |
| 2. Dataset | `data/generate_data.py:61` | Writes `data/sleep_data_realistic.csv` — **526 data rows** (527 lines incl. header), sha256 `b247f4b8…` |
| 3. Publish | `publisher/publisher.py:53-59,131` | Replays `CSV_PATH` at `PUBLISH_INTERVAL` s, `LOOP_CSV=true` loops; identity from env: `patientId = PATIENT_ID` (:256-257, :282-283), `deviceId = DEVICE_ID`; broker creds derived from `PATIENT_ID` + `MQTT_AUTH_SECRET` (:68-81) |
| 4. Tier/QoS | `publisher/tier_rules.py:42` | `TIER_QOS = {"Critical": 2, "Important": 1, "Normal": 0, "Background": 0}`; thresholds :28-37, `classify()` :45 |
| 5. Topics | `publisher/publisher.py:213,253,279` | `patient/<PATIENT_ID>/sleep/<tier>` (`session/start\|end` at :213, Last Will :138); stats to `patient/<PATIENT_ID>/sleep/background` (:279). Latency probe: app → `patient/<own-uuid>/qos/ping`, `publisher/echo.py:54-69` → `patient/<uuid>/qos/pong`; recommendation `patient/<uuid>/recommendation` (`ai/mqtt.py:23-30`) |
| 6. Ingest | `ingest/worker.py:136-172,209` | Subscribes `patient/+/sleep/#` (QoS 2) + `patient/+/session/#` (QoS 1); topic patient is authoritative, payload `patientId` mismatch dropped (:166-172); drops seq-less stats (:209); idempotent on `(session_id, seq)` (:17); measures QoS-0 loss at session end as `missing = expected − received` (`ingest/db.py:148-196`, `docs/DATABASE.md:344`) |
| 7. Postgres | `postgres/init/01_schema.sql:73,96` | `readings` and `alerts` (Critical/Important only, `UNIQUE (session_id, seq)`); alert bulk-insert `ingest/db.py:126-146` |
| 8. API | `api/main.py` | FastAPI surfaces: `GET /patients` roster (:531-541), `GET /alerts` (:544-557), auth endpoints, `GET /auth/mqtt-credentials` (:444-461), device registry `/devices*` (:479-528), latest session snapshot `GET /readings/latest` (:562-576), `/garmin/*` (:579-628) |
| 9. App | `app/App.js:180-212` | `<SleepProvider>` mounts per role: doctor/admin (no `patientId`), patient (`patientId={user.patientId \|\| user.id}` :204-207) with `mqttCredentials` from the login response |

Dataset verification (exact):

```bash
wc -l data/sleep_data_realistic.csv        # 527 = 1 header + 526 rows
sha256sum data/sleep_data_realistic.csv    # b247f4b8953e46e4899d70ae94b22389b86e292ecd85e9c55143d78dfa555390
```

> Regenerating the CSV changes the hash (the seed only fixes *content* given
> the same code); re-run `data/generate_data.py` only if you accept that.

---

## 4. Who sees what — the attribution rule

Implemented in `app/context/SleepContext.js` this session:

- **Topic namespace is the primary boundary.** Every message arrives on
  `patient/<uuid>/...`; `parseTopic(topic)` (`SleepContext.js:33-62`) turns it
  into `{ patientId, kind: 'sleep'|'session'|'qos'|'recommendation', tier }`.
  A patient account subscribes only to its own
  `patient/<own-uuid>/#` (`SleepContext.js:504-505`) and the broker ACL allows
  it no other namespace; as defence in depth the provider also gates personal
  live data on the payload `patientId` matching the account
  (`isOwnPatient`, `SleepContext.js:355-357`; state keyed per payload
  `patientId`, with `deviceId` fallback, in `patientStates` `SleepContext.js:138,361-435`).
  Consequence: **a patient account sees only its own namespace** — the seeded
  `patient@sleep.com` only once the publisher's env `PATIENT_ID` equals
  `…0002` (§6), and in the dual-stream demo the seeded `patient2@sleep.com`
  only its own replay stream. Any other patient account (e.g. a fresh Google
  sign-in) keeps the neutral placeholder: HomeScreen treats the
  `lastUpdated === 'Waiting...'` sentinel as "no data"
  (`app/screens/HomeScreen.js:41-43`, rendered :71).
- **Doctor mode is scoped to linked patients.** The provider fetches the roster
  (`fetchPatients`, `app/context/SleepContext.js:188-200`) and subscribes
  `patient/<linked-id>/#` per linked patient; the broker ACL carries exactly
  three read lines per `doctor_patients` link (`api/mqtt_auth.py:163-174`).
  The roster joins live traffic through **bound devices**, not patientId:
  `GET /patients` rows carry `devices[]`
  (`app/screens/doctor/rosterLive.js:11-32`; endpoint `api/main.py:531-541`), and
  `pickLiveDevice` marks a patient LIVE when any bound device has a snapshot
  fresher than the live window (`rosterLive.js:35-47`, window
  `PATIENT_LIVE_WINDOW_MS` at `SleepContext.js:65`). The roster therefore
  shows whichever account has a bound device streaming — `sleepband-001` for
  the seeded patient, `venu3-001` for the seeded `patient2@sleep.com` in the
  dual-stream demo (or `garmin-<full-uuid>` for the nightly job, §7.4). Doctor
  screens (`PatientDetailScreen`, `DoctorAlertsScreen`) read the selected
  patient's slice (`patientStates[...]`, `SleepContext.js:611-631`).
- **Admin mode is a read-only live view.** The admin MQTT account (`a-<uuid>`)
  has wildcard read grants `patient/+/sleep/#`, `patient/+/session/#`,
  `patient/+/recommendation` (`api/mqtt_auth.py:176-185`,
  `SleepContext.js:20-24`); no ping write, so the admin Network screen shows
  `—` for latency.
- **Binding and attribution:** the demo patient binds the simulated band in-app
  from My Device (`app/screens/DeviceScreen.js` → `POST /devices/bind`,
  `api/main.py:479-493`), or saves a Garmin Personal API key whose auto-bind
  creates `garmin-<full-uuid>` (`api/main.py:560-587`). My Devices rows carry
  a **Remove** button (`DELETE /devices/{device_id}`, `api/main.py:514-528`);
  removing the Garmin device also clears the saved key.
  Ingest now attributes each session **from the topic patient**; the device
  registry is a cross-check only (`ingest/worker.py:287-319`): a device bound
  to a different patient warns and keeps the topic patient; an unbound device
  warns once per device and keeps the topic patient; an unknown topic patient
  is dropped (FK guard, `ingest/db.py:79-85`). There is no fallback to seeded
  `PATIENT_UUID`.
- **Dual-stream identity (since `feature/garmin-source`, namespaced since
  `feature/real-use`):** each publisher's `PATIENT_ID` is the app account UUID
  of its patient (`docs/design/garmin-venu3-integration.md`, decisions 7–8) —
  the seeded synthetic patient is `patient@sleep.com` (`…0002`) on
  `sleepband-001`, and the second patient is the seeded `patient2@sleep.com`
  (`…0004`): the `watch-up.sh` replay path uses `venu3-001` with
  `CSV_PATH=data/garmin/<night>.csv` and `LOOP_CSV=false`, while the nightly
  Garmin-key path auto-creates `garmin-<full-uuid>` on key save (no manual
  bind; §7.4). Devices are patient-owned (`POST /devices/bind` for the
  simulated band, or the `PUT /garmin/key` auto-bind for Garmin);
  `patient2@sleep.com` is seeded unlinked and is linked with the doctor
  pairing code (`POST /auth/link-doctor`) so `GET /patients` lists both. The
  publisher derives its `p-<patient-uuid>` credential from `PATIENT_ID` +
  `MQTT_AUTH_SECRET`, so two watches need no credential edits — only synced
  accounts/links and bound devices (`deploy/watch-up.sh`, §7.4). Sessions,
  readings, alerts and `session_stats` are keyed by `session_id` and
  attributed per session from the topic patient (`tests/test_dual_stream.py`).
  The replay is a recorded night played back through the live MQTT pipeline —
  not live wearable monitoring.
- **Rebind semantics (stated plainly):** `POST /devices/bind` **refuses** to
  rebind a device that belongs to a different patient — HTTP 409
  (`api/main.py:491-492`, `api/db.py:423-466`, "no hijacking"). Same-patient
  rebind only refreshes `display_name` (`api/db.py:423-466`). So per-account
  data ownership in Postgres follows the topic namespace + registry, while
  what an app account sees *live* follows the broker ACL + topic namespace;
  the dual-stream demo adds a second patient and device rather than moving
  one — moving `sleepband-001` to another account is still a database
  intervention, not an app action.

---

## 5. Alerts lifecycle

| Stage | Where | Behaviour (cited) |
|---|---|---|
| Emitted | `publisher/tier_rules.py:55-83` | Critical/Important classification (SpO₂ < 90 / HR < 40 or > 100; SpO₂ 90–94, HR 40–50 or 90–100, HRV < 20) |
| Live in app | `app/context/SleepContext.js:401-421` | Critical/Important readings append to the patient's `eventLog` (cap 50, per-patient `patientStates`), carrying `patientId`/`deviceId`/`sessionId` and stamped with `tsMs = data.publishedAt` for later dedupe |
| Persisted | `ingest/worker.py:229-237`, `ingest/db.py:110-118` | Same messages mirrored into `alerts` idempotently, attributed to the topic patient |
| History API | `api/main.py:544-557` | `GET /alerts`, doctor-role only (403 otherwise), `list_doctor_alerts` (`api/db.py:724-765`): `ts DESC LIMIT 50`, scoped by the `doctor_patients` join so unlinked patients never leak |
| Merged view | `app/screens/doctor/DoctorAlertsScreen.js:14-75` | `mergeAlerts(eventLog, history, roster)` (`app/screens/doctor/alertHistory.js`) — history rows deduped against live keys on `patientId \| tier \| floor(ts/1000) \| spo2 \| hr` (`alertHistory.js:21-22`); live rows win (`:69-79`); each row is labelled with its patient (`eventPatientLabel`, `:30-40`) |

Evaluator-visible result: an alert that fired during the stream appears once —
live as it happens, then as history after a screen refresh — not twice.

---

## 6. Server environment (`.env.development`)

Bootstrap renders it in TEST mode; an existing file is never overwritten
(`./deploy/bootstrap.sh --force` regenerates deliberately). **An existing
server's `.env.development` gains two keys on the next `./deploy/bootstrap.sh`
run**: if `MQTT_AUTH_SECRET` or `GARMIN_KEY_ENC_KEY` is missing/empty, bootstrap
generates it and appends/replaces the line (`deploy/bootstrap.sh:78-107`) — no
manual edit needed. The full variable table lives in `docs/DATABASE.md`
(§Configuration); demo-critical entries:

| Variable | Value for demo day | Why (cited) |
|---|---|---|
| `PATIENT_ID` | `00000000-0000-0000-0000-000000000002` | Must be the app account UUID: it is the topic namespace `patient/<PATIENT_ID>/...`, the payload `patientId` the app gate compares, and the source of the publisher's derived `p-<uuid>` MQTT credential (`publisher/publisher.py:58-81`; `docs/MQTT_SETUP.md` §6.1). ⚠ Template default is `patient-001` (`deploy/bootstrap.sh:197`); **change it to the UUID or the locked broker rejects the derived credential / the patient screen stays empty** |
| `PATIENT_UUID` | `00000000-0000-0000-0000-000000000002` | **Legacy template value**: still present in `.env.example:60` / bootstrap template (`deploy/bootstrap.sh:198`) but no longer read by the ingest worker (unbound fallback removed) — the topic patient is authoritative (`ingest/worker.py:287-319`) |
| `DEVICE_ID` | `sleepband-001` | Seeded synthetic patient's device id, publisher + worker (`deploy/bootstrap.sh:199`); the dual-stream Garmin instance (`patient2@sleep.com`, `…0004`) uses its own `venu3-001` (§7.4) |
| `AI_DEMO_PATIENT_ID` | `00000000-0000-0000-0000-000000000002` | Demo patient account that receives the rotating synthetic band (`healthy → monitor → apnea` via `ai.demo`); compose `ai-demo` reads it from `.env.development` (`env_file: .env.development`, `docker-compose.aws.yml:43,141-149`; `.env.example:69-79`; fresh template `deploy/bootstrap.sh:191-197`). Every other `role='patient'` account instead gets a recommendation from its latest stored `sessions`/`readings` row (sparse nights: best-effort band flagged `limitedData`, §7.4), or is skipped/logged only while none exists; unset defaults to the seeded `patient@sleep.com` UUID. Not passed on the compose command line (`--all-patients` only) |
| `AI_DEMO_INTERVAL` | `60` | Cadence of the always-on AI demo service (`sleep-ai-demo`, no compose profile; `docker-compose.aws.yml:129-149`, `.env.example:69-79`, template `deploy/bootstrap.sh:191-197`): each cycle re-queries Postgres (`DATABASE_URL`) for every `role='patient'` `user_id` and publishes one retained QoS 1 band to `patient/<uuid>/recommendation` per account — the demo patient (`AI_DEMO_PATIENT_ID`) from the rotating synthetic night, every other patient from their latest stored sleep session (`ai/session_loader.py` `latest_session_for_patient` → `readings` → row-order epoch timeline → real model → `ai/recommend.py` `latest_recommendation_for_patient` / `recommendation_payload`; skipped/logged only when no session exists, sparse nights flagged `limitedData`). Per-patient DB/model errors are logged and isolated; legacy `--ai-demo` is a deprecated no-op |
| `SEED_DEMO_USERS` | `true` (demo) / `false` (real deployments) | Seeding gate (`api/config.py:52-54`; template `deploy/bootstrap.sh:179`) |
| `GOOGLE_CLIENT_ID` | the Web OAuth client ID | Server-side verifier audience (`api/google_auth.py:112`); must **equal** the app's baked `EXPO_PUBLIC_GOOGLE_CLIENT_ID` (`app/.env.example:37-42`; baked via `deploy/build-apk.sh:271-282`, which refuses the placeholder). Unset = `/auth/google` answers 503, login stays email/password (`api/config.py:56-58`) |
| `MQTT_AUTH_SECRET` | generated by bootstrap (`openssl rand -hex 32`) | Server-only secret deriving every broker credential (`api/config.py:41-43`; `api/mqtt_auth.py:48-57`; `deploy/sync-mqtt-auth.sh`). Empty = anonymous local dev (the container broker is locked, so it must be set there). Shared `MQTT_USER=sm`/`MQTT_PASSWORD` are **gone**; `MQTT_USER`/`MQTT_PASSWORD` remain optional per-run overrides only (`.env.example:47-50`) |
| `GARMIN_KEY_ENC_KEY` | generated by bootstrap (urlsafe-b64 32 bytes) | Fernet key encrypting per-patient Garmin API keys at rest (`api/config.py:45-47`; `api/main.py:259-276`). Missing/invalid → `/garmin/*` answers 503, email/password login unaffected. Losing it makes saved keys undecryptable (patients re-save) |

Verify on the server after `up -d`:

```bash
docker exec sleep-publisher printenv PATIENT_ID     # 00000000-0000-0000-0000-000000000002
docker exec sleep-publisher printenv DEVICE_ID      # sleepband-001
docker exec sleep-api printenv MQTT_HOST            # broker
ls -l mosquitto/passwd mosquitto/acl                # owner 1883, mode 600
```

App-side values (broker IP, API URL, `EXPO_PUBLIC_ALLOW_PLAIN_HTTP`) are printed
by the bootstrap at the end — paste them into the build profile exactly as
`notes/deployment/WORKFLOW.md` §S7 describes. **No MQTT credentials are pasted
into the app anymore**: each account receives its own `mqtt` credential block at
login (`docs/AUTH_API.md`).

### 6.1 Onboarding and account/link changes (closed-pilot runbook)

The broker auth files are static snapshots of the database — there is no
dynamic auth plugin. Run the sync after any account or link change, **outside
demo minutes** (the reload can briefly disrupt live traffic):

```bash
./deploy/sync-mqtt-auth.sh              # DB → mosquitto/passwd + mosquitto/acl + SIGHUP
./deploy/sync-mqtt-auth.sh --dry-run    # counts + usernames only, no writes
./deploy/sync-mqtt-auth.sh --no-reload  # write files, skip broker reload
```

When to run: after `/auth/register`, `/auth/google` first sign-in,
`/admin/users`, account deletion, `/auth/link-doctor` changes, or rotating
`MQTT_AUTH_SECRET` (`docs/MQTT_SETUP.md` §6.3). On a fresh bootstrap the sync
runs automatically before the broker's first start (`deploy/bootstrap.sh:285-324`).
A newly registered/linked account cannot connect (or an unlinked doctor keeps
read access) until the next sync.

### 6.2 Garmin Connect key, queued fetch and nightly job (per patient)

- **Patient side:** in the app's **My Device → Garmin Connect** card
  (`app/screens/DeviceScreen.js:431-565`, shown only while `GET /devices`
  is empty — `:316-317`) the patient pastes their own Garmin Personal API
  key (masked input) and optional expiry date, then Save
  (`PUT /garmin/key`, `app/auth/apiAuth.js:459-469`). Saving auto-binds the
  patient's `garmin-<full-uuid>` device row (`Garmin Connect`) in the same
  request (`api/main.py:560-587`) and stores `last_fetch_status='queued'`
  (`api/db.py:512-547`; re-saving re-queues with `status='active'`,
  `updated_at` bumped, `last_fetch_night` preserved); the card then hides and
  the watch appears under My Devices. The server encrypts the key with Fernet
  (`GARMIN_KEY_ENC_KEY`) and never returns it — while the card is visible it
  shows `•••• <last4>`, last fetch night and last fetch status
  (`api/main.py:560-608`; `docs/AUTH_API.md`), with `queued` rendered as
  **Fetch queued** (`app/screens/DeviceScreen.js:30-37`). The card carries the
  terms note: own Personal API key, recorded overnight data only,
  personal/non-commercial use. Missing `GARMIN_KEY_ENC_KEY` → card shows the
  API's 503 error, login still works.
- **Changing/removing the key in the app:** tap **Remove** on the
  `garmin-<full-uuid>` device row (`DELETE /devices/{device_id}`,
  `api/main.py:514-528`). That deletes the row and the stored key in one
  transaction (`api/db.py:485-509`); both connect-option cards return and
  Garmin Connect shows `Not configured`. Removing a non-Garmin device leaves
  the key untouched (`tests/test_api_devices.py`).
- **Immediate fetch after key save (`--queued` worker, host cron):** Save
  queues the row (`last_fetch_status='queued'`, `api/db.py:512-547`), and the
  every-minute host cron picks it up: `--queued` selects only rows with
  `status='active' AND last_fetch_status='queued'`
  (`garmin/patient_job.py:225-237,501-508,605-606`) and runs the same
  fetch → adapt → publish path, so a new key fetches the current night ~1 min
  after save. This assumes the Garmin cloud already has the night (the watch
  synced in the morning); if Garmin has no data yet the attempt records
  `no_data` — which consumes the `queued` flag, keeps the key `active`
  (`garmin/patient_job.py:135-150,270-286,348-443`) — and the next morning
  `--all` retry picks it up. `--queued --dry-run` writes fixture/CSV only and
  leaves the statuses `queued` (`garmin/patient_job.py:324-333,414-420`).
- **Nightly pull (host cron on the server box):** `garmin/patient_job.py`
  fetches each active patient's previous night via the Personal API, adapts it
  with `garmin/adapter.py` (recorded/batch, `event = unlabeled`), writes raw +
  fixture/CSV under gitignored per-patient dirs, binds device
  `garmin-<patient_uuid>` and publishes once through the unchanged publisher
  as `p-<patient_uuid>` (`garmin/patient_job.py:289-443`;
  [`design/real-use-hardening.md`](design/real-use-hardening.md) §C).
  `garmin/` stays out of the shared image,
  so the job runs from the repo checkout with the host venv (install
  `api/requirements.txt` + `publisher/requirements.txt` — psycopg2,
  cryptography, paho-mqtt, pandas, numpy, python-dotenv): `patient_job.py`
  launches the unchanged `publisher/publisher.py` as a subprocess
  (`garmin/patient_job.py:289-321`), so the host venv needs the publisher
  deps too. If publisher deps are missing the worker still starts, but the
  publisher subprocess exits non-zero (`ModuleNotFoundError: No module named
  'paho'` in `logs/garmin-worker.log`) and the night records `publish_failed`.
  **Host-run service-name rewrite:** the job runs on the host, not in a
  compose container, so before connecting it maps compose-only service names
  to loopback: `DATABASE_URL` host `postgres` → `127.0.0.1`
  (`GARMIN_JOB_DATABASE_URL` still wins when set;
  `garmin/patient_job.py:166-185,580-596`) and the publisher subprocess's
  `MQTT_HOST` `broker`/`mosquitto`/empty/unset → `127.0.0.1`
  (`garmin/patient_job.py:158-163,289-321,304`; the publisher's own default is `mosquitto`,
  `publisher/publisher.py:48`); explicit hosts (LAN IP, `localhost`, DNS name,
  RDS endpoint) pass through. Compose service names only resolve inside the
  compose network; the host reaches the published TEST Postgres
  `127.0.0.1:5432` (`docker-compose.aws.yml:81-84`) and broker
  `127.0.0.1:1883` (`docker-compose.aws.yml:61-63`), so the repo-checkout
  `.env.development` can keep `DATABASE_URL=…@postgres:5432/…` and
  `MQTT_HOST=broker` (`deploy/bootstrap.sh:185,202`) for host cron runs.
  If a host-run job log shows `[Errno -3] Temporary failure in name
  resolution` from `publisher/publisher.py` retrying 10× and the night records
  `publish_failed`, the checkout is missing this rewrite or `MQTT_HOST` is an
  unresolvable name (§8).
  **Automatic host setup (`deploy-staging` CI):** each push to `staging` now
  syncs `/opt/SleepMonitor` (`git fetch --all --prune && git checkout staging
  && git pull --ff-only`) and runs `./deploy/garmin-worker-setup.sh` before
  the image deploy (`.github/workflows/ci.yml:274-286`); the script is
  idempotent and repairs `.venv-dev` (creates the venv if missing, bootstraps
  pip via `bootstrap.pypa.io/get-pip.py` when pip is missing;
  `deploy/garmin-worker-setup.sh:108-168`), installs `api/requirements.txt` +
  `publisher/requirements.txt` when api imports (`psycopg2`, `cryptography`)
  or publisher imports (`paho.mqtt.client`, `pandas`, `numpy`, `dotenv`)
  fail, or the sha256 marker `.venv-dev/.garmin-worker-reqs.sha256` (digest
  over both files) is stale
  (`deploy/garmin-worker-setup.sh:37-39,97,170-198`), and installs/updates
  the two managed cron lines (removes prior lines
  containing `garmin.patient_job` or the managed comment, preserves every
  other crontab entry; `deploy/garmin-worker-setup.sh:42-86,200-227`). A
  setup failure fails the job before the image deploy; a checkout-sync
  failure warns, skips setup and still deploys the prebuilt image
  (`ci.yml:276-286`).
  **Manual invocation (one-off / onboarding):**
  `./deploy/garmin-worker-setup.sh [--dry-run]` (`--help` lists flags;
  `deploy/garmin-worker-setup.sh:10-21`). Logs go to the repo-local
  `logs/garmin-worker.log` (`logs/` is gitignored, `.gitignore:62-63`; the
  deploy user cannot write `/var/log`). The installed block (managed comment +
  two lines) is the every-minute queued worker (`flock -n /tmp/garmin-job.lock`
  prevents overlapping runs) and the `--all` sweep at 07:17, 09:17 and 12:17
  `Asia/Kuala_Lumpur` — three morning retries so late Garmin cloud syncs are
  still picked up, each also under `flock -n /tmp/garmin-job.lock`
  (`deploy/garmin-worker-setup.sh:43-49`). The script converts those MYT hours
  to server-local cron hours from `date +%z` (`:51-78`; fractional-hour server
  offsets are rejected): a UTC box gets `17 23,1,4 * * *`, an MYT server
  `17 7,9,12 * * *`. `--all` is date-idempotent: `list_due_keys(night)`
  selects `status='active' AND (last_fetch_night IS DISTINCT FROM <night> OR
  last_fetch_status IS DISTINCT FROM 'ok')` (`garmin/patient_job.py:207-223`),
  so retries skip patients already `ok` for that date and only retry
  `no_data`/failures/other nights; with nothing due it prints `no due
  garmin_keys rows for <night> — nothing to do` and exits 0
  (`garmin/patient_job.py:613-618`). `--queued` and `--patient-id` are
  unchanged. Both lines are dated `Asia/Kuala_Lumpur` = Garmin sleep calendar
  date, ROOT expanded to `/opt/SleepMonitor`:

  ```cron
  # SleepMonitor Garmin worker — managed by deploy/garmin-worker-setup.sh
  * * * * * cd /opt/SleepMonitor && flock -n /tmp/garmin-job.lock .venv-dev/bin/python -m garmin.patient_job --queued --date "$(TZ=Asia/Kuala_Lumpur date +\%F)" >> logs/garmin-worker.log 2>&1
  17 23,1,4 * * * cd /opt/SleepMonitor && flock -n /tmp/garmin-job.lock .venv-dev/bin/python -m garmin.patient_job --all --date "$(TZ=Asia/Kuala_Lumpur date +\%F)" >> logs/garmin-worker.log 2>&1
  ```

  (UTC-server example: the `--all` hours render as `23,1,4`; on an
  `Asia/Kuala_Lumpur` server the script emits `17 7,9,12 * * *`.)

  Dry-run one night first (writes fixture/CSV, skips device/publish/status;
  `--queued --dry-run` leaves the selected rows `queued`):

  ```bash
  .venv-dev/bin/python -m garmin.patient_job --patient-id 00000000-0000-0000-0000-000000000004 --date 2026-12-24 --dry-run
  ```

  Per-patient failure isolation: one patient's error never aborts the loop;
  outcomes are bounded codes recorded on `garmin_keys.last_fetch_status`
  (`queued` set by key save, then `ok | no_data | auth_failed | rate_limited |
  adapter_refused:<Class> | publish_failed`; `auth_failed` flips the key to
  `invalid` until the patient re-saves it)
  (`garmin/patient_job.py:135-150,270-286,289-443`). Post-night AI stays
  **manual** (`ai.recommend --patient-id <uuid> --publish`).

---

## 7. Demo-day runbook

### 7.1 One-server start

```bash
./deploy/bootstrap.sh          # first boot, TEST mode (staging)
./deploy/deploy-update.sh      # update an existing stack (add --branch <NAME> on staging; sleep-ai-demo always starts + verifies; legacy --ai-demo is a deprecated no-op)
```

Step-by-step (ssh, ports, APK install): `notes/deployment/WORKFLOW.md`.
TEST mode keeps the database compose-local; DEMO/RDS mode is a production-only
flip of the active `DATABASE_URL` line (`docker-compose.aws.yml:6-15,28-33`).

**Existing staging server upgrade (from `feature/garmin-source`):**

1. Pull the branch, then run `./deploy/bootstrap.sh` — on an existing
   `.env.development` it appends `MQTT_AUTH_SECRET` + `GARMIN_KEY_ENC_KEY`
   (`deploy/bootstrap.sh:78-107`), comments out legacy shared-broker override
   lines (`MQTT_USER=sm` / `MQTT_PASSWORD=…`; the old `sm` user is gone from
   the synced passwd, and an active override still wins over the derived
   credentials, so services would fail to connect with `client is not
   currently connected`; `deploy/bootstrap.sh:108-126`), syncs
   `mosquitto/passwd` + `mosquitto/acl` from the local TEST Postgres
   (`--no-reload`, `:304-340`), restarts a running `sleep-broker` to pick up
   the synced files (`:363-371`), then runs
   `./deploy/deploy-update.sh --skip-pull` to recreate services and verify
   (`:373-386`).
   If you edit `.env.development` by hand instead, comment/remove those override
   lines, then re-run `./deploy/deploy-update.sh --image <tag>` or recreate the
   services: `docker compose -f docker-compose.aws.yml --env-file .env.development up -d --force-recreate api ingest publisher echo`.
2. If you sync later by hand, run `./deploy/sync-mqtt-auth.sh` and recreate the
   services (`up -d`) so they inherit the env keys; the broker reload/restart
   briefly disrupts live traffic.
3. Log in once per role to confirm the login response carries the `mqtt` block
   (§2) — if it is `null`, the API container did not pick up
   `MQTT_AUTH_SECRET`.

### 7.2 Scripted walkthrough

| # | Action | Expected on screen | Backed by |
|---|---|---|---|
| 1 | Login `doctor@sleep.com` / `1234` | Patients tab | `api/main.py:531-541`, `PatientListScreen.js` |
| 2 | Watch the Patients tab | Ali Hassan's card shows the LIVE pill while streaming (values = live snapshot) | `LIVE_CONFIG` `app/screens/doctor/PatientListScreen.js:24-26`, `rosterLive.js:35-47` |
| 3 | Open Ali Hassan → detail | Vitals + Age/Weight/Height/BMI + history + live overlay; session report export (PDF summary cards read Critical Events / Moderate Events / Low Priority Readings; Current Tier, Tier Distribution and timeline tier column show Moderate / Low Priority, while the QoS topic table keeps raw `sleep/important` / `sleep/normal` topics — `app/config/displayText.js:20-25`, `app/services/exportSessionReport.js:39,91-99,113,120-142`) | `PatientDetailScreen.js:80-102,295-307,149-161` |
| 4 | Alerts tab | Persisted history merged with live Critical/Important events, no duplicates | `DoctorAlertsScreen.js:55`, `alertHistory.js:19-23` |
| 5 | Logout → login `patient@sleep.com` / `1234` | Own live readings, timeline, stats | `app/App.js:204-207`, `SleepContext.js:611-631` |
| 6 | New account via Google | Zeros / `Waiting...` placeholder — by design (no stream is aimed at that account id) | `HomeScreen.js:37-39` |
| 7 | My Device (empty device list) → Garmin Connect | Save a Personal API key → `garmin-<patient_uuid>` (`Garmin Connect`) appears under My Devices and both option cards hide; tap Remove on that device row → notice `Watch removed; Garmin key cleared`, both cards return with Garmin Connect `Not configured` | `DeviceScreen.js:316-317,431-565`, `api/main.py:514-528,560-587` |
| 8 | AI band (always on, no flag) | Demo patient — `AI_DEMO_PATIENT_ID`, default seeded `patient@sleep.com` (`…0002`) — cycles healthy → monitor → apnea from the synthetic night; `patient2@sleep.com` and any other account show the band computed by the real model from their latest stored night once one is ingested (stored readings run on a 30 s/row order timeline so dense nights pass the normal gates; a sparse/short night such as the 41-row Garmin replay shows a best-effort band flagged `limitedData: true` with a visible caveat on Home, Report, doctor detail and the Sleep Pattern Report/PDF), and keep `Awaiting nightly analysis.` only while no stored session exists at all (no synthetic data for non-demo patients). Cadence `AI_DEMO_INTERVAL`; a newly ingested night is picked up within one interval | `docker-compose.aws.yml:129-149`, `ai/demo.py` (`--all-patients` loop), `ai/session_loader.py` (`latest_session_for_patient`), `ai/recommend.py:103-171` (`_timed_readings`, `latest_recommendation_for_patient`), `app/config/displayText.js:103-104,177-178`, `SleepContext.js:102-105,445-455` |
| 9 | After a recorded night has been ingested, **reopen the app / focus Home with no publisher running** (e.g. `patient2@sleep.com` after the Garmin job) | The last stored night appears from Postgres: Home vitals + tier card with **Last synced**, Alerts event log and Report stats/timeline — no live replay needed; a newer live replay still overrides it when it arrives. API: `GET /readings/latest` returns `{session: {...}}` or `{session: null}` for an empty account | `api/main.py:562-576`, `api/db.py:821-916`, `SleepContext.js:119-188,286-313,673-676`, `HomeScreen.js:41-45` |

### 7.3 Watch the wire while presenting

The broker is locked and topics are namespaced, so the old
`mosquitto_sub -u sm -t 'sleep/#'` tap no longer works. Derive the read-only
`svc-ingest` credential from `MQTT_AUTH_SECRET` and tap the namespace:

```bash
SECRET="$(grep '^MQTT_AUTH_SECRET=' .env.development | cut -d= -f2-)"
PW="$(MQTT_AUTH_SECRET="$SECRET" .venv-dev/bin/python -c \
  'import os; from api.mqtt_auth import credentials_for_service; print(credentials_for_service("ingest", os.environ["MQTT_AUTH_SECRET"])["password"])')"
mosquitto_sub -h <SERVER_IP> -p 1883 -t 'patient/+/sleep/#' -u svc-ingest -P "$PW" -v
```

`svc-ingest` reads `patient/+/sleep/#` and `patient/+/session/#` only. The
credential derivation never prints the secret and the script never prints
passwords (`docs/MQTT_SETUP.md` §6.3). For the AI recommendation topic use the
admin read grant (`a-00000000-0000-0000-0000-000000000003`) instead.

### 7.4 Dual-stream demo (optional, Garmin Venu 3 replay)

Runs the seeded synthetic patient and a second patient replaying a recorded
Garmin Venu 3 night concurrently (design decisions 7–8,
`docs/design/garmin-venu3-integration.md`; namespaced topics + per-account
credentials since `feature/real-use`). Evaluation/benchmark claims stay
single-stream (§8).

1. **Capture.** The real night is held local-only — `data/garmin/2026-12-23.json` / `.csv`
   are gitignored (not committed; raw Personal API responses under the
   gitignored `data/garmin/raw/2026-12-23/`). Two paths:
   - **Per-patient nightly job (recommended for pilot):** the patient saves
     their Personal API key in the app (§6.2); the cron job fetches and
     publishes their night automatically as `garmin-<full-uuid>`, writing
     fixtures/CSVs to `data/garmin/patients/<uuid>/<night>.json|.csv`
     (gitignored). Manual single-night trigger:
     `.venv-dev/bin/python -m garmin.patient_job --patient-id <uuid> --date <sleep-date>`.
   - **Owner single-night capture (dev):**
     ```bash
     .venv-dev/bin/python -m garmin.fetch_personal_api --date <sleep-date>
     ```
     `GARMIN_API_KEY` comes from the environment or the gitignored root
     `.env.development` (placeholder `.env.example:76-79`); `--date` is the
     morning/sleep calendar date, run after the morning sync. The key never
     enters the repo or image.
2. **Link the second patient, and bind only the device your path needs** (§2, §4;
   design decision 8). `patient2@sleep.com` (`00000000-0000-0000-0000-000000000004`,
   password `1234`, no physical profile) is already seeded — no
   register/admin-create step is needed. Log in as `patient2@sleep.com`, then
   link it to the doctor with the pairing code (`POST /auth/link-doctor`) so
   `GET /patients` lists both; the synthetic patient uses `sleepband-001`
   (bound in its own My Device via the simulated-band form).
   **Device ownership depends on the capture path** — My Device hides both
   connect-option cards whenever any device is listed, so pick one:
   - **Garmin key / nightly job path (recommended for the pilot):** save the
     patient's Personal API key in My Device → Garmin Connect
     (`PUT /garmin/key`, §6.2). The save auto-creates the patient-owned device
     `garmin-00000000-0000-0000-0000-000000000004` (display name
     `Garmin Connect`); **do not manually bind `venu3-001`** for this path —
     no `POST /devices/bind` is needed, and a manually listed device would
     hide the Garmin Connect card. The nightly job reuses the same derived
     device id when publishing.
   - **Simulated `watch-up.sh` band path (recorded Garmin CSV replay):** with
     no device listed, bind `venu3-001` from My Device → **Connect watch
     (simulated band)** (`POST /devices/bind`, patient-owned). This is the
     only path that needs the manual `venu3-001` bind; the Garmin key is not
     involved.
   (To switch paths or re-key on the same account, tap **Remove** on the
   existing device row first — `DELETE /devices/{device_id}`; removing the
   Garmin row also clears the saved key and brings both option cards back.)
   **Then run `./deploy/sync-mqtt-auth.sh`** so the broker knows
   `p-…0004` and the doctor's read lines for `…0004` — until this sync the
   locked broker rejects the second stream's credential and delivers the
   doctor 0 messages for it (ACL enforced at delivery, not at subscribe —
   `docs/MQTT_SETUP.md` §6.2). Bind before publishing — ingest attributes
   by the topic patient and cross-checks the registry (mismatch warns,
   topic patient still wins)
   (`ingest/worker.py:287-319`). Register/admin provisioning is the fallback
   only when `SEED_DEMO_USERS=false` (and still needs a sync).
3. **Start the watch publishers with the launcher.** `deploy/watches.conf`
   lists one watch per line (`device_id | patient_id | csv_path | loop |
   interval`, `deploy/watches.conf:1-26`); the seeded entries are
   `sleepband-001` (synthetic CSV baked into the image, looping) and
   `venu3-001` (replay once). Copy the Garmin CSV to the server path in
   `watches.conf` (any non-baked CSV is host-local and bind-mounted read-only
   at `/data/watch.csv`; a missing file aborts the whole invocation):

   ```bash
   ./deploy/watch-up.sh --all              # one detached container per entry
   ./deploy/watch-up.sh venu3-001 --force  # recreate one watch
   ./deploy/watch-down.sh --all            # stop/remove all watch containers
   ```

   Containers are named `sleep-pub-<device_id>` and receive `PATIENT_ID`,
   `DEVICE_ID`, `CSV_PATH`, `LOOP_CSV` (+ optional `PUBLISH_INTERVAL`) — no
   credential editing, because the publisher derives `p-<PATIENT_ID>` from
   `MQTT_AUTH_SECRET` (`deploy/watch-up.sh:217-238`). `--dry-run` prints the
   exact compose commands. The stack's base `sleep-publisher` container is
   untouched (it also publishes the seeded stream unless stopped).
4. **Expected:** two `sessions` rows with distinct `patient_id`/`device_id`
   (`venu3-001` for the launcher path, `garmin-<full-uuid>` for the nightly
   key path); each patient login sees only its own stream; the doctor roster
   shows both LIVE. Once `patient2@sleep.com` has a stored session,
   `sleep-ai-demo` publishes its band computed from that latest stored night
   within one `AI_DEMO_INTERVAL` cycle — before any stored session exists it is
   skipped/logged and the app keeps `Awaiting nightly analysis.` (only the demo
   patient cycles the synthetic band via `ai.demo`; no synthetic data for
   non-demo patients). Stored readings are evaluated on an epoch timeline
   reconstructed from row order (30 s per row) instead of replay wall-clock
   timestamps, so dense nights pass the normal gates. The sparse 41-row Garmin
   night still fails the full-night gates (duration < `min_tst_h` 2.0 h) and
   now yields a **best-effort band from the real model** on the available
   samples, published with top-level `limitedData: true` and a `quality` object
   (`limitedData`, `reason`, `readingsCount`, `durationHours`, `coverage`,
   `maxGapSeconds`, `minTstHours`, `minValidReadingCoverage`,
   `maxAllowedGapSeconds`; `ai/recommend.py:latest_recommendation_for_patient`)
   — no `demoScenario`/`synthetic` extras and never a synthetic band. The app
   (Home, Report, doctor detail) and the Sleep Pattern Report/PDF show a
   visible limited-data caveat whenever `limitedData` is true
   (`app/config/displayText.js:103-104,177-178`). Ingest/DB need no change
   (`tests/test_dual_stream.py`; DB-backed, self-skips without Postgres).
   **After the night is persisted, reopening the app / focusing Home shows that
   last night from Postgres via `GET /readings/latest` even with the replay
   stopped** (`api/main.py:562-576`, `SleepContext.js:286-313,673-676`,
   `HomeScreen.js:41-45`); a newer live replay still overrides the persisted
   snapshot (`lastPublishedAt` guard, `SleepContext.js:300-307`).

### 7.5 Connect IQ live watch source (optional, live vitals relay)

Additive demo path — **not** the benchmark/evaluation stream and not the demo
backbone: the recorded-night dual-stream replay (§7.4) stays primary, with
this live source as a rehearsed optional garnish/cutover. Design, evidence
and caveats: `docs/design/ciq-venu3-live-source.md`; build, sideload, controls
and the exact JSON bodies: `connectiq/collector/README.md`.

1. **Watch app.** Sideload `connectiq/collector/bin/SleepCollector.prg` to the
   Venu 3, create `GARMIN/APPS/LOGS/SleepCollector.txt`, and set the app
   properties `endpoint=https://<host>/ciq/reading`,
   `sessionEndpoint=https://<host>/ciq/session`, `token=<patient JWT>` and
   `deviceId=venu3-ciq-001` (delete `GARMIN/APPS/SETTINGS/SleepCollector.SET`
   if an old value sticks). Start the app in the foreground on the wrist and
   **relaunch until `beats` advances** (`NO RR - relaunch`).
2. **Bind the device.** Log in as `patient2@sleep.com` (`…0004`, §7.4) and
   bind `venu3-ciq-001` via `POST /devices/bind`. The bridge refuses (`403`)
   any device not bound to the token's patient; run
   `./deploy/sync-mqtt-auth.sh` only if the account/link state changed — the
   bridge publishes as the patient's derived `p-<uuid>` credential.
3. **Phone and tunnel.** The phone must stay **on Wi-Fi with internet** and
   near the watch (mobile-data and BLE drops were observed in testing). The
   Stage 3 run used an ephemeral quick-tunnel URL — a placeholder, not a
   deliverable; use any stable HTTPS endpoint reachable from Garmin Connect
   Mobile.
4. **Expected.** Rows land ~1/min in `patient2@sleep.com`'s namespace,
   classified server-side by `publisher/tier_rules.py`, published at
   `TIER_QOS` and ingested like any publisher row (`sessions`/`readings`/
   `alerts`); `event = unlabeled`, SpO2 hourly, motion recorded but ignored
   by the tier rules. Exit the app only once the queue has drained
   (`pending=0`); an early exit can leave `sessions.ended_at` NULL and
   `session_stats` uncomputed (Stage 3 caveat).

**Transport honesty:** the watch→phone→HTTPS leg is **outside the MQTT QoS
evaluation**; this is a **live vitals relay** into the existing MQTT pipeline
(no QoS guarantee on the watch leg, no apnea claim). The recorded-night
dual-stream replay remains the demo backbone/fallback.

---

## 8. Limitations (state these on demo day if asked)

- **Persisted latest session is a readings-only snapshot, not the live session.**
  On patient reopen / Home focus the app seeds from `GET /readings/latest`
  (`api/main.py:562-576`, `api/db.py:821-916`): `readings` is the newest 500
  `seq`s of the newest reading-bearing session, and `stats` counts persisted
  `readings` rows only — background-stats messages are not stored, so the
  seeded `sessionStats.total` can be lower than the publisher's live totals.
  The UI marks this state `Last synced`; a live MQTT message with a newer
  `publishedAt` replaces it (`lastPublishedAt` guard, `SleepContext.js:300-307`),
  and doctor/admin screens, `deviceSnapshots`, delivery and latency are not
  seeded. An account with no persisted readings still shows the
  `Waiting...` placeholder.
- **Evaluation claims are single-stream; the demo runs two streams.** Every
  evaluation and benchmark number stays single-stream on the synthetic
  `data/sleep_data_realistic.csv` (one publisher, one `DEVICE_ID`). The demo
  runs two patients concurrently: the seeded synthetic patient
  (`patient@sleep.com`, `sleepband-001`) plus the seeded second patient
  `patient2@sleep.com` (`…0004`; `venu3-001` for the `watch-up.sh` launcher
  path, or `garmin-<full-uuid>` auto-created by `PUT /garmin/key` for the
  nightly job path, a recorded night replayed from `data/garmin/<night>.csv`
  via `garmin/adapter.py` or `data/garmin/patients/<uuid>/<night>.csv` via
  the nightly job, `LOOP_CSV=false`), each device bound separately in the
  registry; ingest is
  unchanged (one worker; sessions keyed by `sessionId`,
  `tests/test_dual_stream.py`). Parallel publishers with the same identity
  still collide on client id and mis-attribute (`publisher/publisher.py:8-9`,
  startup warning :324-336). The registry binds one device to one patient,
  and cross-patient rebinds are refused (409, `api/db.py:423-466`) — moving a
  device between patients is a database operation, not a feature.
- **Device option cards hide once any device is listed.** My Device renders
  the Garmin Connect card and the Connect watch (simulated band) form only
  when `GET /devices` returns no rows (`app/screens/DeviceScreen.js:316-317,
  431-613`); the Garmin key path auto-binds `garmin-<full-uuid>` on first
  save, so changing/removing the key in the app means tapping **Remove** on
  that device row (`DELETE /devices/{device_id}`, which clears the key in the
  same transaction) and then saving again. Removing a non-Garmin device keeps
  the Garmin key (`tests/test_api_devices.py`).
- **Static ACL staleness (closed-pilot limit).** Broker passwd/ACL files are
  generated only by `deploy/sync-mqtt-auth.sh`. A newly registered account
  cannot connect until the next sync; a newly linked doctor cannot read the
  patient until the sync; an unlinked doctor keeps read access until the same
  re-sync. Onboarding is an explicit script step, not real-time provisioning.
- **Doctor reads are linked-patient only.** The app subscribes per linked
  roster patient and the ACL grants exactly `patient/<linked-uuid>/sleep/#`,
  `patient/<linked-uuid>/session/#`, `patient/<linked-uuid>/recommendation`
  per link — doctors do not receive latency probes
  (`qos/ping` is patient-only), so the Network latency readout shows `—` for
  doctor/admin. Admin is read-only (no publish).
- **One shared secret derives every MQTT credential.** `MQTT_AUTH_SECRET`
  lives in the server `.env.development` (same trust boundary as all compose
  services); per-user revocation is coarse (rotate the secret + re-sync, or
  delete the account row + re-sync). Patient app + simulated watch share the
  same `p-<uuid>` credential; they can only touch that patient's namespace.
- **Local dev has no isolation.** The laptop's native Mosquitto is anonymous
  with no ACLs (`docs/RUN_TERMINAL.md:172-250`); ACL isolation is verified on
  the locked container stack only.
- **Garmin is batch nightly, not live.** Per-patient keys are stored encrypted
  and pulled by a host-cron job after the night; nothing streams live from
  Garmin and `garmin/` is not in the public Docker image. The job needs the
  host venv (api + publisher requirements: psycopg2, cryptography, paho-mqtt,
  pandas, numpy, python-dotenv) and a server-local repo checkout —
  installed/refreshed by `deploy/garmin-worker-setup.sh` (auto-run by
  `deploy-staging`), logging to repo-local `logs/garmin-worker.log` (§6.2).
  A venv missing the publisher deps records `publish_failed` with
  `ModuleNotFoundError: No module named 'paho'` in that log. Compose-only host
  names are rewritten for the host run — `DATABASE_URL` `postgres` →
  `127.0.0.1` (`garmin/patient_job.py:166-185,580-596`) and publisher `MQTT_HOST`
  `broker`/`mosquitto`/empty → `127.0.0.1`
  (`garmin/patient_job.py:158-163,304`); explicit hosts pass through. A host
  job still logging `[Errno -3] Temporary failure in name resolution`
  (broker connect retried 10×, `publisher/publisher.py:153-162`) records
  `publish_failed` — verify the checkout is current and `MQTT_HOST` resolves
  from the host.
- **Connect IQ live source is a relay, not the evaluation path.** An optional
  Venu 3 foreground collector posts 1-min rows over HTTPS (`POST /ciq/reading`
  + `POST /ciq/session`, `api/ciq.py`, §7.5) — a **live vitals relay** into
  the existing pipeline, additive to the demo. The watch→phone→HTTPS leg is
  **outside the MQTT QoS evaluation**; QoS 2 delivery claims remain proven
  only on the synthetic corpus under the `benchmark/README.md` methodology.
  `event = unlabeled` (no apnea labels); SpO2 stays hourly (no SpO2 gain);
  motion is recorded but ignored by the tier rules; no live-wearable/apnea
  claim is made. Phone-on-Wi-Fi, foreground-only and BLE-timeout limits
  apply; the recorded-night dual-stream replay remains the demo
  backbone/fallback (`docs/design/ciq-venu3-live-source.md`).
- **Alert dedupe is patient-scoped but still second-resolution.** The
  live/persisted merge keys on
  `patientId | tier | publish-second | spo2 | hr` (`alertHistory.js:21-22`),
  so two patients' coincident alerts no longer collapse into one, but the
  time part is still the publish second, not `seq`, because `GET /alerts`
  does not return `seq` (`api/db.py:735-736`). Exact dedupe would need `seq`
  exposed in the history payload — future work.
- **`patientSnapshots` has zero consumers.** Defined and exported in the
  context (`app/context/SleepContext.js:153,645`) but no screen reads it — the
  roster uses `deviceSnapshots` instead.
- **NetworkScreen broker label is derived from the build config** —
  `BROKER_ENDPOINT` resolves `getMqttEndpoint()` (`app/screens/admin/NetworkScreen.js:7-17`,
  `app/config/appConfig.js`; falls back to "Not configured") and is rendered
  as the broker address (`:88`), matching what the app connects to. (The
  earlier hardcoded `localhost:1883` display is gone.)
- **QoS-0 tail loss is invisible** when the publisher's `totalReadings` is
  absent (the `max(seq)+1` fallback cannot see a dropped trailing run); the
  publisher always sends it (`docs/DATABASE.md:426-429`).
- **The evaluation sensor is simulated; the Garmin stream is a recorded
  replay.** Evaluation data comes from `data/generate_data.py` →
  `data/sleep_data_realistic.csv`. The optional second stream is a recorded
  Garmin Venu 3 overnight session replayed from `data/garmin/<night>.csv`
  (batch export replayed after the night, not live wearable monitoring;
  `event = unlabeled`, no apnea claim) via the approved per-patient Personal
  API pull (pilot scope expansion, `docs/design/real-use-hardening.md`);
  the optional Connect IQ live source (§7.5) is an additive live vitals
  relay into the same pipeline — not the evaluation corpus and outside the
  MQTT QoS evaluation; the recorded replay remains the demo
  backbone/fallback. One real night
  (2026-12-23) is captured and adapted **locally only** as a privacy-held
  fixture (not committed; `data/garmin/2026-12-23.json`/`.csv` gitignored; raw
  Personal API responses under the gitignored `data/garmin/raw/`); it replays
  as a sparse 41-row CSV (hourly SpO2, no motion, stage totals only). The
  always-on last-sleep AI path publishes its band as a best-effort estimate
  flagged `limitedData: true` with a visible caveat in the app/report (§7.4).
  The committed fixture for tests remains the 12-minute hand-written sample
  `data/garmin/sample_night.json`.

## 9. Full test sweep (pre-demo)

```bash
.venv-dev/bin/python -m pytest tests/ -q
# full sweep incl. benchmark + AI suites:
.venv-dev/bin/python -m pytest tests/ benchmark/tests/ ai/tests/ -q
```
