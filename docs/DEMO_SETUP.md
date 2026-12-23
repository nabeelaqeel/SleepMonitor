# Demo Setup — Baked Accounts, Live Data Flow & Demo-Day Runbook

How the evaluation demo works end to end: the baked demo accounts, the CSV →
MQTT → Postgres → app data path, which account sees what on screen, and the
one-server runbook for demo day. Audience: the project owner presenting, and
evaluators reading the repo.

**Last updated:** 2026-12-23
**Branch:** `feature/garmin-source` (dual-stream notes; base doc from `feature/login`)

> **Cross-references:** database/ingest internals live in
> [`DATABASE.md`](DATABASE.md), login + seeded accounts in
> [`AUTH_API.md`](AUTH_API.md), the MQTT payload schema in
> [`DATA_MODEL.md`](DATA_MODEL.md), topics/latency probe in
> [`MQTT_SETUP.md`](MQTT_SETUP.md), and the server operations runbook in
> [`notes/deployment/WORKFLOW.md`](../notes/deployment/WORKFLOW.md). This page
> only documents what those do not: the demo wiring itself.

---

## 1. The one-sentence model

> **`patient@sleep.com` gets the live data from the CSV file**: a seeded
> generator produces the night, the publisher streams it over MQTT, the ingest
> worker persists it, and the app's patient account sees exactly that stream —
> because the server env aims the stream at the demo patient's fixed UUID.

Everything below verifies that sentence piece by piece. Since
`feature/garmin-source` the demo can also run a **second patient on a recorded
Garmin Venu 3 replay** (§4, §8) — the sentence above still describes the
seeded synthetic stream, and the evaluation/benchmark claims remain
single-stream on it.

---

## 2. Baked demo accounts

Four accounts are seeded at API startup. They live in `users` only — no client
code contains credentials (`docs/AUTH_API.md`, "Seeded accounts" table).

| Email | Password | Role | `user_id` | Extra |
|---|---|---|---|---|
| `doctor@sleep.com` | `1234` | doctor | `00000000-0000-0000-0000-000000000001` | — |
| `patient@sleep.com` | `1234` | patient | `00000000-0000-0000-0000-000000000002` | Physical profile (below); synthetic demo stream |
| `admin@sleep.com` | `1234` | admin | `00000000-0000-0000-0000-000000000003` | Admin console / provisioning |
| `patient2@sleep.com` | `1234` | patient | `00000000-0000-0000-0000-000000000004` | `Patient Two`; no physical profile (detail screen shows `—`); Garmin replay stream (§7.4); seeded unlinked |

- Definition: `api/db.py:30-71` (`SEED_USERS`); a fresh Postgres volume also
  seeds the identity rows in `postgres/init/01_schema.sql:143-147`. The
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
  (`api/config.py:44-46`); the gate is the `for user in SEED_USERS if
  DEMO_SEEDING_ENABLED else []` line (`api/db.py:160`).
- **The fixed UUIDs are deliberate.** `…0002` is the value the server
  environment uses to aim the stream at the demo patient (§4, §6) and what the
  ingest worker falls back to for unbound devices (`ingest/worker.py:75`);
  `…0004` is the Garmin publisher's `PATIENT_ID` (§7.4).
- Regression-tested: `tests/test_api_register.py:125`
  (`test_seeded_accounts_still_login`, covers `patient2@sleep.com`), roster
  profile surfacing in `tests/test_api_patients.py:279`
  (`test_seeded_patient_profile_reaches_roster`), and seeded patient2
  appearing only after `link-doctor` in `tests/test_api_patients.py:342`.

Verification (needs the stack up):

```bash
.venv-dev/bin/python -m pytest tests/test_api_register.py tests/test_api_patients.py -q
curl -s http://<SERVER_IP>:8000/auth/login -H 'Content-Type: application/json' \
  -d '{"email":"patient@sleep.com","password":"1234"}' | head -c 200
```

---

