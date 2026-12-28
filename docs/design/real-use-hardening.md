# Design: credible-pilot hardening — per-patient MQTT isolation, watch launcher dependency, per-user Garmin pull

Status: **implemented on `feature/real-use`** (branched off `staging` @
`33d826c`); scope approved by owner + supervisor 2026-12-23 (credible-pilot
hardening). This note started as a pre-build design and is kept as the design
record — the "Current-state findings" section below describes the pre-build
tree, not the current one.

**Implementation status (updated 2026-12-23):**

| Stage / item | Status | Evidence |
|---|---|---|
| Stage 1 — broker auth/ACL foundation | Implemented | `api/mqtt_auth.py` (username/derivation/ACL builder), `deploy/sync-mqtt-auth.sh` (`--dry-run`, `--no-reload`, atomic passwd+acl write, chown 1883:1883 / mode 600, SIGHUP reload with compose fallback), `mosquitto/mosquitto.conf:25-26` (`acl_file` amendment approved), `.gitignore` (`mosquitto/acl`, `data/garmin/patients/`), `deploy/bootstrap.sh` secrets + sync; tests `tests/test_mqtt_auth.py` (11), `tests/test_mqtt_sync.py` (5) |
| Stage 2 — namespaced topics end-to-end | Implemented | `publisher/publisher.py` (`patient/<PATIENT_ID>/...`, LWT, derived `p-<uuid>` creds), `publisher/echo.py` (`patient/+/qos/ping` → `patient/<uuid>/qos/pong`, `svc-echo`), `ingest/worker.py` (namespaced subscribe, topic-patient authoritative, payload mismatch drop, registry warn-keep, unknown-patient FK guard, `svc-ingest`), `ai/recommend.py`/`ai/demo.py`/`ai/mqtt.py` (`patient/<uuid>/recommendation`, `svc-ai`); `benchmark/run_soak.py` namespaced filters + `benchmark/README.md:60-62` wording amendment (approved). Tests: `tests/test_echo.py` (9), extended `tests/test_publisher_contract.py`, `tests/test_ingest_worker.py`, `tests/test_dual_stream.py`, `benchmark/tests/test_soak_verdict.py` |
| Stage 3 — app credentials + namespace | Implemented | `app/services/mqttService.js` (`{username,password,topics}`, `setTopics`), `app/context/SleepContext.js` (`parseTopic`, role subscriptions, patient-only ping, admin grants, doctor roster subs), `app/auth/apiAuth.js` (mqtt creds in SecureStore + `fetchMqttCredentials`, Garmin calls), `app/App.js` (credentials/role into provider), baked `EXPO_PUBLIC_MQTT_*` removed from `app/.env.example`, `app/eas.example.json`, `deploy/build-apk.sh`. Tests: `tests/test_api_mqtt_credentials.py` (8) |
| Stage 4 — Garmin key storage + API + UI | Implemented | `garmin_keys` table in `postgres/init/01_schema.sql:140-155` + `api/db.py:128-143`; Fernet helpers + `PUT/GET/DELETE /garmin/*` (`api/main.py:259-276,560-608`); `app/screens/DeviceScreen.js:425-559` Garmin Connect card; `tests/test_api_garmin.py` (12 test functions; 27 cases) |
| Stage 5 — Garmin nightly job | Implemented | `garmin/patient_job.py` (CLI `--all\|--patient-id --date [--dry-run]`, per-patient decrypt → fetch → raw/fixture/CSV → device `garmin-<full-uuid>` → one-shot publisher → bounded status; per-patient isolation); `tests/test_garmin_patient_job.py` (26) |
| Item A — multi-watch launcher (parallel, `backend-dev`) | Implemented | `deploy/watches.conf`, `deploy/watch-up.sh` (`--dry-run`, `--force`, `--all`; `sleep-pub-<device>` containers; non-baked CSV bind-mounted `:ro` at `/data/watch.csv`), `deploy/watch-down.sh` |
| Stage 6 — docs + verification pass | Complete (QA 2026-12-23) | Docs pass complete (`docs/MQTT_SETUP.md` §6.2 delivery-time ACL note, `docs/DEMO_SETUP.md`, `docs/DEVICE_TESTING.md`, `docs/PROJECT_OVERVIEW.md`, `docs/AUTH_API.md`, `docs/DATABASE.md`, `docs/NFR_EVIDENCE.md`, `docs/ARCHITECTURE.md`, `docs/CI_CD.md`, `docs/DATA_MODEL.md`, `docs/RUN_TERMINAL.md`, `README.md`); QA sweep 2026-12-23: `.venv-dev/bin/python -m pytest tests/ benchmark/tests/ ai/tests/ -q` → **428 passed / 0 failed / 0 skipped** (local Postgres up); `ruff check api ingest publisher tests garmin` clean; `docker compose -f docker-compose.aws.yml --env-file .env.development config --quiet` clean; deploy dry-runs pass (`deploy/bootstrap.sh`, `deploy/sync-mqtt-auth.sh`, `deploy/watch-up.sh`, `deploy/build-apk.sh`); broker smoke on pinned `eclipse-mosquitto:2.1.2-alpine` passes; ACL isolation proof: patient A subscribing `patient/<B>/#` received 0 messages (SUBACK may be granted; ACLs enforced at delivery) and cross-publishes were dropped; app export passes |
| Follow-up — Device UX on `feature/watch-connect-ux` (2026-12-23) | Implemented | `PUT /garmin/key` auto-binds the caller's `garmin-<patient_uuid>` device (`Garmin Connect`; conflict with another owner ignored, key still saves) (`api/main.py:505-511,560-587`); `DELETE /devices/{device_id}` patient-only (401/403, 404 absent/not owned, 200 `{removed, garmin_key_cleared}`), deleting the caller's derived Garmin row also deletes their `garmin_keys` row atomically, other device deletions leave the key (`api/main.py:514-528`, `api/db.py:485-509`); DeviceScreen renders **Garmin Connect** then **Connect watch (simulated band)** only when `GET /devices` loaded and is empty, with per-row **Remove** and save-key reload hiding the cards (`app/screens/DeviceScreen.js:67-103,226-311,425-608`, `app/auth/apiAuth.js:411-437`); tests `tests/test_api_devices.py` (7 functions / 8 cases) and `tests/test_api_garmin.py` auto-device cases (`:191-243`) |
| Follow-up — Auto-fetch on key save (`feature/garmin-auto-fetch`, 2026-12-23) | Implemented | `PUT /garmin/key` sets `last_fetch_status='queued'` on insert and re-save (`status='active'`, `updated_at` bumped, `last_fetch_night` preserved; `api/db.py:512-547`); `garmin/patient_job.py --queued` selects `status='active' AND last_fetch_status='queued'` (`garmin/patient_job.py:168-180,440-447,537-550`) and the outcome overwrites it (`:213-229,266-287`; `--queued --dry-run` leaves it `queued`); host cron runs `--queued` every minute with `flock -n /tmp/garmin-job.lock` alongside the nightly `--all` (`docs/DEMO_SETUP.md` §6.2; `docs/ARCHITECTURE.md`, `docs/AUTH_API.md`, `docs/DATABASE.md`, `docs/DATA_MODEL.md`); app maps `queued` → **Fetch queued** (`app/screens/DeviceScreen.js:30-37,50-64`); tests `tests/test_api_garmin.py` and `tests/test_garmin_patient_job.py` (queued selection, queue consumption, `no_data` consumes queue, `auth_failed` invalidates, dry-run leaves queued, empty queue) |
| Follow-up — Auto worker deploy (`feature/auto-worker-deploy`, 2026-12-23) | Implemented | `deploy/garmin-worker-setup.sh` (idempotent; `--dry-run`/`--help` at `:10-21`): repairs `.venv-dev` (venv create `:108-122`, pip get-pip.py bootstrap with curl→urllib fallback `:73-106`), installs `api/requirements.txt` + `publisher/requirements.txt` when api imports (`psycopg2`/`cryptography`) or publisher imports (`paho.mqtt.client`/`pandas`/`numpy`/`dotenv`) fail or the sha256 marker over both files (`.venv-dev/.garmin-worker-reqs.sha256`) is stale (`:37-39,57-62,135-162`), creates repo-local `logs/` (`:165-175`), and installs the managed crontab block — removes prior `garmin.patient_job`/managed-comment lines, preserves other entries, no-op when unchanged (`:42-51,177-192`): every-minute `--queued` with `flock -n /tmp/garmin-job.lock` + nightly `17 7` `--all`, both `--date "$(TZ=Asia/Kuala_Lumpur date +\%F)"`, both logging to `logs/garmin-worker.log` (`:42-44`; `logs/` gitignored `.gitignore:62-63`). Publisher deps are required because `garmin/patient_job.py` launches `publisher/publisher.py` as a subprocess (`garmin/patient_job.py:259-290`); if missing, the night records `publish_failed` (`ModuleNotFoundError: paho` in the log). `.github/workflows/ci.yml:270-287` `deploy-staging` syncs `/opt/SleepMonitor` (`git fetch --all --prune && git checkout staging && git pull --ff-only`, ci.yml:276) then runs the script before `deploy-update.sh --image` (ci.yml:286): setup failure fails the job before image deploy (ci.yml:279); checkout-sync failure warns, skips setup and still deploys the image (ci.yml:283-285); missing/non-executable script warns and skips (ci.yml:280-282). `deploy-production` unchanged (ci.yml:307-308); docs `docs/DEMO_SETUP.md` §6.2, `docs/CI_CD.md` |
| Follow-up — Host-run service-name rewrites (`feature/garmin-job-host-dsn` + `feature/garmin-job-host-mqtt`, 2026-12-24) | Implemented | `garmin/patient_job.py` maps compose-only service names to loopback for the host-run job: `host_database_url()` rewrites `DATABASE_URL` host `postgres` → `127.0.0.1` preserving userinfo/port/path/query (`:150,163-182`), applied when building `PostgresKeyStore` (`:556-572`; `GARMIN_JOB_DATABASE_URL` still wins); `host_mqtt_host()` rewrites the publisher subprocess's `MQTT_HOST` `broker`/`mosquitto`/empty/unset → `127.0.0.1` (`:151-160`), applied in `run_publisher` (`:268-300,283`); explicit hosts pass through. Compose service names resolve only inside the compose network; the host reaches published TEST Postgres `127.0.0.1:5432` and broker `127.0.0.1:1883`. Fixes the host-run `[Errno -3] Temporary failure in name resolution` (publisher connect retried 10×, `publisher/publisher.py:153-162`) → `publish_failed` symptom. Tests `tests/test_garmin_patient_job.py:624-687,788-862`; docs `docs/DEMO_SETUP.md` §6.2/§8, `docs/CI_CD.md`, `docs/DEVICE_TESTING.md` §I16 |
| Follow-up — Report labels + morning sync (`feature/report-labels-morning-sync`, 2026-12-24) | Implemented | Session PDF tiers render `TIER_LONG_LABELS` (`app/config/displayText.js:20-25`): summary cards **Critical Events / Moderate Events / Low Priority Readings**; Current Tier badge, Tier Distribution and Reading Timeline tier column map Important→Moderate, Normal→Low Priority; QoS topic table keeps raw `sleep/important`/`sleep/normal` topic strings (`app/services/exportSessionReport.js:3,39,91-99,113,120-142`). `garmin.patient_job --all` is date-idempotent via `PostgresKeyStore.list_due_keys(night)` (`status='active' AND (last_fetch_night IS DISTINCT FROM <night> OR last_fetch_status IS DISTINCT FROM 'ok')`; `garmin/patient_job.py:70-71,207-223,493-500,607-608`): skips patients already `ok` for the date, retries `no_data`/failures/other nights, prints `no due garmin_keys rows for <night> — nothing to do` exit 0 when empty (`:613-618`); `--queued`/`--patient-id` unchanged (`:225-237,501-513,599-606`). `deploy/garmin-worker-setup.sh` schedules `--all` at 07:17, 09:17, 12:17 `Asia/Kuala_Lumpur` (three morning retries for late Garmin syncs; `:46-49`), converts to server-local cron hours from `date +%z` (`:51-78`): UTC box `17 23,1,4 * * *`, MYT box `17 7,9,12 * * *`, fractional-hour offsets rejected (`:58-59,77`); `flock -n /tmp/garmin-job.lock` on both cron lines (`:43-44`), queued line every minute unchanged. Tests `tests/test_garmin_patient_job.py:1042-1208`; docs `docs/DEMO_SETUP.md` §6.2, `docs/CI_CD.md`, `docs/DEVICE_TESTING.md` §I16–I17, `docs/ARCHITECTURE.md`, `docs/AUTH_API.md`, `docs/DATABASE.md`, `docs/DATA_MODEL.md`, `README.md`, `docs/PROJECT_OVERVIEW.md` |
| Follow-up — Persisted latest-session load (`feature/patient-latest-load`, 2026-12-24) | Implemented | `GET /readings/latest` patient-only (401 missing/invalid bearer, 403 doctor/admin; `api/main.py:562-576`), `latest_patient_session()` (`api/db.py:821-916`): newest reading-bearing session by `started_at DESC, session_id DESC` scoped to caller, `{"session": null}` when none, UTC ISO `startedAt`/`endedAt`/`ts` + epoch-ms `publishedAt`, `stats` counted from persisted `readings` only (`critical/important/normal/background/total`), `readings` newest 500 `seq ASC`, `latest` highest seq, `topic`/`reason` from the alert row when present else canonical `patient/<uuid>/sleep/<tier.lower()>`; app `fetchLatestReadings()` (`app/auth/apiAuth.js:417-420`), `SleepContext.refreshLatestReading()` on patient provider mount + `HomeScreen` `useFocusEffect` (`app/context/SleepContext.js:286-313,673-676`; `app/screens/HomeScreen.js:41-45`) seeds `buildPersistedPatientState` (`app/context/SleepContext.js:119-188`) — `currentData.lastUpdated: 'Last synced'`, `sessionStats`, last-10 `spo2History`, last-120 `sleepTimeline`, Critical/Important `eventLog` cap 50 id `persisted-<sessionId>-<seq>`; `lastPublishedAt` guard (`:300-307,483`) keeps newer live MQTT state; doctor/admin/`deviceSnapshots`/delivery/latency untouched; tests `tests/test_api_readings.py` (6 DB-backed), full sweep 489 passed; docs `docs/AUTH_API.md`, `docs/ARCHITECTURE.md`, `docs/DATA_MODEL.md`, `docs/DEMO_SETUP.md`, `docs/DEVICE_TESTING.md` §I18 |
| Remaining (non-code runtime/deploy) | Pending | Commit on `feature/real-use` + staging deploy and existing-server env/sync rollout (`docs/CI_CD.md`); host cron install is now automated by `deploy-staging` (`deploy/garmin-worker-setup.sh`, ci.yml:270-287) — server dry-run with an owner key still pending; manual on-device isolation/UI checklist (`docs/DEVICE_TESTING.md` §I) |

