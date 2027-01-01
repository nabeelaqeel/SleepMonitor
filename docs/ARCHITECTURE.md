# Architecture

> **Path convention:** app source paths in this document are relative to `app/`
> (the Expo project root). Repository-level paths are written in full.

## App Bootstrapping

`index.js` calls `registerRootComponent(App)` which mounts `App.js` as the root.

On mount, `App` runs an async `useEffect` that calls `getStoredUser()` (reads `AsyncStorage`) and `getStoredMqttCredentials()` (SecureStore). During this check a splash screen is shown. Once resolved, the tree renders into one of four mutually exclusive branches:

```
App
 ├── [loading]  → Splash (MaterialCommunityIcons "sleep" + ActivityIndicator)
 ├── [!user]    → SafeAreaProvider > LoginScreen
 ├── [doctor]   → SafeAreaProvider > SleepProvider > DoctorNavigator
 ├── [admin]    → SafeAreaProvider > SleepProvider > AdminNavigator
 └── [patient]  → SafeAreaProvider > SleepProvider > PatientNavigator
```

`SleepProvider` wraps only the post-login trees (`app/App.js:169-212`), receives
`role`, `patientId` (patient only) and `mqttCredentials`, establishes the MQTT
connection on mount and tears it down on unmount. Mounting it before login was
removed: the pre-login provider would have run in unscoped mode and carried
another patient's data across the login boundary (`app/App.js:169-172`).

---

## State Management

All live sensor data is held in `SleepContext` (`app/context/SleepContext.js`). No external state library is used.

### State shape

```js
currentData: {
  tier:        string,   // 'Critical' | 'Important' | 'Normal' | 'Background'
  spo2:        number,   // SpO2 percentage
  heartRate:   number,   // BPM
  hrv:         number,   // RMSSD in ms
  motion:      number,   // limb movement index
  timestamp:   string,   // e.g. '02:14 AM'
  lastUpdated: string,   // 'Just now' | 'Last synced' | 'Waiting...'
  reason:      string,   // classifier explanation
}

sessionStats: {
  critical: number, important: number,
  normal: number, background: number, total: number
}

daySummary: {                     // patient only — GET /readings/day snapshot
  dateKey: string|null,           // device-local YYYY-MM-DD
  window: { from: string|null, to: string|null },   // UTC ISO-8601 instants
  stats: { critical, important, normal, background, total },
  vitals: { spo2: {min, avg, max}, heartRate: {...}, hrv: {...} },  // nulls when empty
  sessions: [{ sessionId, startedAt, endedAt, readings }],
  readings: [{ seq, sessionId, ts, publishedAt, tier, spo2, heartRate, hrv, motion }],  // capped at 2000
  truncated: boolean,
  totalReadings: number,
  lastSyncedAt: number|null,
}

spo2History:  number[]   // rolling last-10 SpO2 values (initialised to [97×10])

eventLog: Array<{
  id: string, tier: string, time: string,
  spo2: number, hr: number,
  duration: string,  // always '—' in Phase 1
  topic: string, reason: string
}>                        // newest-first, capped at 50 entries

networkStats: {
  connected: boolean,
  critical:   { count: number, delivery: number|null },
  important:  { count: number, delivery: number|null },
  normal:     { count: number, delivery: number|null },
  background: { count: number, delivery: number|null },
}

latencyStats: {
  0: { ms: number|null, samples: number },   // estimated latency (RTT/2), per QoS
  1: { ms: number|null, samples: number },
  2: { ms: number|null, samples: number },
}

patientSnapshots: {              // keyed by payload patientId (doctor roster)
  [patientId]: { tier, spo2, heartRate, topic, timestamp, lastSeen }
}
```

### Update flow (per MQTT message)

```
onMessage(topic, data)
  0. parsed = parseTopic(topic)         — null/unknown namespace → dropped
  1. kind === 'qos' (pong only, own namespace, matching pingId) → RTT/2 → median → latencyStats; return
  2. kind === 'session' or 'recommendation' → handled separately (recommendations keyed by payload patientId); return
  3. sleep/background with no seq is stats-only — skips the vital updates
  4. role/topic scoping: patient accepts only its own topic patient + payload patientId match
  5. setPatientStates[patientId]         — currentData, spo2History, sleepTimeline, eventLog (Critical/Important only), lastPublishedAt from data.publishedAt
  6. setSessionStats(data.stats)         — if present
  7. recordDelivery(...)                 — distinct seq per session; delivery from data.stats delta
  8. day summary (patient only, own measured readings with seq): local-date change →
     reset + refetch, else applyLiveReading when received ≥ the in-flight fetch issue time
  9. update patientSnapshots / deviceSnapshots (roster LIVE overlay)
```

`parseTopic(topic)` (`app/context/SleepContext.js:33-62`) accepts
`patient/<uuid>/sleep/<tier>`, `patient/<uuid>/session/start|end`,
`patient/<uuid>/qos/ping|pong` and `patient/<uuid>/recommendation` only.
`sessionStats` is authoritative from the publisher (embedded in every payload) — the app never counts messages itself. `networkStats[tier].count` is the number of **distinct** `seq` values received since the app joined the session, and `delivery` is `count / (stats[tier] - baseline)` expressed as a percentage, where `baseline` is `stats[tier] - 1` at the first message for that tier. Recording the baseline at join means a late-joining app still reads near 100%, and resetting on `sessionId` change keeps the window aligned to one session.

### Persisted latest-session seed (patient only)