## 3. Live data flow (CSV → MQTT → Postgres → API → app)

| Step | File | Fact (cited) |
|---|---|---|
| 1. Generate | `data/generate_data.py:5-8` | `random.seed(42)` / `np.random.seed(42)`, `TOTAL_MINUTES = 480` — one seeded 8-hour synthetic night |
| 2. Dataset | `data/generate_data.py:61` | Writes `data/sleep_data_realistic.csv` — **526 data rows** (527 lines incl. header), sha256 `b247f4b8…` |
| 3. Publish | `publisher/publisher.py:46-52` | Replays `CSV_PATH` at `PUBLISH_INTERVAL` s, `LOOP_CSV=true` loops; payload identity from env: `patientId = PATIENT_ID` (:104-105, :218-219), `deviceId = DEVICE_ID` (default `sleepband-001`) |
| 4. Tier/QoS | `publisher/tier_rules.py:42` | `TIER_QOS = {"Critical": 2, "Important": 1, "Normal": 0, "Background": 0}`; thresholds :28-37, `classify()` :45 |
| 5. Topics | `publisher/publisher.py:215` | `sleep/<tier>` (+ `session/start|end`); stats to `sleep/background` (:240-241). Latency probe: app → `qos/ping`, `publisher/echo.py:47-48` → `qos/pong` |
| 6. Ingest | `ingest/worker.py:99-101` | Subscribes `sleep/#` (QoS 2) + `session/#` (QoS 1); idempotent on `(session_id, seq)` (:17); drops seq-less stats (:144-146); measures QoS-0 loss at session end as `missing = expected − received` (`ingest/db.py:134-…`, `docs/DATABASE.md:304`) |
| 7. Postgres | `postgres/init/01_schema.sql:73,96` | `readings` and `alerts` (Critical/Important only, `UNIQUE (session_id, seq)`); alert bulk-insert `ingest/db.py:110-118` |
| 8. API | `api/main.py` | FastAPI surfaces: `GET /patients` roster (:312), `GET /alerts` (:324-337), auth endpoints |
| 9. App | `app/App.js:157-168` | `<SleepProvider>` mounts per role: doctor (no `patientId`), patient (`patientId={user.patientId \|\| user.id}` :166) |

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

- **Patient mode:** the provider receives the logged-in account id
  (`app/App.js:177` → `SleepContext.js:83`), holds it in `patientIdRef`
  (`SleepContext.js:121`), and gates personal live data on
  `data.patientId === account` (`:268-271`; state keyed per payload
  `patientId`, with `deviceId` fallback, in `patientStates` `:87,500-508`).
  Consequence: **a patient account sees only payloads whose `patientId` equals
  its own account UUID** — the seeded `patient@sleep.com` only once the
  publisher's env `PATIENT_ID` equals `…0002` (§6), and in the dual-stream
  demo the seeded `patient2@sleep.com` only its own replay stream. Any other
  patient account (e.g. a fresh Google sign-in) keeps the neutral placeholder:
  HomeScreen treats the `lastUpdated === 'Waiting...'` sentinel as "no data"
  (`app/screens/HomeScreen.js:37-39`, rendered :66).
- **Doctor mode:** `patientId` is `null` (`app/App.js:157-160`), so every
  patient's state is ingested ungated — doctor mode reads `patientStates`
  per patient (`SleepContext.js:500-519`) rather than one global stream. The
  roster joins live traffic through **bound devices**, not patientId:
  `GET /patients` rows carry `devices[]`
  (`app/screens/doctor/rosterLive.js:11-32`; endpoint `api/main.py:312`), and
  `pickLiveDevice` marks a patient LIVE when any bound device has a snapshot
  fresher than the live window (`rosterLive.js:35-47`, window
  `PATIENT_LIVE_WINDOW_MS` at `SleepContext.js:19`). The roster therefore
  shows whichever account has a bound device streaming — `sleepband-001` for
  the seeded patient, `venu3-001` for the seeded `patient2@sleep.com` in the
  dual-stream demo. Doctor screens (`PatientDetailScreen`, `DoctorAlertsScreen`) read the
  selected patient's slice (`patientStates[...]`, `:500-519`).