Open questions 1–10 were resolved by the owner's "approve all recommendations"
(2026-12-23, see [Open questions](#open-questions-owner--resolved)).

**Scope-gate note (2026-12-23).** FYP 2 in-scope remains the AWS deployment
(`docker-compose.aws.yml`, EC2 broker, RDS Postgres), the auth API (`api/`),
remote MQTT delivery, and extending the local stack (`docker-compose.yml`,
`ingest/`, local Postgres) that supports it. Item C (per-patient Garmin
Personal API pull) is an external vendor API and was outside the original
FYP 2 scope gate; it is **explicitly approved as pilot scope expansion by
owner + supervisor on 2026-12-23** (superseding the earlier exclusion for
this pilot only, building on the approved `feature/garmin-source` replay
design). No physical ESP32/firmware/hardware work; the simulated sensor
remains `data/generate_data.py` + `publisher/publisher.py`, and Garmin data
stays recorded/batch replay through `garmin/adapter.py` — never live
wearable monitoring.

**Deferrals (documented, not designed in depth here):** item D pre-launch
checklist (TLS termination, RDS cutover/backups, monitoring/alerting,
log retention); dynamic per-device credentials or an API WebSocket gateway
(both deferred); any live-wearable claim; multi-tenant/self-service
onboarding beyond the sync script.

**Locked decisions — explicit amendments needing owner approval (this note
does not silently change them):**

1. `mosquitto/mosquitto.conf` is locked. Per-patient ACLs require the
   minimal amendment **`acl_file /mosquitto/config/acl`** (see "Locked
   broker config amendment"). No other directive changes.
2. `benchmark/README.md` is the locked methodology contract, and
   `benchmark/run_soak.py` drives the **real publisher** as a subprocess
   with a harness subscriber on `sleep/#` + `session/#`
   (`benchmark/run_soak.py:13,58,434,453,485,498`; `benchmark/README.md:60-62`).
   Namespacing publisher topics therefore requires a harness topic-filter
   update (`run_soak.py`) and a one-sentence wording amendment in
   `benchmark/README.md:60-62`. No measurement rule, dataset, QoS policy,
   broker or `bench/#` experiment changes — but both files are locked and
   the decision is handed to the owner (open question 1).
3. `publisher/tier_rules.py` (thresholds + `TIER_QOS`) is untouched and
   continues to define tier→QoS in the namespaced topics.

**Companion / dependency — item A (multi-watch launcher, not designed
here):** `deploy/watches.conf` + `deploy/watch-up.sh` / `watch-down.sh`
are being built in parallel by `backend-dev`. This design only fixes the
contract it relies on: a watch entry supplies `PATIENT_ID` (account UUID),
`DEVICE_ID`, `CSV_PATH`, `LOOP_CSV`, optional `PUBLISH_INTERVAL`; because
the publisher derives its MQTT credentials from `PATIENT_ID` +
`MQTT_AUTH_SECRET` (below), `watch-up.sh` needs no credential editing —
only a synced account and a bound device.

## Decisions (this discussion)

1. **Per-patient topic namespace, legacy topics retired.** Every patient
   stream lives under `patient/<uuid>/...` (table below). `sleep/#`,
   `session/#`, `qos/ping`, `qos/pong`, `sleep/recommendation` are retired
   together across publisher, echo, ingest, AI, app and docs — one topic
   scheme, no dual-publish transition (the local anonymous dev broker keeps
   the same namespaced topics, just without ACL enforcement).
2. **Per-account MQTT credentials derived from one server secret
   (Option A recommended).** Username = role-prefixed account id
   (`p-<uuid>`, `d-<uuid>`, `a-<uuid>`) or fixed service names
   (`svc-ingest`, `svc-echo`, `svc-ai`); password =
   `base64url(HMAC-SHA256(MQTT_AUTH_SECRET, username))`. The app obtains its
   own credential at login (and via `GET /auth/mqtt-credentials`); the sync
   script derives every account's credential from the DB at sync time.
   No new password columns and no plaintext secrets at rest. DB-column
   storage (`users.mqtt_password`) is the documented alternative (rejected
   for pilot: adds migration/seeding and a plaintext secret in DB).
3. **Static broker auth (`mosquitto/passwd` + `mosquitto/acl`) synced from
   DB by `deploy/sync-mqtt-auth.sh`,** then broker reload. Closed-pilot
   onboarding is explicit script execution after account/link changes — no
   dynamic auth plugin, no API gateway.
4. **Minimal device identity: patient credentials are shared by the
   patient's app and their simulated watch publisher(s).** A patient
   credential can read its own namespace and write its own `sleep/#`,
   `session/#`, `qos/ping`. It cannot read or write another patient's
   namespace; per-device credentials are deferred. `DEVICE_ID`→patient
   binding (`devices` registry) remains for attribution metadata, roster
   device lists and the ingest cross-check.
5. **Ingest attributes by topic, cross-checks payload and registry.**
   Topic patient UUID is authoritative (ACL guarantees only that patient's
   credential can publish there); payload `patientId` must match or the
   message is dropped with a warning; a registry mismatch warns and keeps
   the topic patient. The old unbound-device fallback to seeded
   `PATIENT_UUID` is removed.
6. **Doctor ACLs are generated per `doctor_patients` link at sync time.**
   A new/unlinked link takes effect only after `sync-mqtt-auth.sh` +
   reload; an unlinked doctor keeps read access until the same re-sync.
   The app subscribes per linked patient (roster IDs), not via a broad
   doctor wildcard.
7. **Local dev stays on the anonymous native broker.** When
   `MQTT_AUTH_SECRET` is unset, the API omits the `mqtt` credential block,
   the app connects anonymously, and Python services connect without
   credentials; topics are still namespaced. ACL isolation is therefore a
   locked-stack property; documented limitation for local dev.
8. **Admin live view:** recommend a read-only admin MQTT account
   (`a-<uuid>`: `sleep/#`, `session/#`, `recommendation` across
   `patient/+/...`) so the existing admin Network/live view keeps working;
   admin API endpoints stay unchanged. Alternative is API-only admin (no
   admin MQTT creds) — open question 3.
9. **Baked app MQTT credentials are removed.** `EXPO_PUBLIC_MQTT_USER` /
   `EXPO_PUBLIC_MQTT_PASSWORD` disappear from `mqttService.js`, the env
   templates, `eas.example.json` and `build-apk.sh`'s required-key list;
   the login/session path supplies per-account credentials in memory /
   SecureStore.
10. **C storage:** new `garmin_keys` table, per-patient API key encrypted
    with `cryptography.fernet` using `GARMIN_KEY_ENC_KEY` from
    `.env.development`; additive migration (`CREATE TABLE IF NOT EXISTS`)
    in `postgres/init/01_schema.sql` + `api/db.py:ensure_setup`; endpoints
    are patient-only and never return the key (only `key_last4` + status).
11. **C job:** host-scheduled daily job (`garmin/patient_job.py`, cron /
    systemd timer after the morning watch sync) fetches each active
    patient's key's previous night via the existing fetcher functions,
    adapts with the existing adapter, writes under gitignored per-patient
    paths, and publishes once through the unchanged publisher with
    `DEVICE_ID=garmin-<patient_uuid>` (full UUID — collision-free, unlike
    the first-8 prefix shared by seeded UUIDs) and `LOOP_CSV=false`.
    `garmin/` stays out of the shared Docker image (invariant).
12. **C terms/guardrails:** each patient enters and uses their own Garmin
    Personal API key (personal, non-commercial use); Garmin data is
    recorded/batch replay (`event=unlabeled`); evaluation corpus stays
    `data/sleep_data_realistic.csv`; no tier-rule recalibration; no real
    fixture committed or baked into the public image.

## Current-state findings (file:line evidence)

| Area | Finding |
|---|---|
| Publisher topics | `publisher/publisher.py:173-194` publishes `session/{event}` (QoS 1, LWT `session/end` attached at `:99-110`); `:215` publishes `sleep/{tier_key}` at tier QoS; `:241` publishes `sleep/background` stats. `PATIENT_ID` only forms client id `sleep-publisher-<PATIENT_ID>` (`:91`) and payload fields; topics are global. |
| Echo | `publisher/echo.py:47-48` fixed `qos/ping` / `qos/pong`; subscribes `qos/ping` QoS 2 (`:58`) and publishes `qos/pong` verbatim (`:73`). |
| Ingest | `ingest/worker.py:99-101` subscribes `sleep/#` (QoS 2) + `session/#` (QoS 1); topic checks `:114`, `:145`, tier from payload `:152`; payload patient placeholder `PATIENT_UUID` (`:154,165`, config `:75-76`); attribution via device registry with unbound fallback to seeded patient (`:221-239`, `ingest/db.py:62-70`, writer `:268-282`); `session/end` LWT recovery `:298-321`. |
| AI publishing | `ai/recommend.py:25` default `sleep/recommendation`; `ai/demo.py:56` same default; `ai/mqtt.py:20-23` uses optional shared `MQTT_USER`/`MQTT_PASSWORD`; `ai/recommend.py:116-127` already resolves `patient_id` from the session/readings; `ai/demo.py:234-239` takes `--patient-id` / `AI_DEMO_PATIENT_ID`. |
| App MQTT | `app/services/mqttService.js:20-21` reads baked `EXPO_PUBLIC_MQTT_USER/PASSWORD`; `:69-70` subscribes `sleep/#` + `qos/pong`; `:80-83` attaches creds only when both baked strings exist. `app/context/SleepContext.js:233-257` branches on literal `qos/pong`, `sleep/recommendation`, `startsWith('sleep/')`; `:264-268` patient gate by payload `patientId`; `:436` publishes literal `qos/ping`; `:407-445` mounts connect once and disconnects on unmount. `app/App.js:153-181` mounts provider: doctor/admin unscoped, patient `patientId=user.patientId || user.id`. |
| Baked creds / APK | `app/.env.example:28-31` documents `EXPO_PUBLIC_MQTT_USER/PASSWORD`; local gitignored `app/.env.development:9-12` carries them (do not print values; remove from local file during rollout); `app/eas.example.json:8-9` bakes `sm` + password; `deploy/build-apk.sh:265` requires both keys; `app/app.config.js:13-23` requires only `EXPO_PUBLIC_BROKER_IP` + `EXPO_PUBLIC_API_URL`; `deploy/bootstrap.sh:332-337` prints shared MQTT user/password for pasting into `app/.env.development`. |
| Broker | `mosquitto/mosquitto.conf:17-26` — two listeners (1883 TCP, 9001 websockets), both `allow_anonymous false` + `password_file /mosquitto/config/passwd`; **no `acl_file` anywhere**; persistence/persistent-client settings `:29-33`; locked header `:3-15`. `docker-compose.aws.yml:52-72` pins `eclipse-mosquitto:2.1.2-alpine:57`, binds `./mosquitto:/mosquitto/config:67`. |
| Broker credentials | `deploy/bootstrap.sh:247-271` builds `mosquitto/passwd` with a single user `sm` (+ generated `MQTT_PASSWORD`); `:294-302` restarts broker on rotation/force; `deploy/deploy-update.sh:449-470` verifies live data with `mosquitto_sub -u sm -t 'sleep/#'`; `docker-compose.aws.yml:63-67,141-153` all Python services inherit `.env.development` via `env_file:42`, so `sm` is shared by publisher/ingest/echo/AI/app. `docs/DEMO_SETUP.md:199` documents the shared pair. |
| Local dev broker | `docker-compose.yml:13-42` runs only Postgres; native Mosquitto is anonymous (`docs/RUN_TERMINAL.md:172-215`), sanity tap `sleep/#` (`:136`); prerequisites `:29-50` still configure `MQTT_USER=sm`. |
| API auth/DB | `api/main.py:181-191` session response returns only `{user, token}`; login `:264-277`, register `:280-295`, google `:307-351`, admin create `:495-515`; `api/db.py:30-71` seeded users (`…0001..0004`), `ensure_setup` additive migration `:90-215`, `create_user:272-294`, `link_doctor:367-377`, `bind_device:407-450`, roster `list_doctor_patients:495-577`; schema `postgres/init/01_schema.sql:17-150` (users, doctor_patients, devices, sessions, readings, alerts, session_stats, seeds). |
| API config/security | `api/config.py:18-21` DSN, `:32-39` JWT secret validation, `:44-46` demo-seed flag; `api/security.py:39-46` bcrypt, `:54-63` 12 h JWT; `api/requirements.txt:8` already depends on `python-jose[cryptography]` (so `cryptography` is installed transitively — verify/pin explicitly). |
| Garmin fetcher | `garmin/fetch_personal_api.py:72-98` reads one global `GARMIN_API_KEY` from env / repo-root `.env.development`; token exchange `:121-140`; data GETs `:143-171`; raw output `:174-182`; redacted normalise `:332-379`; fixture write `:382-387`; CLI `--date` required `:397-442`; refusal paths `:431-436`; adapter contract `garmin/adapter.py:24-35` (`MAX_FILL_MINUTES=5`, `CSV_COLUMNS`, `UNLABELED_EVENT`), named refusals `:38-55`. |
| Garmin app/deploy | `app/auth/apiAuth.js:76-112` login returns `{user, token}` only; `app/screens/DeviceScreen.js` is the patient device/doctor-link screen; `api/requirements.txt` supplies psycopg2; `Dockerfile:27-35` copies api/ingest/publisher/ai + demo CSV only (**no `garmin/`**); `.gitignore:48-50` ignores `mosquitto/passwd` (not an acl file yet); `:99-106` ignores `data/garmin/raw/` and top-level `data/garmin/*.json|csv` (a new nested `data/garmin/patients/` directory would NOT be ignored — add it). |
| Benchmark/soak | `benchmark/run_benchmark.py:62-68` uses `bench/#` topics independently (unaffected); `benchmark/run_soak.py:43,58,434,453,485,498` spawns the real publisher and subscribes `sleep/#` + `session/#` with topic-name regexes — affected by namespacing (locked-file amendment, above). |

## Topic / ACL / auth design

### Topic map (retire legacy topics: yes)

| Purpose | New topic | QoS | Producer → consumer |
|---|---|---|---|
| Tier readings | `patient/<patient_uuid>/sleep/<critical\|important\|normal\|background>` | unchanged `TIER_QOS` (`publisher/tier_rules.py:42`): Critical 2, Important 1, Normal 0, Background 0 | publisher → ingest, patient app, linked doctor app, admin (if read grant) |
| Session lifecycle + LWT | `patient/<patient_uuid>/session/start`, `patient/<patient_uuid>/session/end` | 1 | publisher (LWT on `session/end`) → ingest |
| Latency probe | `patient/<patient_uuid>/qos/ping` → `patient/<patient_uuid>/qos/pong` | probe's advertised QoS (0/1/2), echo subscribes ping at QoS 2 | patient app → echo → patient app |
| AI recommendation | `patient/<patient_uuid>/recommendation` | 1 (existing publish default; retain optional) | AI (`recommend.py`/`demo.py`) → patient app, linked doctor app |

- `<patient_uuid>` is the account `patientId` (the account UUID for pilot
  accounts; `PATIENT_ID` must equal it — existing convention,
  `docs/DESIGN` garmin note decision 8). `PATIENT_ID` default in
  `.env.example:52` remains dev-only; locked-broker auth fails clearly if
  it does not resolve to a provisioned account.
- Payloads keep all existing fields; the payload `topic` field becomes the
  full namespaced topic (publisher `:230,255`, app derives tier/kind from
  the topic, ingest stores the received topic in `alerts.mqtt_topic`).
- LWT topic: `patient/<patient_uuid>/session/end` (`publisher.py:99-110`).
- Retired: `sleep/#`, `session/#`, `qos/ping`, `qos/pong`,
  `sleep/recommendation` (no dual-publish; docs/examples updated).

### Broker auth model

New secret in server `.env.development` (and placeholder in
`.env.example`): `MQTT_AUTH_SECRET` (≥ 32 random chars, generated by
`deploy/bootstrap.sh` with the same openssl pattern as `MQTT_PASSWORD`).
Derivation (stdlib HMAC-SHA256, no stored secret):

```
username = p-<patient_uuid> | d-<doctor_uuid> | a-<admin_uuid>
         | svc-ingest | svc-echo | svc-ai
password = urlsafe_b64encode(HMAC_SHA256(MQTT_AUTH_SECRET, username))
           with '=' padding stripped   (43 chars)
```

- **API at login/register/google:** `_session_response` (`api/main.py:181-191`)
  adds `mqtt: {username, password}` when `MQTT_AUTH_SECRET` is set; omitted
  (or `null`) when unset (anonymous local dev). New `GET
  /auth/mqtt-credentials` (bearer, any role) returns the same block for
  session restore and after secret rotation. The password is that
  account's credential only; `MQTT_AUTH_SECRET` never leaves the server.
- **Python services:** read `MQTT_AUTH_SECRET` from `.env.development`
  (already inherited by all containers via `env_file`,
  `docker-compose.aws.yml:42`). Publisher derives `p-<PATIENT_ID>` from
  `PATIENT_ID` (explicit `MQTT_USER`/`MQTT_PASSWORD` override still wins
  for ad-hoc runs); echo/ingest/AI use their fixed service usernames.
  When the secret is unset, they connect without credentials (anonymous
  dev broker; same "broker ignores credentials" behavior relied on today,
  `app/services/mqttService.js:19`).
- **Rotation:** rotate `MQTT_AUTH_SECRET` in `.env.development`, re-run
  `deploy/sync-mqtt-auth.sh` (+ reload), users re-login/re-fetch; the old
  `sm` user is removed from `mosquitto/passwd`. Per-user revocation is
  coarse (rotate secret or delete the user row + re-sync); documented
  limitation.
- **`DEVICE_ID` interaction:** `devices` registry unchanged
  (`postgres/init/01_schema.sql:56-61`, `api/main.py:417-431`). A watch
  publishes with its patient's credential and its own `DEVICE_ID`; the
  topic supplies the patient identity. Per-device credentials (device row
  → own username/ACL) deferred.

### Generated ACL file (`mosquitto/acl`, exact example, seeded accounts)

```
# Generated by deploy/sync-mqtt-auth.sh from users + doctor_patients — do not edit.
# Default deny: every permission is listed explicitly.

# Patients (one block per role='patient')
user p-00000000-0000-0000-0000-000000000002
topic read patient/00000000-0000-0000-0000-000000000002/#
topic write patient/00000000-0000-0000-0000-000000000002/sleep/#
topic write patient/00000000-0000-0000-0000-000000000002/session/#
topic write patient/00000000-0000-0000-0000-000000000002/qos/ping

# Doctors (3 read lines per doctor_patients row)
user d-00000000-0000-0000-0000-000000000001
topic read patient/00000000-0000-0000-0000-000000000002/sleep/#
topic read patient/00000000-0000-0000-0000-000000000002/session/#
topic read patient/00000000-0000-0000-0000-000000000002/recommendation

# Admins (pilot choice — read-only live view; open question 3)
user a-00000000-0000-0000-0000-000000000003
topic read patient/+/sleep/#
topic read patient/+/session/#
topic read patient/+/recommendation

# Service accounts
user svc-ingest
topic read patient/+/sleep/#
topic read patient/+/session/#

user svc-echo
topic read patient/+/qos/ping
topic write patient/+/qos/pong

user svc-ai
topic write patient/+/recommendation
```

Notes:
- Patient read is whole-own-namespace (`#`), write is limited to its own
  data + ping (cannot forge its own `recommendation` or `qos/pong`).
- `+` in ACL topic lines is Mosquitto's single-level wildcard; explicit
  per-patient doctor lines avoid granting any wildcard across patients.
- Mosquitto 2.x checks ACL on both SUBSCRIBE and delivery; whether a
  doctor subscription to `patient/+/#` is rejected outright while explicit
  per-patient subscriptions succeed must be verified on the pinned image
  (**to verify**); the design already subscribes per linked patient.
- No `pattern` lines are used; explicit generated blocks keep the ACL
  readable and testable offline.

### Locked broker config amendment (`mosquitto/mosquitto.conf`)

Minimal change: add **one** directive, `acl_file /mosquitto/config/acl`
(global setting; `per_listener_settings` is not set, so it applies to both
listeners; if the pinned 2.1.2 image requires it repeated per listener like
`password_file`, mirror that block — **to verify** before editing). The
current `allow_anonymous false` + `password_file` stay; no port, TLS,
persistence or logging change. The header comment's single-user `sm`
rotation recipe and `deploy/bootstrap.sh` / `deploy/deploy-update.sh`
verification must be updated alongside (see file matrix). **Owner approval
required** before this locked file is touched.

### Sync / provisioning flow (`deploy/sync-mqtt-auth.sh`, new)

```
DB (users, doctor_patients) + .env.development MQTT_AUTH_SECRET
        │  host psql (or docker exec sleep-postgres psql in TEST) → rows
        ▼
derive passwords (python3 stdlib HMAC) → write mosquitto/passwd.tmp via the
pinned eclipse-mosquitto:2.1.2-alpine mosquitto_passwd container (one entry per
patient/doctor/admin + svc-ingest/svc-echo/svc-ai; chown 1883:1883, chmod 600)
write mosquitto/acl.tmp from the same rows (chmod 600)
        ▼  atomic mv over mosquitto/passwd and mosquitto/acl
reload broker: docker kill -s HUP sleep-broker (fallback:
docker compose -f docker-compose.aws.yml --env-file .env.development restart broker)
```

- Host prerequisites already exist per `deploy/bootstrap.sh:59-61`:
  `docker`, `docker compose`, `openssl`, `psql` client (plus `python3` only
  if present; vulnerability: verify `python3` on server, else run the same
  HMAC via the pinned container — implementation choice for `fyp-manager`).
- Idempotent: regenerates both files from DB every run. `--dry-run` prints
  counts/usernames only, never passwords. Passwords never on argv where
  avoidable (stdin/config-file recipe as in `deploy-update.sh:449-458`
  where the pinned tools allow it — **to verify** `mosquitto_passwd -b`
  argv exposure; it historically takes the password on argv, which is
  server-local and short-lived).
- When to run (closed-pilot runbook): fresh bootstrap; after `/auth/register`,
  `/auth/google` first sign-in, `/admin/users`, or account deletion;
  after `/auth/link-doctor` changes; after rotating `MQTT_AUTH_SECRET`.
- Broker reload: SIGHUP reloads `password_file`/`acl_file` in Mosquitto 2.x
  (**to verify** on `2.1.2-alpine`); fallback is compose `restart broker`
  (persistence settings at `mosquitto/mosquitto.conf:29-33` preserve
  sessions/queues). Reload/restart may briefly disrupt live traffic —
  onboarding outside demo minutes.
- Local dev: no native broker ACL sync (anonymous broker ignores
  passwd/acl); the script is for the locked stack (and can be dry-run
  locally).

### Data flow (text)

```
PATIENT FLOW (locked stack)
  app ──POST /auth/login (email,pass)──► api ──verify bcrypt──► Postgres
       ◄──{user, token, mqtt:{username:p-<uuid>, password:derived}}──
  app ──MQTT CONNECT ws://broker:9001  user=p-<uuid> ──► Mosquitto (passwd+acl)
  app ──SUBSCRIBE patient/<own-uuid>/# (QoS 2)──► allowed by own read rule
  watch publisher (PATIENT_ID=<own-uuid>, DEVICE_ID=watch-1, derived creds)
       ──PUBLISH patient/<uuid>/session/start|end (LWT session/end, QoS 1)
       ──PUBLISH patient/<uuid>/sleep/<tier> (TIER_QOS)
       ──PUBLISH patient/<uuid>/sleep/background (stats, QoS 0)
  Mosquitto routes own sleep/# → patient app; own sleep/# + session/# → svc-ingest
  svc-ingest ──subscribe patient/+/sleep/# (Q2), patient/+/session/# (Q1)
             ──parse patient from topic; cross-check payload.patientId; registry check
             ──insert sessions/readings/alerts/session_stats (unchanged schema)
  app ──PUBLISH patient/<uuid>/qos/ping ─► Mosquitto ─► svc-echo (read ping)
       ◄─ svc-echo writes patient/<uuid>/qos/pong ◄─ patient app computes RTT/2
  AI (svc-ai) ──PUBLISH patient/<uuid>/recommendation (QoS 1)──► patient app

DOCTOR / ADMIN FLOW
  doctor login ─► mqtt creds d-<uuid>; GET /patients → linked patient IDs
  app subscribes patient/<linked-uuid>/# per linked patient (ACL allows only linked)
  broker delivers only linked patients' sleep/# (QoS 2) + recommendation
  admin (if read grant) subscribes patient/+/sleep/#, session/#, recommendation

LOCAL DEV (anonymous native broker, MQTT_AUTH_SECRET unset)
  api login omits mqtt block; app/services connect without credentials;
  same patient/<uuid>/... topics; no ACL enforcement (documented limitation).
```

## Ingest changes (B-lite)

- `ingest/worker.py`:
  - Subscriptions in `on_connect` (`:93-101`):
    `patient/+/sleep/#` QoS 2 and `patient/+/session/#` QoS 1 (replace
    `sleep/#` and `session/#`).
  - `on_message` (`:104-173`): parse `^patient/([^/]+)/(sleep|session)/(.+)$`.
    Unknown/malformed topic → drop + warning. Session events: require
    `sessionId`; attach `patient_id` from topic. Readings: require
    `sessionId` + `seq`; `sleep/background` without `seq` still means
    periodic stats and is skipped (`:145-146` becomes topic-suffix check).
    Cross-check payload `patientId` against topic patient: mismatch → drop
    with warning (do not persist either identity). Carry
    `patient_id` in the queue item; remove the placeholder-`PATIENT_UUID`
    column values (`:154,165,168-172`).
  - `resolve_session_patient` (`:221-239`): topic patient is the result;
    keep a device-registry cross-check via `ingest/db.py` (bound device to
    a different patient → warning, topic patient still wins; unbound
    device → warning once per device, topic patient used; no fallback to
    `PATIENT_UUID`). Validate the topic patient exists in `users` before
    inserting (prevents FK crash on a rogue/unknown namespace; cache per
    session) — add a small lookup in `ingest/db.py`.
  - `session_end` LWT recovery (`:298-321`) uses topic patient; `DEVICE_ID`
    env fallback (`:76,306`) only where payload omits `deviceId`.
- `ingest/db.py`: add `user_exists`/`patient_for_device` helper alongside
  `resolve_patient:62-70` (keep function for the cross-check); no schema
  change (`sessions`, `readings`, `alerts`, `session_stats` unchanged).
- Tests: extend `tests/test_ingest_worker.py`, `tests/test_dual_stream.py`,
  `tests/test_device_registry.py` to the namespaced topics (existing DB
  tests self-skip without Postgres via `tests/conftest.py:87-113`).

## App changes (B-lite)

- `app/services/mqttService.js`: delete baked env creds (`:20-21`);
  `connectMQTT(onMessage, onStatus, { username, password, topics })`
  attaches credentials only when strings exist (`:80-83` unchanged rule for
  anonymous dev); subscribe list replaces `:69-70` — patient
  `patient/<own-uuid>/#`; doctor per linked patient; admin as granted
  (subscribe with QoS 2, same downgrade semantics). Logout/disconnect
  (`:135-151`) stays and is driven by provider unmount.
- `app/context/SleepContext.js`:
  - receive `{ user, mqtt, role }` (or props from `App.js`); replace literal
    topic checks (`:233-257`) with a `parseTopic(topic)` helper returning
    `{ patientId, kind: 'sleep'|'session'|'qos'|'recommendation', tier }`;
    `qos/pong` accepted only in own namespace and matched by `pingId`;
    recommendation keyed by payload `patientId` (still present).
  - patient mode: subscribe own namespace; `isOwnPatient` gate (`:264-268`)
    stays as defence in depth (topic patient is the primary identity);
    latency ping (`:436`) becomes `patient/<own-uuid>/qos/ping` and runs
    only for patient accounts (doctor/admin ACLs are read-only → latency
    readout shows `—`; documented UI consequence).
  - doctor mode: fetch linked patients (`fetchPatients`, already in
    `apiAuth.js:351-354`) and subscribe each `patient/<id>/#`; refresh on
    reconnect/roster change. Per-patient state keys (`:87,271`) unchanged.
  - admin mode: subscribe within admin grant (open question 3).
  - credentials: taken from login response / `GET /auth/mqtt-credentials`;
    stored alongside the session (prefer SecureStore; at minimum React
    state + SecureStore, never baked into the bundle); cleared on logout.
- `app/auth/apiAuth.js`: parse `mqtt` from login/register/google responses
  (`:76-112,137-161`); add `fetchMqttCredentials()` for session restore;
  add Garmin key calls (see C design). `app/App.js`: pass credentials and
  role into `SleepProvider`; logout already clears user → provider
  unmounts (`App.js:114-117,175-181`).
- `app/screens/DeviceScreen.js`: add Garmin Connect card (C design).
- Remove baked MQTT env: `app/.env.example:28-31` (replace with note that
  credentials come from login; laptop anonymous broker still works with no
  env), `app/eas.example.json:8-9` (delete MQTT user/password keys),
  `deploy/build-apk.sh:265` (drop `EXPO_PUBLIC_MQTT_USER/PASSWORD` from
  required keys), local `app/.env.development` (gitignored — remove stale
  values during rollout; do not commit). `app/config/appConfig.js` already
  only requires broker URL/API URL.
- `app/screens*` note: `docs/DEMO_SETUP.md:114-128` client-side gate text
  and `docs/MQTT_SETUP.md:185-231` topic/QoS table need topic updates
  (doc matrix).

## C design — per-user Garmin nightly pull

### Schema (`garmin_keys`, additive)

Added to `postgres/init/01_schema.sql` (fresh DBs) and `api/db.py:ensure_setup`
with `CREATE TABLE IF NOT EXISTS` (existing DBs upgrade on API start, same
pattern as `devices` at `api/db.py:118-127`):

```sql
CREATE TABLE IF NOT EXISTS garmin_keys (
    patient_id        UUID PRIMARY KEY REFERENCES users(user_id) ON DELETE CASCADE,
    api_key_enc       BYTEA NOT NULL,                 -- Fernet token of the Personal API key
    key_last4         VARCHAR(4),                     -- display hint only, never the key
    expires_on        DATE,                           -- optional patient-supplied expiry
    status            VARCHAR(16) NOT NULL DEFAULT 'active'
                      CHECK (status IN ('active', 'invalid')),
    updated_at        TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    last_fetch_at     TIMESTAMPTZ,
    last_fetch_night  DATE,
    last_fetch_status VARCHAR(120)                    -- bounded code, e.g. ok | no_data | auth_failed
);
```

- Encryption: `cryptography.fernet.Fernet` with `GARMIN_KEY_ENC_KEY`
  (urlsafe-base64 32 bytes) in `.env.development`; generated by
  `deploy/bootstrap.sh` (openssl + tr, or stdlib `base64`/`os.urandom` via
  a throwaway Python container — implementation choice; never a
  placeholder that silently encrypts in production). `api/config.py`
  exposes it; when unset, the Garmin endpoints answer `503 Garmin key
  storage not configured` (email/password login stays unaffected).
  `cryptography` is currently transitive via `python-jose[cryptography]`
  (`api/requirements.txt:8`) — pin it explicitly (**to verify** the
  version available in `.venv-dev`).
- Key never returned after write (`GET` returns status only); never logged;
  never put in URLs (bearer header + JSON body only, per `api/main.py:207-221`
  transport rule).

### API endpoints (patient-only; `403` for doctor/admin; `401` per bearer gate)

| Method | Path | Request | Response |
|---|---|---|---|
| `PUT` | `/garmin/key` | `{api_key: str (min 1, max 512), expires_on?: "YYYY-MM-DD"\|null}` | `{configured: true, key_last4, expires_on, updated_at}` — encrypts+upserts, sets `status='active'`, clears stale `last_fetch_status` |
| `GET` | `/garmin/status` | — | `{configured, key_last4, expires_on, updated_at, last_fetch_at, last_fetch_night, last_fetch_status}` (`configured:false` with nulls when no row) |
| `DELETE` | `/garmin/key` | — | `{configured: false}` (idempotent; deletes row) |

- New `api/db.py` functions: `upsert_garmin_key`, `get_garmin_key_status`,
  `delete_garmin_key`, plus internal `get_garmin_key_encrypted(patient_id)`
  for the job (or job connects via DSN directly). Clear-text key only
  enters the process for PUT (encrypt immediately) and for the job
  (decrypt in memory just before token exchange).
- Admin/doctor have no endpoint to read any key; patient can only touch
  their own row (`claims["sub"]`).

### Fetcher job (`garmin/patient_job.py`, new) and CLI

Builds on the existing fetcher functions (`garmin/fetch_personal_api.py`:
`exchange_api_key:121-140`, `fetch_raw:143-171`, `save_raw:174-182`,
`normalise_night:332-379`, `write_fixture:382-387`) and the unchanged
adapter (`garmin/adapter.py`). Existing `--api-key`/global-`GARMIN_API_KEY`
manual capture stays for dev/owner single-night runs.

CLI:
```
.venv-dev/bin/python -m garmin.patient_job --all --date 2026-12-24
.venv-dev/bin/python -m garmin.patient_job --patient-id <uuid> --date 2026-12-24
```
Per patient (`status='active'`, or `--patient-id`):
1. Decrypt `api_key_enc`; exchange token; fetch raw endpoints; save raw to
   `data/garmin/raw/<patient_uuid>/<night>/` (already gitignored);
   normalise + write fixture/CSV to
   `data/garmin/patients/<patient_uuid>/<night>.json|.csv` (**add
   `data/garmin/patients/` to `.gitignore`** — existing `data/garmin/*.json`
   glob does not match nested files). Redaction unchanged (whitelist only,
   `normalise_night`).
2. Adapt (same refusal policy; no `--allow-fallback` by default).
3. Upsert `devices` row `garmin-<patient_uuid>` (full UUID, display name
   `Garmin Connect`) for that patient; if the row exists bound to a
   different patient, refuse this patient and record `publish_failed`.
4. Publish once via the **unchanged** publisher script as a subprocess:
   `PATIENT_ID=<patient_uuid>`, `DEVICE_ID=garmin-<patient_uuid>`,
   `CSV_PATH=<night.csv>`, `LOOP_CSV=false`, small `PUBLISH_INTERVAL`
   (e.g. 0.05), `MQTT_HOST/PORT` from env; credentials derive as in B-lite.
   This emits `patient/<uuid>/session/start`, the night's readings to
   `patient/<uuid>/sleep/<tier>`, and `session/end` (clean) — ingest
   attributes the session/device to the patient from the topic.
5. Record outcome in `garmin_keys.last_fetch_at/night/status`; per-patient
   failures never abort the loop over other patients.
6. Optional follow-up (open question 8): run `ai.recommend --patient-id
   <uuid> --publish` after a successful publish; the existing nightly gate
   may honestly return "unavailable" on sparse Garmin nights — never paper
   over it.

Failure states (recorded in `last_fetch_status`; `status` only flips to
`invalid` when the key itself is rejected):
| State | Trigger | Key status | Next action |
|---|---|---|---|
| `ok` | fetch + adapt + publish succeeded | active | next night |
| `no_data` | `FetchError("no sleep data returned…")` | active | retry next night |
| `auth_failed` | HTTP 401/403 on token/GET (revoked/expired key) | invalid | stop retrying until patient re-PUTs key (PUT resets to active) |
| `rate_limited` | HTTP 429 | active | retry next night |
| `adapter_refused:<Class>` | summary-only SpO2 / missing HRV / empty night (`adapter.py:38-55`) | active | no publish; diagnose next night |
| `publish_failed` | publisher non-zero (incl. missing publisher deps — `ModuleNotFoundError: paho`; install `api/requirements.txt` + `publisher/requirements.txt`; or an unresolvable broker host — host-run `broker`/`mosquitto` without the `127.0.0.1` rewrite logs `[Errno -3] Temporary failure in name resolution` 10×) / device bound to another patient | active | log + runbook |

Scheduler: **host cron / systemd timer on the EC2 box** (or pilot host)
running from the repo checkout with `.venv-dev` (install
`api/requirements.txt` + `publisher/requirements.txt` for psycopg2,
cryptography, paho-mqtt, pandas, numpy, python-dotenv — the worker launches
`publisher/publisher.py` as a subprocess, `garmin/patient_job.py:259-290`):
daily after the
morning watch sync, e.g. `17 7 * * * cd /opt/SleepMonitor && .venv-dev/bin/python
-m garmin.patient_job --all --date "$(date +\%F)"` (server-local date =
Garmin sleep calendar date; allow `--date` override). Rationale for host
scheduler rather than compose service: `Dockerfile:27-35` deliberately
does not ship `garmin/` (invariant — no Garmin fetch code/real data in the
public image). Token is re-exchanged each run (24 h token lifetime is
irrelevant between nights); Personal API key expiry is up to 365 days —
`expires_on` is advisory, 401/403 drives `invalid`. Terms: each patient's
own key, personal/non-commercial use; the app shows the terms note before
saving. No real fixture committed or baked; per-patient files remain
gitignored and local to the server/host.

### App UI (patient only)

- `app/screens/DeviceScreen.js` — add a `Garmin Connect` section card below
  the bound-watches list (the screen is already patient-only "My Device"):
  masked key input (`secureTextEntry`), optional expiry date field, Save
  (PUT) / Remove (DELETE), status line (`configured`, `•••• last4`,
  `last_fetch_night`, `last_fetch_status` human-mapped), terms note
  ("uses your own Garmin Personal API key; recorded overnight data only").
  Never displays the saved key; refresh on focus like `load()` (`:61-94`).
- `app/auth/apiAuth.js` — `saveGarminKey(apiKey, expiresOn?)`,
  `fetchGarminStatus()`, `deleteGarminKey()` via `authedFetch` (`:314-348`).

### Data flow (text, C)

```
patient app (DeviceScreen) ──PUT /garmin/key {api_key}──► api (patient JWT)
      api: Fernet.encrypt(key) ──► Postgres garmin_keys (api_key_enc, last4, active)
                                    ▲
daily host cron (after morning watch sync):
  garmin.patient_job --all --date <today>
    for each active garmin_keys row:
      decrypt key → POST Garmin token (24 h) → GET dailySleep/dailyHeartRate/
      spo2acclimation/hrv/dailysummaries → raw under data/garmin/raw/<uuid>/<date>/
      → normalise (redacted) → data/garmin/patients/<uuid>/<date>.json
      → adapter (event=unlabeled, 1-min rows, gaps omitted) → <date>.csv
      → upsert devices(garmin-<uuid>) → run publisher once
           (PATIENT_ID=<uuid>, DEVICE_ID=garmin-<uuid>, LOOP_CSV=false)
      → patient/<uuid>/session/start, sleep/<tier>, session/end
      → broker ACL (p-<uuid>) → svc-ingest (topic patient = <uuid>)
      → Postgres sessions/readings/alerts/session_stats for that patient
      → patient app + linked doctor see it on the normal screens/roster
      → update last_fetch_at/night/status
  failures → last_fetch_status only; 401/403 → status='invalid'
```

## File-change matrix

| Component | File(s) | Change | Notes |
|---|---|---|---|
| `publisher/` | `publisher/publisher.py` | Namespaced topics (`patient/<PATIENT_ID>/sleep/<tier>`, `session/start\|end`), LWT `patient/<PATIENT_ID>/session/end`, payload `topic` full path, derived creds from `PATIENT_ID` + `MQTT_AUTH_SECRET` (explicit `MQTT_USER/PASSWORD` override), clear auth error if locked broker rejects. | `tier_rules.py` untouched; `start_sim_device.sh` passes through env unchanged (A's `watch-up.sh` contract). |
| `publisher/` | `publisher/echo.py` | Subscribe `patient/+/qos/ping` (QoS 2), publish `patient/<uuid>/qos/pong` from the incoming topic prefix; `svc-echo` derived creds. | Payload relayed verbatim; no latency math added. |
| `ingest/` | `ingest/worker.py`, `ingest/db.py` | Subscriptions + topic parser, topic-patient identity, payload/registry cross-check, drop mismatch, existence check; remove unbound fallback to seeded patient. | Schema unchanged; existing DB tests self-skip without Postgres. |
| `ai/` | `ai/recommend.py`, `ai/demo.py`, `ai/mqtt.py` | Default topic `patient/<patient_uuid>/recommendation` derived from the resolved patient id (override still possible); `svc-ai` derived creds; `ai-demo` compose args unchanged (`AI_DEMO_PATIENT_ID`). | Model/classifier untouched. |
| `api/` | `api/mqtt_auth.py` (new helper), `api/main.py`, `api/db.py`, `api/config.py`, `api/security.py` (if helper placement there), `api/requirements.txt` | `derive_mqtt_credentials()`; login/register/google response `mqtt` block + `GET /auth/mqtt-credentials`; `garmin_keys` migration + CRUD/lookup helpers; Garmin endpoints; `GARMIN_KEY_ENC_KEY`, `MQTT_AUTH_SECRET` config; pin `cryptography`. | Never return keys/passwords except the caller's own MQTT credential. |
| `garmin/` | `garmin/patient_job.py` (new), `garmin/fetch_personal_api.py` (factor functions usable by job; per-patient output flags if needed), `garmin/key_store.py` or shared helper | Nightly per-patient fetch/adapt/publish/status job; keep manual `--api-key`/`GARMIN_API_KEY` path for dev; stdlib-only fetcher remains importable. | `garmin/` stays out of `Dockerfile`; add `tests/test_garmin_patient_job.py`. |
| `app/` | `services/mqttService.js`, `context/SleepContext.js`, `App.js`, `auth/apiAuth.js`, `screens/DeviceScreen.js`, `.env.example`, `eas.example.json` | Login creds + per-role subscriptions + topic parser; remove baked MQTT env; Garmin key UI + API calls. | Local gitignored `app/.env.development` cleaned during rollout; no JS test runner (`app/package.json`). |
| `deploy/` | `deploy/sync-mqtt-auth.sh` (new), `deploy/bootstrap.sh`, `deploy/deploy-update.sh`, `deploy/build-apk.sh` | Sync script (DB → passwd/acl, reload); bootstrap template adds `MQTT_AUTH_SECRET`, `GARMIN_KEY_ENC_KEY`, initial sync replaces single-`sm` passwd, handoff print stops showing shared MQTT password; verify_broker uses namespaced topic + service creds; build-apk drops MQTT creds from required keys. | `--rotate-mqtt-password` rotates `MQTT_AUTH_SECRET` and re-syncs. A's `watches.conf`/`watch-*.sh` parallel (contract only). |
| `mosquitto/` | `mosquitto/mosquitto.conf` (**locked**), generated `mosquitto/passwd`, new generated `mosquitto/acl` | Add `acl_file /mosquitto/config/acl` (owner approval, see above); sync script generates passwd+acl. | Add `mosquitto/acl` to `.gitignore`; both files server-local, never committed. |
| `docker-compose.aws.yml` | — (review only) | No structural change expected: broker volume already mounts `./mosquitto:/mosquitto/config` (`:67`); all services inherit `.env.development` (`:42`); `publisher` uses `PATIENT_ID` env; `ai-demo` command unchanged. Verify no `sm`-specific env assumptions remain. | `docker compose config --quiet` gate. |
| `postgres/` | `postgres/init/01_schema.sql`, `.gitignore` | Add `garmin_keys` table to fresh schema; `.gitignore` entries for `mosquitto/acl`, `data/garmin/patients/`. | Additive only; no existing table changes. |
| Docs | `docs/DEMO_SETUP.md`, `docs/MQTT_SETUP.md`, `docs/RUN_TERMINAL.md`, `docs/AUTH_API.md`, `docs/DATABASE.md`, `docs/DATA_MODEL.md`, `docs/PROJECT_OVERVIEW.md`, `docs/NFR_EVIDENCE.md`, root `.env.example`, `app/.env.example`, README | New topic map/ACL/sync runbook, local-dev anonymous note, login `mqtt` block + Garmin endpoints, Garmin key/job/privacy/terms, pilot onboarding; remove shared `sm` claims. | Documentation only; no methodology statements beyond approved README amendment. |
| Bench/locked | `benchmark/run_soak.py`, `benchmark/README.md` (**locked**) | Soak harness subscribes to `patient/+/sleep/#` + `patient/+/session/#` and parses namespaced topics/log lines; README line 60-62 wording amendment. | **Owner decision required** (open question 1). `run_benchmark.py` (`bench/#`) untouched. |
| CI | `.github/workflows/ci.yml` | Extend ruff scope to `garmin` if `garmin/patient_job.py` lands; pytest collects `tests/` already. | Keep CI parity commands. |

## Risks & limitations

| Risk / limitation | Grounded cause | Mitigation / acceptance |
|---|---|---|
| Static ACL staleness | ACL/passwd generated only on `sync-mqtt-auth.sh`; new account cannot connect until run; doctor link/unlink and new patients lag; unlinked doctor keeps read until re-sync | Documented closed-pilot runbook: run sync after account/link changes; status/verification checks include sync-needed detection (optional `sync` diff mode); limitation stated plainly. Not a real-time provisioning system (deferred dynamic auth). |
| Broker reload disruption | SIGHUP/restart during sync | Verify SIGHUP reloads files on pinned 2.1.2-alpine; fallback compose restart; persistence keeps queues/sessions (`mosquitto.conf:29-33`); run sync outside demo minutes. |
| Single shared secret | `MQTT_AUTH_SECRET` derives all account passwords; `.env.development` is shared by all compose services (existing trust boundary, `docker-compose.aws.yml:42`) | Server-local secret (gitignored, 600), never in app/image; rotation = rotate + sync + re-login; compromise scope = all broker identities, documented. |
| Patient creds shared app + watch | Same `p-<uuid>` credential used by app and simulated publisher | Patient can only read/write own namespace (cannot cross patients); per-device creds deferred; risk is self-data injection only. |
| Wrong `PATIENT_ID` / unbound device | Namespace + ACL key on `PATIENT_ID` = account UUID; default `patient-001` (`publisher.py:49-52`, `.env.example:52`) does not map to an account | Locked broker rejects auth/subscription clearly; runbook/A launcher sets account UUID; ingest warns on registry mismatch; patient app shows own namespace only. |
| Mosquitto wildcard subscription ACL behavior | Doctor wildcard `patient/+/#` may be rejected; admin wildcard grant needs explicit rules | App subscribes per linked patient (roster IDs); verify pinned broker behavior during Stage 1; admin ACL uses explicit `patient/+/...` lines. |
| Local dev has no isolation | Native broker anonymous (`docs/RUN_TERMINAL.md:172-215`), no ACL | Documented: isolation is verified on locked container stack; dev fallback keeps anonymous connectivity when `MQTT_AUTH_SECRET` unset. |
| Locked-file amendments | `mosquitto/mosquitto.conf` + `benchmark/README.md`/`run_soak.py` changes required | Explicit in this note; no edit until owner approves; soak harness change preserves measurement methodology (same dataset/QoS/broker/experiments, only topic names). |
| Baked APK credentials removed | App needs creds at login; offline restore needs cached creds | Store in SecureStore with session; `GET /auth/mqtt-credentials` refresh; if API unreachable at restore, live MQTT waits until reconnect/login — UI still works from cached state. |
| Doctor/admin latency readout | Doctor/admin have read-only ACLs (no `qos/ping` write) | Latency probe patient-only; Network latency shows `—` for doctor/admin (or admin write grant if owner prefers, open question). |
| Garmin key encryption key loss | `GARMIN_KEY_ENC_KEY` deleted/rotated without re-entry | Patient re-PUTs key; status shows `invalid`/failures; document key handling in deployment notes. |
| Garmin failure states | No data, 401/403, 429, summary-only SpO2, missing HRV (`garmin/adapter.py:38-55`) | Per-patient status recorded; key marked `invalid` only on 401/403 until re-save; per-patient failure isolation in job; never publish partial/summary-spread data. |
| Garmin replay clock / sparse data | Publisher stamps replay time (`publisher.py:163-165`), hourly SpO2 gaps (`docs/design/garmin-venu3-integration.md:342-355`) | Existing documented limitation; AI gate may return "unavailable"; no live-wearable or apnea claims; evaluation stays synthetic corpus. |
| Garmin terms/privacy | Per-user Personal API keys; personal non-commercial use | Each patient supplies own key; stored encrypted, never echoed; raw/fixture/CSV under gitignored per-patient dirs, not in image/repo; app terms note. |
| No Postgres/broker in CI | DB tests self-skip (`tests/conftest.py:87-113`); broker ACL not available in CI | Offline unit tests cover topic parser, credential derivation, ACL/passwd generation and job logic with stubs; isolation smoke is a manual stack/on-device step. |
| Demo timeline readiness | Two features + locked-file approvals + A parallel | Stage order below puts B-lite broker/topics first, C after namespaced publish path exists; owner decisions front-loaded Stage 0. |

## Staged plan (with acceptance criteria + verification)

Effort estimate: **~6.5–9.5 dev days** (B-lite ~3.5–5, C ~2.5–3.5,
docs/runbooks/verification ~0.5–1), excluding A (parallel, backend-dev)
and excluding a real Garmin night capture (already available locally from
`feature/garmin-source`; not committed).

| Stage | Deliverable | Effort | Acceptance criteria / verification |
|---|---|---|---|
| 0 | **Owner decisions** on locked files and open questions 1–4 (mosquitto.conf `acl_file`; benchmark README/soak harness topic update; credential model; admin MQTT scope; Garmin scheduler host) | 0 (meeting) | Decisions recorded in this note or follow-up; no locked file touched before explicit yes. |
| 1 | **Broker auth/ACL foundation** — `api/mqtt_auth.py` derivation, `deploy/sync-mqtt-auth.sh`, `mosquitto/acl` generation, `.gitignore`, bootstrap secrets (`MQTT_AUTH_SECRET`, `GARMIN_KEY_ENC_KEY`) and passwd replacement; `mosquitto/mosquitto.conf` `acl_file` amendment (approved) | 1.5–2 days | `python -m pytest tests/test_mqtt_auth.py tests/test_mqtt_sync.py -q`; `ruff check api ingest publisher tests`; sync produces passwd (7 accounts for seeds: p×2, d, a, 3 services) + acl; broker reloads; `mosquitto_sub` negative check: `p-…0002` cannot read `patient/…0004/#`; `svc-echo` ping→pong works for `patient/…0002`; `docker compose -f docker-compose.aws.yml --env-file .env.development config --quiet`. |
| 2 | **Namespaced topics end-to-end (backend)** — publisher, echo, ingest, AI topic defaults; locked `benchmark/run_soak.py` + `benchmark/README.md:60-62` update (approved); test updates (`test_publisher_contract.py`, `test_ingest_worker.py`, `test_dual_stream.py`, `test_device_registry.py`) | 1.5–2 days | `.venv-dev/bin/python -m pytest tests/ -q` (no Postgres → DB tests self-skip) and full sweep `.venv-dev/bin/python -m pytest tests/ benchmark/tests/ ai/tests/ -q`; `ruff check api ingest publisher tests garmin`; stack smoke: `mosquitto_sub -t 'patient/+/sleep/#'` with `svc-ingest` shows tier messages; ingest rows carry topic patient; LWT session/end closes session; echo relays own namespace; `ai.recommend --publish` writes `patient/<uuid>/recommendation`. |
| 3 | **App credential + namespace changes** — login `mqtt` block + `GET /auth/mqtt-credentials`, `mqttService.js`, `SleepContext.js`, `App.js`, per-role subscriptions, remove baked env from `app/.env.example`, `app/eas.example.json`, `deploy/build-apk.sh:265` | 1.5–2 days | Python tests for API response/endpoints: `.venv-dev/bin/python -m pytest tests/test_api_auth.py tests/test_mqtt_auth.py -q`; `deploy/build-apk.sh --dry-run` with updated eas/env passes required-key check; on-device checklist: patient login connects with returned creds, sees only own stream + own ping latency; doctor sees only linked patients from roster; admin live view per decision; second patient account isolated; anonymous laptop flow (`MQTT_AUTH_SECRET` unset) still works; logout disconnects. |
| 4 | **C storage + API + UI** — `garmin_keys` migration in `api/db.py`/`postgres/init/01_schema.sql`, PUT/GET/DELETE endpoints, Fernet encryption helper, `apiAuth.js` calls, DeviceScreen Garmin card | 1–1.5 days | `.venv-dev/bin/python -m pytest tests/test_api_garmin.py -q` (DB-backed self-skips; with local Postgres asserts encrypted bytes ≠ plaintext, key never in GET response, 403 for doctor/patient cross-checks, 422 validation, 503 when key unset); app builds; manual UI: save status shows last4 only, delete clears, status reflects `last_fetch_status`. |
| 5 | **C nightly job + scheduler + publish** — `garmin/patient_job.py`, per-patient dirs + `.gitignore`, device convention `garmin-<uuid>`, one-shot publisher invocation, failure-status handling, cron/systemd doc/runbook | 1–1.5 days | `.venv-dev/bin/python -m pytest tests/test_garmin_patient_job.py tests/test_fetch_personal_api.py tests/test_garmin_adapter.py -q` (stubbed transport, no network; status transitions ok/no_data/auth_failed/rate_limited/adapter_refused; per-patient isolation; no key in logs or output); manual server dry-run with one owner key: fixture/CSV under `data/garmin/patients/<uuid>/`, session/readings attributable to that patient, no real fixture committed (`git status` clean of data/garmin). |
| 6 | **Docs + verification pass** — runbooks/onboarding, topic map docs, `.env.example`s, A launcher contract note, D pre-launch checklist link | 0.5–1 day | `git grep -n "sleep/#\|qos/ping\|sleep/recommendation\|EXPO_PUBLIC_MQTT_USER"` finds only intentional historical/design references; docs grep for `sm` shared credential gone from current-state runbooks; full `.venv-dev/bin/python -m pytest tests/ benchmark/tests/ ai/tests/ -q`; `ruff check api ingest publisher tests garmin`; `docker compose -f docker-compose.aws.yml --env-file .env.development config --quiet`; repo `graphify update .`; on-device two-account isolation checklist green. |

CI parity commands (from `.github/workflows/ci.yml` pattern in the Garmin
design note): `python -m pytest -q`, `ruff check api ingest publisher tests`
(+ `garmin`), `docker compose … config --quiet`.

## Open questions (owner) — resolved

All ten items were approved by the owner on 2026-12-23 ("approve all
recommendations"); none remains open. The resolution and where it landed:

| # | Question | Resolution (2026-12-23) | Landed at |
|---|---|---|---|
| 1 | Locked-file amendments (`mosquitto.conf` `acl_file`, `benchmark/README.md` + `run_soak.py` topic filters) | **Approved.** `acl_file /mosquitto/config/acl` added; soak harness subscribes/queries namespaced topics; one-sentence README wording amendment (no methodology/dataset/QoS/broker change) | `mosquitto/mosquitto.conf:25-26`, `benchmark/run_soak.py:13,57-76,446,465-520`, `benchmark/README.md:61` |
| 2 | MQTT credential storage model: Option A (HMAC) vs Option B (`users.mqtt_password`) | **Option A** — HMAC-SHA256 derivation from `MQTT_AUTH_SECRET`; no DB password column; coarse revocation accepted | `api/mqtt_auth.py`, `tests/test_mqtt_auth.py` |
| 3 | Admin MQTT scope: read-only wildcard vs API-only | **Read-only wildcard** grant `patient/+/sleep/#`, `patient/+/session/#`, `patient/+/recommendation`; admin API endpoints unchanged; no ping write | `api/mqtt_auth.py:176-185`, `app/context/SleepContext.js:20-24` |
| 4 | Doctor/admin latency readout | **Latency probe patient-only**; doctor/admin ACLs have no `qos/ping` write, Network latency shows `—` | `api/mqtt_auth.py:163-174`, `app/context/SleepContext.js:525-551` |
| 5 | Local dev isolation | **Anonymous native broker stays** the laptop path; ACL isolation verified on the locked stack only; `MQTT_AUTH_SECRET` unset = anonymous fallback | `api/config.py:41-43`, `docs/RUN_TERMINAL.md`, `docs/NFR_EVIDENCE.md` §5 |
| 6 | Garmin job host | **Host cron/systemd timer** on the EC2/pilot box with repo checkout + `.venv-dev` (api + publisher requirements: psycopg2, cryptography, paho-mqtt, pandas, numpy, python-dotenv); `garmin/` stays out of the shared image | `garmin/patient_job.py:1-11`, `docs/DEMO_SETUP.md` §6.2 |
| 7 | Garmin key expiry metadata | **Optional `expires_on`** stored and displayed; advisory only — HTTP 401/403 drives `invalid` | `api/main.py:183-185,560-608`, `app/screens/DeviceScreen.js:456-461` |
| 8 | Garmin post-night AI | **AI stays manual** for the pilot; the nightly job does not trigger `ai.recommend` | `garmin/patient_job.py:272-367` |
| 9 | Garmin device id convention | **`garmin-<full patient UUID>`** (collision-free, unlike seeded prefixes) | `garmin/patient_job.py:103-105` |
| 10 | Watch launcher integration | **Confirmed** — `watch-up.sh` relies on publisher credential derivation from `PATIENT_ID` + `MQTT_AUTH_SECRET`; watch entries use account UUIDs for `PATIENT_ID` | `deploy/watches.conf`, `deploy/watch-up.sh:217-238`, `publisher/publisher.py:68-81` |

The pre-build question list is preserved in the history of this file; the
sections below keep the original design/acceptance text for reference.

## Invariants (what this design must NOT change)

- Locked decisions untouched: `publisher/tier_rules.py` thresholds and
  `TIER_QOS` (Critical→2 / Important→1 / Normal→0 / Background→0);
  `benchmark/README.md` methodology (only the explicitly approved
  wording/harness topic amendment in open question 1); locked broker config
  except the explicitly approved `acl_file` directive; local native
  anonymous broker (`docs/RUN_TERMINAL.md`) remains the dev path.
- Evaluation corpus stays `data/sleep_data_realistic.csv` (labels +
  distribution); no tier-rule recalibration; Garmin replay remains
  recorded/batch (`event=unlabeled`), never live wearable monitoring, no
  apnea-validation claim for Garmin; benchmark claims stay on the synthetic
  single-stream corpus.
- Privacy: no real Garmin fixture/raw data/API key committed, baked into
  the public Docker image, or logged; `garmin/` and fetch dependencies stay
  out of the shared image; per-patient Garmin data lives in gitignored
  local dirs; patient API keys encrypted at rest and never returned.
- MQTT isolation guarantee: a patient credential can read/write only its
  own `patient/<own-uuid>/...` namespace (write limited to own
  `sleep/#`, `session/#`, `qos/ping`); doctor credentials only linked
  patients' `sleep/#`, `session/#`, `recommendation`; service accounts
  only their needed topics; `mosquitto/passwd` and `mosquitto/acl` remain
  server-local generated files, never committed.
- No physical ESP32/embedded/firmware work and no live vendor streaming
  API: the sensor remains simulated (`data/generate_data.py` +
  `publisher/publisher.py`), and the Garmin Personal API is used only as
  the approved batch/replay source (per-patient keys, nightly pull, no
  live-wearable claim); ingest DB schema
  (sessions/readings/alerts/session_stats) and payload contract fields
  stay unchanged (namespaced topics + `garmin_keys` table are additive).
- Existing API auth rules stay: bcrypt passwords, 12 h HS256 JWT,
  password_hash never returned; login/register 401/409/422 semantics;
  patient-only/doctor-only gates; `SEED_DEMO_USERS` seeding untouched.
- Deferred scope stays deferred: D (TLS/RDS/backups/monitoring), dynamic
  per-device credentials / API WebSocket gateway, any live-wearable claim.