Patient mode has a second, non-live data source: the last persisted session
from Postgres via `GET /readings/latest` (`api/main.py:602-616`,
`api/db.py:1499-1594`). `SleepProvider` calls `refreshLatestReading()` on mount
when `activeRole === 'patient'` (`app/context/SleepContext.js:708-711`), and
`HomeScreen` calls it on every focus (`app/screens/HomeScreen.js:49-53`); the
function is exposed through context (`app/context/SleepContext.js:820`).

- `fetchLatestReadings()` (`app/auth/apiAuth.js:419-421`) → body `{session}`;
  `null`/request failure is a no-op (`try/catch` keeps live-only behaviour).
  A per-provider in-flight ref (`latestReadingInFlightRef`,
  `app/context/SleepContext.js:264,295-320`) drops overlapping calls, and the
  account/role is re-checked after the await (`:305`).
- `buildPersistedPatientState(account, session)`
  (`app/context/SleepContext.js:122-191`) maps the snapshot into the same
  per-patient shape as live MQTT state: `patientId`/`deviceId`/`sessionId`,
  `currentData` from `session.latest` with `lastUpdated: 'Last synced'`,
  `sessionStats` from `session.stats`, last-10 `spo2History`, last-120
  `sleepTimeline` entries, and Critical/Important `eventLog` entries (newest
  first, cap 50, id `persisted-<sessionId>-<seq>`). See
  `docs/DATA_MODEL.md` for the full field mapping.
- **`lastPublishedAt` guard:** live MQTT messages record
  `data.publishedAt` as `lastPublishedAt` (`app/context/SleepContext.js:506`);
  the seed carries `session.latest.publishedAt` (`:158`). `setPatientStates`
  replaces the patient entry only when the stored `lastPublishedAt` is null or
  the fetched snapshot is present and `>=` it (`:309-316`) — a newer live MQTT
  session is never overwritten by an older persisted snapshot, while a later
  session or the same session with newer data still seeds.
- Only patient state is seeded. Doctor/admin mode, `deviceSnapshots`,
  `patientSnapshots`, delivery accounting (`networkStats`) and latency stay
  live-only; a device-scoped roster is untouched. `state.patientId` gates
  live data on the own-account UUID, so the snapshot's `sessionId` cannot
  cross patients.
- Because the seed writes the same `patientStates[account]` entry, **Alerts**
  (`eventLog`, `sessionStats`) renders the last batch night immediately on
  reopen — before any MQTT message arrives. **Report** is day-scoped and reads
  `daySummary` (`GET /readings/day`), not this session seed
  (`app/screens/ReportScreen.js:17`; "Day-scoped summary" below).
- The persisted snapshot's `stats` count persisted `readings` only (background
  stats messages are not stored), so `sessionStats.total` after a seed can be
  lower than the publisher's live `stats.total`; the live message overwrites it
  on arrival (`docs/DATA_MODEL.md`).

### Day-scoped summary (patient only)

The patient screens show a **day** view backed by persisted `readings` through
`GET /readings/day` (`docs/AUTH_API.md`), independent of the live session's
lifetime. `SleepProvider` keeps it in `daySummary` and exports
`refreshDaySummary()` (`app/context/SleepContext.js:251,821-822`); non-patient
roles receive `INITIAL_DAY_SUMMARY` (`app/context/daySummary.js:3-17`). The
pure helpers live in `app/context/daySummary.js`: `DAY_READINGS_LIMIT = 2000`
(`:1`), `localDayWindow` (`:24-33`), `mergeDaySnapshot` (`:40-67`) and
`applyLiveReading` (`:80-123`); `fetchDaySummary(fromIso, toIso)`
(`app/auth/apiAuth.js:424-429`) calls the endpoint.

- **Window:** `localDayWindow(now)` builds device-local midnight →
  `now` and sends both as UTC ISO instants; `dateKey` comes from local
  `getFullYear/getMonth/getDate` (never the UTC date). The API's half-open
  `[from, to)` window is echoed back as `window`.
- **Refresh cadence:** `refreshDaySummary()` runs on patient provider mount,
  on `AppState` `active`, on Home/Report focus and on a
  `DAY_REFRESH_MS = 10000` interval that only fires while
  `AppState.currentState === 'active'` (`app/context/SleepContext.js:21,713-729`).
  `dayInFlightRef` drops overlapping calls (`:265,324-345`); a successful
  response is merged by `mergeDaySnapshot`, which replaces every server field
  wholesale (previous counters are ignored).
- **Live increments:** own-patient measured readings (seq-bearing only,
  `ownPatientId && !isStatsOnly`, `app/context/SleepContext.js:582-592`) bump
  `daySummary` locally via `applyLiveReading` so the screen moves between
  fetches — but only when received at/after the in-flight fetch was issued
  (`dayIssuedAtRef`, set before awaiting at `:333`). Stats-only background
  messages carry no `seq` and never count.
- **Midnight reset:** a local-date change observed on a message resets
  `daySummary` to `INITIAL_DAY_SUMMARY` and refetches (`:584-588`); a refresh
  whose date key no longer matches the ref is discarded (`:339`).
- **API failure:** a rejected/401 fetch is caught and keeps the last known
  summary; live increments continue (`:341-343`).
- **Unchanged:** live MQTT cards (`currentData`, `spo2History`), the
  latest-session seed (`refreshLatestReading`) and session-scoped delivery
  accounting (`networkStats`, `networkStatsBySession`, `recordDelivery`) stay
  session-scoped — delivery % is only meaningful against one session's `seq`
  baseline and is the benchmark's evidence, so it is not folded into the day
  view.

### Estimated latency (RTT/2)