- **Binding:** the demo patient binds the device in-app
  (`app/screens/DeviceScreen.js:96` → `POST /devices/bind`, `api/main.py:285-300`).
  The registry row is what Postgres attribution uses: the ingest worker
  resolves each session's patient via `deviceId` (`ingest/worker.py:221-241`,
  `ingest/db.py:62-70`), falling back to `PATIENT_UUID` (env, default `…0002`,
  `ingest/worker.py:75`) when the device is unbound — so an unbound demo still
  attributes to Ali Hassan, with a once-per-device warning.
- **Dual-stream identity (since `feature/garmin-source`):** each publisher's
  `PATIENT_ID` is the app account UUID of its patient
  (`docs/design/garmin-venu3-integration.md`, decisions 7–8) — the seeded
  synthetic patient is `patient@sleep.com` (`…0002`) on `sleepband-001`, and
  the second patient is the seeded `patient2@sleep.com` (`…0004`) on
  `venu3-001` with `CSV_PATH=data/garmin/<night>.csv` and
  `LOOP_CSV=false`. Each device is bound to its own patient
  (`POST /devices/bind`); `patient2@sleep.com` is seeded unlinked and is
  linked with the doctor pairing code (`POST /auth/link-doctor`) so
  `GET /patients` lists both. Ingest needs
  no change: sessions, readings, alerts and `session_stats` are keyed by
  `session_id` and attributed per session from the registry
  (`tests/test_dual_stream.py`). The replay is a recorded night played back
  through the live MQTT pipeline — not live wearable monitoring.
- **Rebind semantics (stated plainly):** `POST /devices/bind` **refuses** to
  rebind a device that belongs to a different patient — HTTP 409
  (`api/main.py:299-300`, `api/db.py:296-307`, "no hijacking"). Same-patient
  rebind only refreshes `display_name` (`api/db.py:298`). So per-account data
  ownership in Postgres follows the registry, while what an app account sees
  *live* follows the payload `patientId`; the dual-stream demo adds a second
  patient and device rather than moving one — moving `sleepband-001` to
  another account is still a database intervention, not an app action.

---

## 5. Alerts lifecycle

| Stage | Where | Behaviour (cited) |
|---|---|---|
| Emitted | `publisher/tier_rules.py:55-83` | Critical/Important classification (SpO₂ < 90 / HR < 40 or > 100; SpO₂ 90–94, HR 40–50 or 90–100, HRV < 20) |
| Live in app | `app/context/SleepContext.js:313-331` | Critical/Important readings append to the patient's `eventLog` (cap 50, per-patient `patientStates`), carrying `patientId`/`deviceId`/`sessionId` and stamped with `tsMs = data.publishedAt` for later dedupe |
| Persisted | `ingest/worker.py:168-171`, `ingest/db.py:110-118` | Same messages mirrored into `alerts` idempotently |
| History API | `api/main.py:324-337` | `GET /alerts`, doctor-role only (403 otherwise), `list_doctor_alerts` (`api/db.py:465-495`): `ts DESC LIMIT 50`, scoped by the `doctor_patients` join so unlinked patients never leak |
| Merged view | `app/screens/doctor/DoctorAlertsScreen.js:14-75` | `mergeAlerts(eventLog, history, roster)` (`app/screens/doctor/alertHistory.js`) — history rows deduped against live keys on `patientId \| tier \| floor(ts/1000) \| spo2 \| hr` (`alertHistory.js:21-22`); live rows win (`:69-79`); each row is labelled with its patient (`eventPatientLabel`, `:30-40`) |

Evaluator-visible result: an alert that fired during the stream appears once —
live as it happens, then as history after a screen refresh — not twice.

---

## 6. Server environment (`.env.development`)