`mqttService.connectMQTT` exposes `publish()`, which the context uses to emit a `patient/<own-uuid>/qos/ping` every second (cycling QoS 2 → 1 → 0; patient accounts only, `app/context/SleepContext.js:525-551`). `publisher/echo.py`, running beside the broker, replies on `patient/<uuid>/qos/pong` (`publisher/echo.py:57-69,120`); the context accepts a pong only in its own namespace and matching a pending `pingId`, times the round trip with the **monotonic** `performance.now()` clock and stores `RTT / 2` per QoS. Both timestamps originate on the phone, so phone↔laptop clock skew cancels.

- The per-QoS window holds up to 21 samples; samples older than 15 s are dropped, and the displayed value is the **window median** (rounded to 2 dp, so sub-millisecond values are shown).
- If the window is empty (echo responder stopped), the readout is `—`.
- Doctor/admin accounts have read-only broker ACLs (no `qos/ping` write), so their Network latency readout stays `—`; a `qos/pong` from another namespace is ignored.
- These numbers are an **on-device indicator only**; the authoritative latency measurements come from the single-clock benchmark.

### useSleep() hook

```js
export function useSleep() {
  return useContext(SleepContext);
}
```

Every context consumer re-renders on every MQTT message. At the demo scale (two concurrent patient streams — synthetic + Garmin replay) this is acceptable.

---

## MQTT Connection

**File:** `app/services/mqttService.js` (Paho WebSocket client, port 9001)

| Aspect | Behaviour |
|---|---|
| Credentials | Per-account derived `{username, password}` passed by `SleepProvider` (`connectMQTT(onMessage, onStatus, {username, password, topics})`). On the locked stack they come from the login/register/Google response (`mqtt` block) or `GET /auth/mqtt-credentials` and are stored in SecureStore (`mqtt_credentials`); on the anonymous local broker `mqtt` is `null` and the connection carries no credentials. No `EXPO_PUBLIC_MQTT_*` values exist |
| Client ID | Random per install, persisted in `AsyncStorage` (`mqtt_client_id`) so the session is stable across restarts and two installs don't collide |
| Session | `cleanSession: false` (explicit) — with Mosquitto `persistence true`, QoS 1/2 messages queued while the app is offline are delivered on reconnect |
| Subscribe | Role-scoped topic list at QoS 2 (`mqttService.js:124-155`): patient `patient/<own-uuid>/#`; doctor one `patient/<linked-id>/#` per linked roster patient (`fetchPatients`, refreshed on connect/roster change); admin the read grants `patient/+/sleep/#`, `patient/+/session/#`, `patient/+/recommendation` (`SleepContext.js:20-24,499-519`). `setTopics` diffs the desired set for roster changes |
| Publish | `publish(topic, payload, qos)` — used for patient latency probes on `patient/<own-uuid>/qos/ping`; no-op when disconnected |
| Reconnect | `onConnectionLost` sets `connected = false` and retries with exponential backoff (1 s → 10 s cap), then re-subscribes the desired topic set |

> **Note:** the broker host comes from `EXPO_PUBLIC_BROKER_IP` / `EXPO_PUBLIC_MQTT_URL` in `app/.env.development` (template: `app/.env.example`). Expo inlines it at bundle time, so restart Metro after changing it. Only one app instance per browser profile should run, since browser tabs share the persisted client ID.

### Data flow additions (pilot hardening)

| Piece | Role |
|---|---|
| Watch launcher (`deploy/watches.conf`, `deploy/watch-up.sh`, `deploy/watch-down.sh`) | One config line per simulated watch (`device_id \| patient_id \| csv_path \| loop \| interval`) starts one detached `sleep-pub-<device>` container on the compose stack with `PATIENT_ID` = the patient's account UUID. A non-baked CSV (Garmin night) is host-local and bind-mounted read-only at `/data/watch.csv` (`deploy/watch-up.sh:171-193,217-238`). The publisher derives the patient credential from `PATIENT_ID` + `MQTT_AUTH_SECRET` — no credential editing per watch |
| Garmin pull (`garmin/patient_job.py`, host cron) | Three CLI modes select `garmin_keys` rows. `--queued` (host cron every minute, `flock`) selects `status='active' AND last_fetch_status='queued'` (`garmin/patient_job.py:225-237,501-508,605-606`) — the flag `PUT /garmin/key` sets on save/re-save (`api/db.py:1164-1199`) — so a new key fetches the current night within ~1 min (if Garmin has no night yet it records `no_data`; a morning `--all` retry picks it up). `--all` (host cron at 07:17, 09:17 and 12:17 `Asia/Kuala_Lumpur`, converted to server-local hours, `flock`) is date-idempotent: `list_due_keys(night)` selects `status='active' AND (last_fetch_night IS DISTINCT FROM <night> OR last_fetch_status IS DISTINCT FROM 'ok')` (`:70-71,207-223,493-500,607-608`), so retries skip rows already `ok` for the date and retry `no_data`/failures/other nights; no due rows prints `no due garmin_keys rows for <night> — nothing to do` and exits 0 (`:613-618`). `--patient-id` selects one row regardless of status (`:599-604`). For each row: decrypt the patient's Personal API key → fetch raw (gitignored `data/garmin/raw/<uuid>/<night>/`) → adapt to fixture/CSV (`data/garmin/patients/<uuid>/<night>.json\|.csv`, `event=unlabeled`) → upsert device `garmin-<full-uuid>` → run the unchanged publisher **once** as `p-<uuid>` (`LOOP_CSV=false`) → the night's readings flow through `patient/<uuid>/sleep/<tier>` into the same ingest/app path; outcome recorded in `garmin_keys.last_fetch_*` (`queued \| ok \| no_data \| auth_failed \| rate_limited \| adapter_refused:<Class> \| publish_failed`; `garmin/patient_job.py:135-150,270-286,289-443`) |
| Garmin Connect method (`app/screens/DeviceScreen.js:649-784`, inside the **Add a connection** card `:621-871`) | Patient saves/deletes their own key via `PUT /garmin/key` / `DELETE /garmin/key` (`app/auth/apiAuth.js:487-510`); `PUT /garmin/key` sets `last_fetch_status='queued'` (`api/db.py:1164-1199`), auto-binds the caller's `garmin-<patient_uuid>` device row and attaches the `garmin_connect` watch source (`api/main.py:617-646`). The server encrypts it with Fernet (`GARMIN_KEY_ENC_KEY`) and the form only ever receives `key_last4` + fetch status; `queued` renders as **Fetch queued** (`DeviceScreen.js:52-86`). The consolidated **Add a connection** card renders once `GET /devices` has loaded (`showAddCard`, `DeviceScreen.js:444`) and lists only source kinds not yet attached — a method row disappears once bound and returns after its source Remove |
| Connect IQ pairing + watch/source model | Watch `POST /ciq/pair/request` (unauthenticated) → `{code, expiresInSeconds}`; app `POST /ciq/pair/confirm` (patient JWT, `confirmCiqPairing`, `apiAuth.js:447-457`) → atomic `devices` row (`ciq-<uuid4>`, display `Connect IQ`) + `connect_iq` source on the patient's watch; watch polls `POST /ciq/pair/claim` (202 pending / 200 claimed token+deviceId+endpoints once) and stores `ciq_token`/`ciq_device_id`/`ciq_endpoint`/`ciq_session_endpoint` in `Application.Storage` (`connectiq/collector/source/CollectorView.mc:27-40,688-899`; numeric mode enum + `.equals` string comparisons — Monkey C `==` on Strings is reference equality, fixed on-device in `25cd35f`). Rows/sessions then authenticate with the device token (`smon_ciq_v1_…`, body `token` or Bearer; `api/ciq.py:227-244`); legacy patient-JWT `.SET` provisioning remains transitional. `GET /devices` returns flat `devices` + additive `watches` (`api/main.py:532-542`, `api/db.py:761-814`); `GET /patients` adds per-patient `watches` (`api/db.py:1325-1348,1386`); `DELETE /devices/{id}` revokes CIQ tokens and prunes an emptied watch (`api/db.py:860-888`). Additive `watches`/`watch_sources` schema (`kind ∈ garmin_connect, connect_iq, demo_band` via named `watch_sources_kind_check` + idempotent widening migration, `api/db.py:157-198`) + three-pass idempotent legacy backfill (`POST /devices/bind` attaches `demo_band`, `api/main.py:528`); `devices` is still the flat attribution map and `ingest/` is unchanged (`docs/DATABASE.md`, `docs/design/devices-page-cleanup.md`) |

### Connect IQ pairing path and watch/source model

```
Watch (CollectorView.mc)              API (api/ciq.py)                 SleepMonitor app
  │ POST /ciq/pair/request ──────────▶ mint 8-char code, reserve ciq-<uuid4>,
  │◀─ 200 {code, expiresInSeconds}     store SHA-256(code), TTL 10 min
  │ show code, poll every 5 s ───────▶ 202 pending
  │                                    │◀─ POST /ciq/pair/confirm ───── patient JWT
  │                                    │   atomic: devices row + connect_iq
  │                                    │   source on watch (+ watch if none)
  │ POST /ciq/pair/claim ─────────────▶ 200 {deviceId, token, endpoint,
  │◀─ claimed once (single-use)        │      sessionEndpoint}
  │ persist ciq_* Storage; collect ──▶ POST /ciq/reading|session with device token
```

- The watch never speaks MQTT; the watch→phone→HTTPS leg is **outside the
  MQTT QoS evaluation** and remains a **live vitals relay** (`event =
  unlabeled`, no live apnea claim, no QoS guarantee on the watch leg); the
  recorded-night dual-stream replay remains the demo backbone/fallback
  (`docs/design/ciq-venu3-live-source.md`). Pairing changes only how the
  watch obtains credentials.
- A watch is one `watches` row with `garmin_connect` / `connect_iq` /
  `demo_band` sources; `devices` keeps its shape and the ingest worker
  resolves attribution from it unchanged. `PUT /garmin/key` attaches the
  `garmin_connect` source to the oldest watch lacking one (creating a watch
  if none); `POST /devices/bind` attaches `demo_band` the same way
  (`api/main.py:528`); the startup backfill attaches remaining `garmin-%`
  (`garmin_connect`), `venu3-ciq-001` (`connect_iq`) and every other
  un-sourced device row (`demo_band`) idempotently (`api/db.py:672-722`), so
  every bound device belongs to a watch and “Other devices” is only a
  fallback for old-API/unmapped rows. Doctor detail renders one chip per
  watch from `watches`, falling back to flat `devices`
  (`PatientDetailScreen.js:136-141`); roster live mapping still reads flat
  `patient.devices` (`rosterLive.js:11-32`).
- No token expiry/rotation UI: removing the source in the app
  (`DELETE /devices/{device_id}`) revokes the token; the collector's upload
  `401` path clears its `ciq_*` Storage and re-enters pairing (`PAIRREVOKE`,
  `CollectorView.mc:745-752`). Legacy `.SET` properties are per-key fallbacks
  used only when the matching `ciq_*` Storage key is empty
  (`CollectorView.mc:590-612`). The collector boots to COLLECTING only when
  token, device id **and endpoint** are all non-empty (`sessionEndpoint`
  optional); any missing piece starts pairing (`CollectorView.mc:105-119`).
  On-device A4 passed 2026-12-31 (design note §10).

---

## Authentication

**Files:** `app/auth/apiAuth.js` (app side) · `api/` (FastAPI service, runs on the host venv) · Postgres `users` table