Bootstrap renders it in TEST mode; an existing file is never overwritten
(`./deploy/bootstrap.sh --force` regenerates deliberately). The full variable
table lives in `docs/DATABASE.md` (§Environment); demo-critical entries:

| Variable | Value for demo day | Why (cited) |
|---|---|---|
| `PATIENT_ID` | `00000000-0000-0000-0000-000000000002` | Must be the app account UUID: the app's patient gate compares against this (`SleepContext.js:268-271`), and the dual-stream demo relies on `PATIENT_ID` = each publisher's account UUID for patient isolation (decisions 7–8, `docs/design/garmin-venu3-integration.md`). ⚠ Template default is `patient-001` (`deploy/bootstrap.sh:166`); **change it to the UUID or the patient screen stays empty** |
| `PATIENT_UUID` | `00000000-0000-0000-0000-000000000002` | Ingest FK target / unbound-device fallback (`ingest/worker.py:75`; template `deploy/bootstrap.sh:167`; `docs/DATABASE.md:126`) |
| `DEVICE_ID` | `sleepband-001` | Seeded synthetic patient's device id, publisher + worker (`deploy/bootstrap.sh:168`); the dual-stream Garmin instance (`patient2@sleep.com`, `…0004`) uses its own `venu3-001` (§7.4) |
| `AI_DEMO_PATIENT_ID` | `00000000-0000-0000-0000-000000000002` | AI demo band publisher targets the same account (`deploy/bootstrap.sh:173`, compose `docker-compose.aws.yml:145-151`); `--ai-demo` appends it if missing (`deploy/bootstrap.sh:84-106`) |
| `SEED_DEMO_USERS` | `true` (demo) / `false` (real deployments) | Seeding gate (`api/config.py:44-46`; template `deploy/bootstrap.sh:151`) |
| `GOOGLE_CLIENT_ID` | the Web OAuth client ID | Server-side verifier audience (`api/google_auth.py:112`); must **equal** the app's baked `EXPO_PUBLIC_GOOGLE_CLIENT_ID` (`app/.env.example:38-43`; baked via `deploy/build-apk.sh:271-282`, which refuses the placeholder). Unset = `/auth/google` answers 503, login stays email/password (`api/config.py:48-50`) |
| `MQTT_USER` / `MQTT_PASSWORD` | `sm` / generated | Shared by publisher + worker + echo (`publisher/publisher.py:44,94-95`) and baked into the app as `EXPO_PUBLIC_MQTT_*` (bootstrap print block, `deploy/bootstrap.sh:335-336`) |

Verify on the server after `up -d`:

```bash
docker exec sleep-publisher printenv PATIENT_ID     # 00000000-0000-0000-0000-000000000002
docker exec sleep-ingest    printenv PATIENT_UUID  # 00000000-0000-0000-0000-000000000002
docker exec sleep-publisher printenv DEVICE_ID      # sleepband-001
```

App-side values (broker IP, API URL, MQTT creds, Google client ID) are printed
by the bootstrap at the end — paste them into the build profile exactly as
`notes/deployment/WORKFLOW.md` §S7 describes.

---

## 7. Demo-day runbook

### 7.1 One-server start

```bash
./deploy/bootstrap.sh          # first boot, TEST mode (staging)
./deploy/deploy-update.sh      # update an existing stack (add --branch <NAME> on staging, --ai-demo for the AI service)
```

Step-by-step (ssh, ports, APK install): `notes/deployment/WORKFLOW.md`.
TEST mode keeps the database compose-local; DEMO/RDS mode is a production-only
flip of the active `DATABASE_URL` line (`docker-compose.aws.yml:6-15,28-33`).

### 7.2 Scripted walkthrough