Real HTTP login backed by the database (replaced the former client-side `mockAuth.js`):

1. `LoginScreen` awaits `login(email, password)` from `apiAuth.js`.
2. That POSTs `{email, password}` to `${EXPO_PUBLIC_API_URL}/auth/login` — set in `app/.env.development` with the same Metro inlining rules as `EXPO_PUBLIC_BROKER_IP` (restart Metro after changing it). The API binds `0.0.0.0:8000`, so devices reach it over the LAN: `.venv-dev/bin/uvicorn api.main:app --host 0.0.0.0 --port 8000`.
3. The FastAPI service (`api/main.py`) bcrypt-verifies against `users.password_hash` and issues a 12-hour HS256 JWT. The hash never leaves the server; unknown email and wrong password return the same 401 message (no user enumeration).
4. The response also carries `mqtt: {username, password}` — that account's derived broker credential when `MQTT_AUTH_SECRET` is set, `null` on the anonymous local dev stack (`api/main.py:213-228`). The app stores the user in AsyncStorage (`current_user`), the JWT in `expo-secure-store` (iOS Keychain / Android Keystore; AsyncStorage fallback on web, where SecureStore has no build) under `auth_token`, and the MQTT credential JSON under `mqtt_credentials`; `logout()` clears all three. Restoring a session also requires the stored JWT to be present and unexpired — stale pairs are wiped; `App.js` then refreshes the credential best-effort via `GET /auth/mqtt-credentials` (`app/App.js:101-119`).

| Function | Behaviour |
|---|---|
| `login(email, password)` | `POST /auth/login`. Resolves with the DB user `{id, email, name, role}`, `null` on 401, throws on network/server errors so the screen can show a distinct message. Stores the JWT + returned `mqtt` credential |
| `storeUser(user)` | `AsyncStorage.setItem('current_user', JSON.stringify(user))` |
| `getStoredUser()` | Checks AsyncStorage + the stored JWT's `exp` — the session is restored only when the token exists and is unexpired; anything stale clears both (Force re-login) |
| `storeMqttCredentials(creds)` / `getStoredMqttCredentials()` | Persist/read the per-account MQTT credential in SecureStore (AsyncStorage fallback on web); `null`/invalid clears it (`apiAuth.js:32-54`) |
| `fetchMqttCredentials()` | `GET /auth/mqtt-credentials` — refreshes the caller's credential after restore/secret rotation and updates storage (`apiAuth.js:388-397`) |
| `fetchDevices()` / `bindDevice(deviceId, displayName?)` / `deleteDevice(deviceId)` | Patient device registry endpoints (`apiAuth.js:413-445`): `GET /devices` → `{devices, watches}` (`watches` normalizes to `[]` against an older API), `POST /devices/bind` (flat legacy row, no watch source), `DELETE /devices/{id}` (deleting the caller's Garmin device also clears the key; deleting a CIQ device revokes its token), used by the My Device screen |
| `confirmCiqPairing(code, displayName?)` | `POST /ciq/pair/confirm` (`apiAuth.js:447-457`) — patient confirms the code shown on a Connect IQ watch; returns `{watch, deviceId}`; 404/409/410/429 details surface verbatim in the DeviceScreen error banner |
| `fetchLatestReadings()` | `GET /readings/latest` (`apiAuth.js:419-421`) — patient's newest persisted session snapshot (`{session}` or `{session: null}`); used by `SleepContext.refreshLatestReading()` on patient provider mount / Home focus (`SleepContext.js:295-320,708-711`; `HomeScreen.js:49-53`) |
| `saveGarminKey(apiKey, expiresOn?)` / `fetchGarminStatus()` / `deleteGarminKey()` | Patient Garmin Personal API key endpoints (`apiAuth.js:487-510`), used by the My Device screen |
| `logout()` | `AsyncStorage.multiRemove(['current_user', 'auth_token'])` + clears the stored MQTT credential (`apiAuth.js:56-60,153-155`) |

### Seeded credentials (bcrypt hashes stored in the database)

| Email | Password | Role | user_id |
|---|---|---|---|
| `doctor@sleep.com` | `1234` | doctor | `00000000-0000-0000-0000-000000000001` |
| `patient@sleep.com` | `1234` | patient | `00000000-0000-0000-0000-000000000002` |
| `admin@sleep.com` | `1234` | admin | `00000000-0000-0000-0000-000000000003` |
| `patient2@sleep.com` | `1234` | patient | `00000000-0000-0000-0000-000000000004` |

`patient2@sleep.com` (`Patient Two`) is the seeded Garmin replay patient —
no physical profile (detail screen shows `—`), seeded unlinked (appears in
the doctor roster only after `POST /auth/link-doctor`).

Hashes are seeded idempotently at API startup (`api/db.ensure_setup`) — only when a row's `password_hash` is still empty — so the API must start at least once before anyone can log in, and the broker credentials for the four seeded accounts are derived at login / broker-sync time (`api/mqtt_auth.py`; `docs/MQTT_SETUP.md` §6.1).

---

## Navigation

### PatientNavigator (inline in `App.js`)

Bottom tab navigator (`@react-navigation/bottom-tabs`). Each tab is a flat screen — no nested stack.

| Tab | Screen | Icon |
|---|---|---|
| Home | `HomeScreen` | `home` |
| Device | `DeviceScreen` | `watch-variant` |
| Alerts | `AlertsScreen` | `bell-alert` |
| Report | `ReportScreen` | `chart-bar` |
| Profile | `ProfileScreen` | `account-circle` (`App.js:67-88`) |

Logout button injected via `screenOptions.headerRight` — visible on all tabs; the Profile tab also offers logout/profile rename.

### DoctorNavigator (`app/navigation/DoctorNavigator.js`)

Bottom tab navigator with mirroring structure (`app/navigation/DoctorNavigator.js`):

| Tab | Content |
|---|---|
| Patients | Native stack (`@react-navigation/native-stack`): `PatientList` (title "Doctor Dashboard") → `PatientDetail` (title: `patient.name`) |
| Alerts | `DoctorAlertsScreen` — the live session's event log |
| Profile | `ProfileScreen` (rename, logout) |

The tab navigator sets `headerShown: false`: the Patients stack renders its own headers (logout button on the roster), and the Alerts screen renders its own in-screen header.

`AdminNavigator` (`app/navigation/AdminNavigator.js`) mounts the admin role:
`System` stack (`SystemStack` → `NetworkScreen`, live broker/pipeline view),
`Users` (`AdminUsersScreen`), and `Profile`.

`AdminUsersScreen` (`app/screens/admin/AdminUsersScreen.js`) lists every
account with a per-row delete button (`trash-can-outline`) that opens a
**Delete user** confirmation modal ("Remove <email>? This permanently deletes
the account and all its data.", Cancel / red Delete) calling
`DELETE /admin/users/{id}` (`submitDelete`, `:214-229`; modal `:486-540`;
`deleteAdminUser`, `app/auth/apiAuth.js:528-534`). The button is hidden on the
admin's own row (`item.id !== currentUserId`, `:259-268`, matched from the
stored user via `getStoredUser`, `:123-134`), mirroring the API's 400
self-delete refusal; success shows `Removed <email>` and reloads the list,
failures render in-modal.

`PatientListScreen` calls `navigation.navigate('PatientDetail', { patient: item })` — the full patient object is passed as a route param.

Both navigators have their own `NavigationContainer` and mount exclusively (never simultaneously), so there is no nested container issue.

---

## Screens

### HomeScreen
- **Reads:** `currentData`, `spo2History`, `aiRecommendation`, `networkStats`, `daySummary`, and `refreshLatestReading` / `refreshDaySummary` (`app/screens/HomeScreen.js:44-54`)
- **Focus refresh:** `useFocusEffect` calls `refreshLatestReading()` and `refreshDaySummary()` on every Home focus (`app/screens/HomeScreen.js:49-53`), so reopening the app (or returning to Home) seeds the last persisted session from Postgres and re-reads the day window.
- **Key UI:** Tier status card, **Today** day strip (day total + tier chips via `tierShortLabel`, SpO2/HR/HRV `min / avg / max` with units from `DAY_TEXT`; `No readings yet today` and `—` — never a `0` — when the day is empty, `app/screens/HomeScreen.js:127-168`), vitals grid (4× VitalCard), SpO2 sparkline (inline `SparkLine` component), critical alert box (conditional), MQTT topic footer. The "no data" placeholder tests `currentData.lastUpdated === 'Waiting...'` (`HomeScreen.js:53`), so a persisted seed (`lastUpdated: 'Last synced'`) renders the last night's vitals/tier instead of the placeholder; a newer live MQTT reading replaces it.
- **Colour logic:** SpO2 < 90 → red; < 95 → amber; else green. HR outside 40–100 → red. HRV < 20 → amber.

### AlertsScreen (patient)
- **Reads:** `eventLog`, `sessionStats` (same seeded state as live — after reopening without a replay running, it shows the last batch night's persisted Critical/Important events)
- **Key UI:** Header with live counts, then the shared `EventLog` component. Empty state distinguishes "no data yet" from "no matches for filter". Only Critical and Important events appear (context filters Normal/Background at ingestion).

### ReportScreen
- **Reads:** `daySummary` (the day-scoped snapshot from `GET /readings/day`), `currentData`, `aiRecommendation`, `patientId`, `refreshDaySummary` (`app/screens/ReportScreen.js:17`); `useFocusEffect` calls `refreshDaySummary()` on every focus (`:21-25`). The session-scoped `sessionStats`/`sleepTimeline` are no longer read here — Home/Alerts still use the persisted seed.
- **Key UI:** title `EXPORT_SHEET_TEXT.session.title` (**Sleep report**) with subtitle `Today · N readings`; summary cards from `daySummary.stats`; per-tier bar rows (TierBar) and stacked proportional bar from `daySummary.stats` (`total` defaults to 1 to avoid division by zero); HR Min/Avg/Max from `daySummary.vitals.heartRate`; SpO2/HR timelines from `daySummary.readings` downsampled to ≤180 rows (`downsample`, `:311`); the Current SpO2 / HR / tier cards still come from `currentData` with the `Waiting...` placeholder rule (`:29`).
- **Export:** "Export PDF" opens `components/ReportExportSheet`; the day row (sheet key `session`, `EXPORT_SHEET_TEXT.session` copy) and the unchanged nightly pattern row each carry Share + Save. The day row is disabled on an empty day (`enabled: dayStats.total > 0`, reason `EXPORT_SHEET_TEXT.session.unavailable` — "No day data yet"; `app/screens/ReportScreen.js:148-149`; `app/config/displayText.js:172-176`). Share delegates to `exportSleepReport` / `exportPatternReport` (`expo-print` HTML → PDF → OS share sheet); Save (Android) builds the same PDF and downloads it via `services/saveToDevice` (SAF folder grant persisted in `AsyncStorage`). The day row passes `scopeLabel: 'Today'`, the local `HH:MM → HH:MM` window label and the full `daySummary` snapshot (`app/screens/ReportScreen.js:97-110`) to the single builder `buildSleepReportPdf` / `exportSleepReport` (`app/services/exportSessionReport.js:76-275`; `SLEEP_REPORT_TEXT`, `app/config/displayText.js:191-201`) with the default `measuredOnly: true`: Summary cards **Critical Events / Moderate Events / Low Priority Readings / Background** and tier distribution via `TIER_LONG_LABELS` (`displayText.js:20-25`), sessions table, QoS topic table (raw `sleep/important`, `sleep/normal` topics) followed by `sleepOnlyNote` (`:252`), the **Measured readings** table with `truncationNote` when `truncated` (`:172-184`), and the `DISCLAIMER` footer.

### NetworkScreen
- **Reads:** `networkStats`, `sessionStats`, `latencyStats`
- **Key UI:** Broker card (address resolved at build time from `EXPO_PUBLIC_BROKER_IP` via `getMqttEndpoint()` — `app/screens/admin/NetworkScreen.js:7-17`, rendered `:88`, "Not configured" fallback), per-topic delivery bars (TopicCard), QoS comparison table, "Why QoS matters" explanation panel.
- **Note:** Delivery is measured from distinct `seq` vs the publisher's `stats` delta; latency is the estimated `RTT/2` from the ping/echo probe. Both are labelled as estimates — authoritative latency figures come from the single-clock benchmark.

### DeviceScreen (patient — "My Device")

- **Reads/writes:** `GET /devices` (returns `{devices, watches}`),
  `POST /devices/bind`, `DELETE /devices/{device_id}`, `POST /ciq/pair/confirm`
  (`fetchDevices` / `bindDevice` / `deleteDevice` / `confirmCiqPairing`,
  `app/auth/apiAuth.js:413-445,447-457`; screen calls `DeviceScreen.js:180-421`),
  `GET /auth/my-doctor`, `POST /auth/link-doctor`, `DELETE /auth/my-doctor`
  (`getMyDoctor` / `linkDoctor` / `unlinkDoctor`, `apiAuth.js`; `handleLink` /
  `handleUnlinkDoctor`, `DeviceScreen.js:306-346`), plus the Garmin key
  endpoints below (`apiAuth.js:487-510`).
- **My Doctor card** (`DeviceScreen.js:482-540`): while unlinked it shows the
  pairing-code input and **Link to Doctor** button (`POST /auth/link-doctor`);
  once linked it shows the doctor's name/email, a **Linked** badge and a
  **Remove** button that calls `handleUnlinkDoctor` → `DELETE /auth/my-doctor`,
  clears the `linked_doctor` AsyncStorage cache and brings the pairing form
  back. The `useFocusEffect` read seeds from that cache and overwrites it from
  `GET /auth/my-doctor`: a successful `doctor: null` is authoritative and
  clears the cache, while request failures keep the cached doctor offline.
- **Unified watch cards:** when `watches` is non-empty the screen renders one
  card per watch titled `watch.display_name || 'My watch'` (`DeviceScreen.js:542-564`)
  with one `WatchSourceRow` per source (`DeviceScreen.js:133-178`): labels
  `Garmin Connect — nightly recorded` (optionally appending the Garmin fetch
  status), `Connect IQ — live relay` or `Demo band — simulated/replay`
  (`METHOD_META`, `:33-50`), meta `device_id`, and a **Remove** button calling
  `handleRemoveDevice` → `DELETE /devices/{device_id}`. Flat `devices` not
  referenced by any watch source render under **Other devices** with the
  legacy `DeviceRow` (`DeviceScreen.js:95-131`), as does every device when
  `watches` is empty/absent (older API) under the original **My Devices**
  card. Per-row delete errors render inline; a failed devices load renders
  "Devices unavailable" with a pull-to-refresh hint.
- **Consolidated add card:** a single **Add a connection** card
  (`DeviceScreen.js:621-871`) replaces the former three cards. Server truth
  drives it: `missing = METHODS.filter(k => !attachedKinds.has(k))`
  (`METHODS = ['garmin_connect','connect_iq','demo_band']`, `:33,431-449`);
  only missing methods appear as compact rows (label + one-line description +
  chevron). Every method row starts collapsed; tapping a row expands that
  method's existing form inline, one at a time (`expandedMethod`;
  `activeMethod = expandedMethod && missing.includes(expandedMethod) ?
  expandedMethod : ''`, `:446-449` — the only remaining method also stays
  collapsed until tapped). A bound method's row is absent until its source
  Remove. All three attached hides
  the card and shows the muted hint “All connection methods added — remove a
  source to change it” (`:615-619`). Old-API fallback (`watches` absent/empty):
  flat devices → no add card (kinds unknown); none → all three methods.
  Expanded forms: Garmin key/status form (`:649-784`; code input and status
  box, Save Key / Remove, status/detail box, 503 inline), Connect IQ code
  form (`:785-818`: code input `XXXX-XXXX` → `handlePairCiq` →
  `confirmCiqPairing`, notice “Watch paired — waiting for the watch to
  claim”, API 404/409/410/429 details in the error banner), Demo band bind
  form (`:819-864`: device id + optional display name → `handleBind`).
  `handleSaveGarmin` (`:347-375`) reloads devices and Garmin status so the
  watch card picks up the newly attached source.
- **Garmin Connect form:** masked Personal API key input (secure text entry),
  optional `YYYY-MM-DD` expiry, Save Key / Remove buttons, and a status box
  showing Configured/Not configured, `•••• <key_last4>`, expiry, last fetch
  night and human-mapped last fetch status (`formatGarminFetchStatus`,
  `:61-70`; `queued` → **Fetch queued**, set by `PUT /garmin/key`). The form
  carries the terms note ("Connect your real Garmin watch using your own
  Garmin Personal API key … Recorded overnight data only …"). The saved key is
  never displayed; a 503 from the API surfaces inline when
  `GARMIN_KEY_ENC_KEY` is unset.

### LoginScreen
- **Reads:** nothing from context
- **Local state:** `email`, `password`, `error`, `loading`, `showPass`
- **Flow:** awaits `login()` → `POST /auth/login` on the FastAPI service → `storeUser()` → `onLoginSuccess(user)` callback to App. Network failures surface their own message (e.g. API not running); wrong credentials keep the generic "Invalid email or password" error.

### PatientListScreen (doctor)
- **Reads:** `deviceSnapshots` + `patientStates` (live overlay); the roster is fetched from `GET /patients` (`app/screens/doctor/PatientListScreen.js:143-144`, `app/auth/apiAuth.js:351`) and mapped with each row's bound devices (`rosterLive.js:11-32`)
- **Live rule:** a roster entry whose `patientId` matches incoming payloads shows a LIVE badge and live values while messages keep arriving (10 s window, `PATIENT_LIVE_WINDOW_MS`); once a session has been observed the card also shows a "last seen" time. Non-live cards read a grey "Offline" badge and render SpO2/HR/Critical in neutral grey — the seeded `status` is record data, not current state
- **Navigation:** Taps a card → `navigation.navigate('PatientDetail', { patient })`

### PatientDetailScreen (doctor)
- **Reads:** `route.params.patient`, the same `patientSnapshots` overlay, plus `sessionStats`, `currentData` and `sleepTimeline` for the report export
- **Live overlay:** when the route patient is streaming, vitals, tier (from the payload), critical count and the last message topic come from the live snapshot; otherwise the seeded record is shown with neutral (grey) values
- **Tier:** payload tier when live (fallback `deriveTier(spo2)`); non-live records show a neutral "OFFLINE — no live session" banner instead of deriving a severity from the record
- **Watch chips:** one chip per unified watch when `patient.watches` is non-empty (`w.display_name || 'Watch'`), else the flat `patient.devices` mapping (`d.display_name || d.device_id`) against an older API (`PatientDetailScreen.js:136-138,288-298`). The roster row passes `watches` through (`rosterLive.js:23-25`); live mapping still joins on flat `devices`/`deviceSnapshots`
- **Report export:** the "Export PDF" button opens `components/ReportExportSheet`; report builders stamp the patient's name/ID into the PDF header. Share/Save actions per row; the **Live session report** row (sheet copy `EXPORT_SHEET_TEXT.liveSession`, `app/screens/doctor/PatientDetailScreen.js:243-251`) is enabled only while this patient's device is live — a device snapshot inside the 10 s live window (`canExport = !!snapshot`, `:142`; `pickLiveDevice`, `rosterLive.js:37-46`; `PATIENT_LIVE_WINDOW_MS = 10000`, `app/context/SleepContext.js:68`); when disabled it shows `EXPORT_SHEET_TEXT.liveSession.unavailable` — "No session recorded yet" — and with no nightly pattern report either the button reads "No session to export", `:419`). It calls the same `buildSleepReportPdf` / `exportSleepReport` builder with `scopeLabel: 'Live session'`, `sessions: []`, the live `sleepTimeline` as `readings`, `truncated: liveReadings.length < liveTotal` / `totalReadings: liveTotal` and `measuredOnly: false` (`:188-202`; `app/config/displayText.js:177-181,195,197`); with no `vitals` passed, the builder derives min/avg/max from the rows (`app/services/exportSessionReport.js:99-103`). Because its counts are the publisher's live session statistics (which include periodic statistics messages), the QoS table is followed by `liveStatsNote` instead of `sleepOnlyNote` (`exportSessionReport.js:252`), and a live timeline shorter than the session total prints `liveTruncationNote` ("Showing the last N of TOTAL session readings.") above the readings table (`:172-174`)

### DoctorAlertsScreen (doctor)
- **Reads:** `eventLog`, `sessionStats`, `patientSnapshots`
- **Key UI:** In-screen header (live counts + a caption naming the roster patient), then the shared `EventLog`
- **Caption rule:** fresh snapshot (10 s window) → "Live session — …"; older → "Session ended — …"; no session at all → `EventLog` empty state

---

## Components

### VitalCard

```
Props:
  label  string   — small label, e.g. "SpO2"
  value  string   — large value, e.g. "97%"
  color  string   — value text colour (default: '#ffffff')
```

Width: `47%` — designed for a 2-column `flexWrap: 'wrap'` grid with `gap: 10`. Used in HomeScreen (live readings) and PatientDetailScreen (live or seeded readings).

### EventLog

Shared event list used by the patient's Alerts tab and the doctor's Alerts tab.

```
Props:
  events        array    — context eventLog entries
  emptyMessage  string   — shown when no events have arrived at all
  patientLabel  string?  — per-card patient chip for multi-patient streams; used by DoctorAlertsScreen (`app/screens/doctor/DoctorAlertsScreen.js:79`)
```

Manages its own `filter` state (`'All' | 'Critical' | 'Important'`); the "no matches for filter" empty state is handled internally.

---

## Colour System

All colours are inline — no shared theme file. The canonical palette:

| Purpose | Hex |
|---|---|
| App background | `#0a0a0f` |
| Card background | `#13131f` |
| Card border | `#1e1e30` |
| Primary accent (indigo) | `#818cf8` |
| Critical (red) | `#ef4444` / `#f87171` |
| Important (amber) | `#f59e0b` / `#fbbf24` |
| Normal (green) | `#22c55e` / `#4ade80` |
| Background tier (grey) | `#6b7280` / `#9ca3af` |

The same `TIER_CONFIG` / `TIER_STYLE` object is duplicated in `HomeScreen`, `EventLog`, and `PatientDetailScreen` — there is no shared constants file.