| # | Action | Expected on screen | Backed by |
|---|---|---|---|
| 1 | Login `doctor@sleep.com` / `1234` | Patients tab | `api/main.py:312`, `PatientListScreen.js` |
| 2 | Watch the Patients tab | Ali Hassan's card shows the LIVE pill while streaming (values = live snapshot) | `LIVE_CONFIG` `app/screens/doctor/PatientListScreen.js:24-26`, `rosterLive.js:35-47` |
| 3 | Open Ali Hassan → detail | Vitals + Age/Weight/Height/BMI + history + live overlay; session report export | `PatientDetailScreen.js:80-102,295-307,149-161` |
| 4 | Alerts tab | Persisted history merged with live Critical/Important events, no duplicates | `DoctorAlertsScreen.js:55`, `alertHistory.js:19-23` |
| 5 | Logout → login `patient@sleep.com` / `1234` | Own live readings, timeline, stats | `app/App.js:166`, `SleepContext.js:206-207` |
| 6 | New account via Google | Zeros / `Waiting...` placeholder — by design (no stream is aimed at that account id) | `HomeScreen.js:37-39` |
| 7 | (Optional) `--ai-demo` stack | AI band card cycles healthy → monitor → apnea for the demo patient | `docker-compose.aws.yml:145-151`, `SleepContext.js:186,378-379` |

### 7.3 Watch the wire while presenting

```bash
mosquitto_sub -h <SERVER_IP> -p 1883 -t 'sleep/#' -u sm -P '<MQTT_PASSWORD>' -v
```

(Username is hardcoded `sm` — one passwd entry, rebuilt wholesale on
`--force`; `notes/deployment/WORKFLOW.md:153`.)

### 7.4 Dual-stream demo (optional, Garmin Venu 3 replay)

Runs the seeded synthetic patient and a second patient replaying a recorded
Garmin Venu 3 night concurrently (design decisions 7–8,
`docs/design/garmin-venu3-integration.md`). Evaluation/benchmark claims stay
single-stream (§8).

1. **Capture (already done locally, 2026-12-23).** The real night is held
   local-only — `data/garmin/2026-12-23.json` / `.csv` are gitignored (not
   committed; raw Personal API responses under the gitignored
   `data/garmin/raw/2026-12-23/`). To re-capture another night:

   ```bash
   .venv-dev/bin/python -m garmin.fetch_personal_api --date <sleep-date>
   ```

   `GARMIN_API_KEY` comes from the environment or the gitignored root
   `.env.development` (placeholder `.env.example:70-73`); `--date` is the
   morning/sleep calendar date, run after the morning sync. Automated nightly
   capture needs a scheduler (cron/systemd timer running the same command);
   the key never enters the repo or image.
2. **Link + bind the seeded second patient before publishing** (§2, §4;
   design decision 8). `patient2@sleep.com` (`00000000-0000-0000-0000-000000000004`,
   password `1234`, no physical profile) is already seeded — no
   register/admin-create step is needed. Log in as `patient2@sleep.com`,
   bind `venu3-001` (`POST /devices/bind`, patient-owned), then link it to
   the doctor with the pairing code (`POST /auth/link-doctor`) so
   `GET /patients` lists both; the seeded patient owns `sleepband-001`.
   Bind before publishing — an unbound device falls back to the seeded
   patient (`…0002`) and mis-attributes the replay
   (`ingest/worker.py:221-239`). Register/admin provisioning is the
   fallback only when `SEED_DEMO_USERS=false`.
3. **Start both publishers** (host-launched against the broker):

   ```bash
   PATIENT_ID=00000000-0000-0000-0000-000000000002 DEVICE_ID=sleepband-001 \
     LOOP_CSV=true ./publisher/start_sim_device.sh   # synthetic CSV (default CSV_PATH)

   PATIENT_ID=00000000-0000-0000-0000-000000000004 DEVICE_ID=venu3-001 \
     CSV_PATH=data/garmin/2026-12-23.csv LOOP_CSV=false \
     ./publisher/start_sim_device.sh                 # recorded Garmin night (patient2)
   ```

   `PATIENT_ID` must be each patient's app account UUID (the patient gate
   compares `data.patientId === account`, `app/context/SleepContext.js:268-271`)
   and distinct across instances (MQTT client id
   `sleep-publisher-<PATIENT_ID>`). `LOOP_CSV=false` plays the night once;
   the sparse Garmin CSV (41 rows) publishes one reading per row.
4. **Expected:** two `sessions` rows with distinct `patient_id`/`device_id`;
   each patient login sees only its own stream; the doctor roster shows both
   LIVE; the Garmin patient's AI recommendation may legitimately return
   "unavailable" (sparse night fails coverage/gap criteria). Ingest/DB need
   no change (`tests/test_dual_stream.py`; DB-backed, self-skips without
   Postgres).

---

## 8. Limitations (state these on demo day if asked)

- **Evaluation claims are single-stream; the demo runs two streams.** Every
  evaluation and benchmark number stays single-stream on the synthetic
  `data/sleep_data_realistic.csv` (one publisher, one `DEVICE_ID`). The demo
  runs two patients concurrently: the seeded synthetic patient
  (`patient@sleep.com`, `sleepband-001`) plus the seeded second patient
  `patient2@sleep.com` (`…0004`, `venu3-001`, a recorded night replayed
  from `data/garmin/<night>.csv` via
  `garmin/adapter.py`, `LOOP_CSV=false`), each device bound separately in the
  registry; ingest is unchanged (one worker; sessions keyed by `sessionId`,
  `tests/test_dual_stream.py`). Parallel publishers with the same identity
  still collide on client id and mis-attribute (`publisher/publisher.py:8-9`,
  startup warning :287-296). The registry binds one device to one patient,
  and cross-patient rebinds are refused (409, `api/db.py:296-307`) — moving a
  device between patients is a database operation, not a feature.
- **Alert dedupe is patient-scoped but still second-resolution.** The
  live/persisted merge keys on
  `patientId | tier | publish-second | spo2 | hr` (`alertHistory.js:21-22`),
  so two patients' coincident alerts no longer collapse into one, but the
  time part is still the publish second, not `seq`, because `GET /alerts`
  does not return `seq` (`api/db.py:476-487`). Exact dedupe would need `seq`
  exposed in the history payload — future work.
- **`patientSnapshots` has zero consumers.** Defined and exported in the
  context (`app/context/SleepContext.js:102,532`) but no screen reads it — the
  roster uses `deviceSnapshots` instead.
- **NetworkScreen broker label is derived from the build config** —
  `BROKER_ENDPOINT` resolves `getMqttEndpoint()` (`app/screens/admin/NetworkScreen.js:7-17`,
  `app/config/appConfig.js`; falls back to "Not configured") and is rendered
  as the broker address (`:88`), matching what the app connects to. (The
  earlier hardcoded `localhost:1883` display is gone.)
- **QoS-0 tail loss is invisible** when the publisher's `totalReadings` is
  absent (the `max(seq)+1` fallback cannot see a dropped trailing run); the
  publisher always sends it (`docs/DATABASE.md:379-380`).
- **The evaluation sensor is simulated; the Garmin stream is a recorded
  replay.** Evaluation data comes from `data/generate_data.py` →
  `data/sleep_data_realistic.csv`. The optional second stream is a recorded
  Garmin Venu 3 overnight session replayed from `data/garmin/<night>.csv`
  (batch export replayed after the night, not live wearable monitoring;
  `event = unlabeled`, no apnea claim); no physical hardware or vendor API
  streams into the live pipeline. One real night (2026-12-23) is captured
  and adapted **locally only** as a privacy-held fixture (not committed;
  `data/garmin/2026-12-23.json`/`.csv` gitignored; raw Personal API
  responses under the gitignored `data/garmin/raw/`); it replays as a sparse
  41-row CSV (hourly SpO2, no motion, stage totals only). The committed
  fixture for tests remains the 12-minute hand-written sample
  `data/garmin/sample_night.json`.

## 9. Full test sweep (pre-demo)

```bash
.venv-dev/bin/python -m pytest tests/ -q
```
