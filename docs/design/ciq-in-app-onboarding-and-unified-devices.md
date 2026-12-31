# Design: in-app Connect IQ onboarding (pairing-code flow) + unified watch/source device model

Status: **IMPLEMENTED & ON-DEVICE ACCEPTED (A4 passed 2026-12-31), committed
on `staging` (`c076e00` feature, `25cd35f` Monkey C fix); on-device evidence
recorded in §10.** This note is additive: it does not change the MQTT QoS
evaluation, the locked tier rules, the benchmark methodology or the
recorded-night demo backbone.

## Implementation status (2026-12-31)

- Phases 1–4 and the Phase 5 docs pass are implemented and committed on
  `staging` (`c076e00`): `watches`/`watch_sources` schema + idempotent legacy
  backfill, the three `/ciq/pair/*` endpoints + SHA-256-hashed device-token
  auth, app watch cards / source labels / pairing form + doctor
  one-chip-per-watch, the collector pairing state machine, and the
  `deploy/ciq-provision.py` / boot-guard fix (standalone `--api-base` writes
  a pairing-only `.SET` with no login; the collector boots to COLLECTING only
  when token, deviceId and endpoint are all non-empty, else pairing). The
  earlier §5.5 boot wording (`token+deviceId`) is superseded by that boot
  guard.
- **On-device acceptance A4 PASSED 2026-12-31** on the Venu 3 against staging
  (pair → claim → 7 rows accepted; source removal → 401 → `PAIRREVOKE` →
  re-pair; code legibility confirmed) — redacted evidence in §10. The run
  surfaced one Monkey C bug, fixed in `25cd35f`: `==` on Strings is reference
  equality, so state-machine string comparisons silently evaluated false
  (numeric mode enum + `.equals(...)` conversions); the state machine was
  also exercised in the Connect IQ simulator against staging before the watch
  retry.
- Verified on the tree: full pytest sweep **713 passed / 0 skipped** (local
  Postgres up), `ruff` clean, Monkey C collector build `BUILD SUCCESSFUL`
  (CIQ SDK 9.3.1). Implementation docs: `docs/AUTH_API.md`,
  `docs/DATABASE.md`, `docs/DATA_MODEL.md`, `docs/DEMO_SETUP.md` §7.5,
  `docs/ARCHITECTURE.md`, `docs/PROJECT_OVERVIEW.md`, `docs/NFR_EVIDENCE.md`,
  `connectiq/collector/README.md`, `docs/DEVICE_TESTING.md` §K.
- **Cleanup addendum (`docs/design/devices-page-cleanup.md`, implemented
  2026-12-31):** `watch_sources.kind` now allows a third kind `demo_band`
  (named `watch_sources_kind_check` + idempotent widening migration),
  `POST /devices/bind` attaches the bound device as a `demo_band` source and
  the startup backfill maps every remaining un-sourced device row to
  `demo_band` (so “Other devices” is only an old-API/unmapped fallback), and
  the three separate connection cards are consolidated into one
  **Add a connection** card that lists only still-missing methods. Session
  sweep at that addendum: 718 passed / 0 skipped.

## 1. Status and scope

**What is being decided**

1. Replace the staging-only, manual USB provisioning of the Connect IQ
   collector (`deploy/ciq-provision.py`) with an in-app pairing-code flow: the
   watch asks for a short code, displays it, the logged-in patient enters it
   in the SleepMonitor app, and the watch claims a long-lived device-scoped
   token over HTTPS.
2. Introduce one physical-watch entity with child **source** rows
   (`garmin_connect`, `connect_iq`) so one watch with two data paths renders
   as one watch card/chip instead of two unrelated device rows.

**Scope gate**

- In scope for FYP 2: `api/` (auth API and bridge), `postgres/` (additive
  schema), `app/` (patient/doctor device UI), plus the small Monkey C collector
  change in `connectiq/collector/` as a continuation of the already-approved
  2026-12-28 CIQ amendment (`docs/design/ciq-venu3-live-source.md:3-22`,
  `:287-306`). No external/vendor API is added; the existing Garmin Personal
  API pull (`garmin/patient_job.py`) keeps its current behavior. No ESP32 or
  embedded-hardware work.
- Locked decisions are **not** changed: `publisher/tier_rules.py` thresholds
  and `TIER_QOS` (`publisher/tier_rules.py:28-42`), `benchmark/README.md`
  methodology, `mosquitto/mosquitto.conf` config. The bridge keeps calling
  `classify` from `publisher/tier_rules.py` (`api/ciq.py:54-81`); no tier or
  QoS mapping is reimplemented.
- `ingest/` behavior is unchanged (see section 5.7): `devices` stays the flat
  attribution map read by the worker (`ingest/db.py:62-76`,
  `ingest/worker.py:287-320`).

**Transport-honesty wording (repeated deliberately, do not drop)**

The watch never speaks MQTT. The watch -> phone -> HTTPS leg is **outside the
MQTT QoS evaluation**; Connect IQ is a **live vitals relay** into the existing
MQTT pipeline, with `event = unlabeled`, no live apnea claim and no QoS
guarantee on the watch leg. The deterministic recorded-night dual-stream
replay remains the demo backbone/fallback
(`docs/design/ciq-venu3-live-source.md:131-140`, `:541-545`;
`docs/DEMO_SETUP.md:598-634`). Pairing changes how the watch obtains
credentials, nothing about the transport claims.

## 2. Current state (grounded)

### 2.1 CIQ bridge auth and rate limiting today

- The bridge `api/ciq.py` authenticates with the **patient login JWT** (HS256,
  12 h TTL, `api/security.py:19-20`, `:54-63`). The token may arrive in the
  JSON body `token` or as an `Authorization: Bearer` header
  (`_require_patient_token`, `api/ciq.py:171-204`); the Venu 3 transport
  cannot rely on a custom Authorization header with `:body`, so the collector
  puts the token in the body (`api/ciq.py:140-147`, `:171-177`;
  `connectiq/collector/README.md:43-46`).
- The device must be bound to the authenticated patient: `_require_bound_device`
  looks up `devices` and returns 403 for unknown or another patient's device
  (`api/ciq.py:207-217`).
- Per-device rate limit is 55 s in-process (`RATE_LIMIT_SECONDS`,
  `api/ciq.py:83-87`, `:220-233`); rows classify server-side via
  `publisher/tier_rules.py` and publish to `patient/<id>/sleep/<tier>` at
  `TIER_QOS` (`api/ciq.py:300-331`); session start/end publishes to
  `patient/<id>/session/{start,end}` (`api/ciq.py:334-360`).

### 2.2 What the collector reads today

- `connectiq/collector/resources/resources.xml:3-8` declares app properties
  `endpoint`, `sessionEndpoint`, `token`, `deviceId` (with defaults incl.
  `deviceId=venu3-ciq-001`); settings entries at `:19-32`.
- `CollectorView.mc` reads those properties at launch (`_getEndpoint`,
  `_getSessionEndpoint`, `_getDeviceId`, `_refreshToken`,
  `connectiq/collector/source/CollectorView.mc:445-500`), mirrors `token` into
  `Application.Storage` (`:478-500`), appends `"token"` to row/session JSON
  bodies (`:217-230`, `:324-338`), and uploads via
  `Communications.makeWebRequest` with a Dictionary in `parameters` plus a
  JSON `Content-Type` header (`:341-388`). The `:body` option is ignored on
  the Venu 3 (CIQ API 5.2.0) and must not be reintroduced
  (`connectiq/collector/README.md:23-32`, `:266-272`;
  `docs/design/ciq-venu3-live-source.md:455-464`).
- The UI is a fixed line list rendered with `FONT_XTINY`
  (`CollectorView.mc:506-545`); the app registers the sensor listener on
  `onStart` (`CollectorApp.mc:15-31`); manifest permissions are `Sensor`,
  `SensorHistory`, `Communications` (`connectiq/collector/manifest.xml:7-11`).
- The collector has no pairing state: a missing/empty token just uploads
  without one and gets a 401; there is no way to obtain credentials from the
  watch.

### 2.3 Provisioning is staging-only and manual

- `deploy/ciq-provision.py` logs in with email+password via `POST /auth/login`
  (`:185-210`), takes the 12 h patient JWT (or `--token`), encodes
  `endpoint`/`sessionEndpoint`/`deviceId`/`token` into the binary
  `SleepCollector.SET` format (`:41-73`, `:379-384`) and can push it over MTP
  with `mtp-sendfile` (`:213-255`). Its default device id is the global
  `venu3-ciq-001` (`:31`).
- App properties persist across sideload upgrades in
  `GARMIN/APPS/SETTINGS/SleepCollector.SET`; a changed default in
  `resources.xml` only applies after deleting that file or setting the
  property (`connectiq/collector/README.md:118-121`).
- The React Native app has no watch/USB/MTP path: it can only call the API.
  `DeviceScreen.js` already has the Garmin Connect card and the simulated-band
  bind form, but `showConnectOptions = devicesLoaded && devices.length === 0`
  (`app/screens/DeviceScreen.js:338-339`) hides both cards as soon as any
  device exists; device rows render `display_name || 'Unnamed watch'` with the
  `device_id` as meta (`:75-111`, `:432-463`).

### 2.4 Device registry today

- `devices` is a flat attribution registry keyed by `device_id` with
  `patient_id`, `display_name`, `created_at`
  (`postgres/init/01_schema.sql:56-61`); it is created/mirrored idempotently in
  `api/db.py:118-127` and `ingest/db.py:42-59`.
- `patient_for_device` / `resolve_patient` map `device_id -> patient`
  (`ingest/db.py:62-76`); the ingest worker resolves once per session, warns
  on unbound/mismatch, and keeps the topic patient
  (`ingest/worker.py:287-320`). `device_id` is the primary key, so it belongs
  to exactly one owner and `bind_device` refuses a cross-patient bind
  (`api/db.py:438-481`, `api/main.py:508-522`). `venu3-ciq-001` is therefore a
  single-owner global default: a production collision waiting to happen.
- `PUT /garmin/key` stores the Fernet-encrypted key and auto-binds
  `garmin-<patient_uuid>` with display name `Garmin Connect`
  (`api/main.py:534-540`, `:606-633`). The nightly job publishes with the same
  id (`garmin/patient_job.py:39-40`, `:111-113`, `:289-306`) and also upserts
  the device row before publishing (`:251-268`, `:423-433`).
- There is no physical-watch entity and no `kind`/source column, so
  `patient2@sleep.com` shows two rows: `garmin-<uuid>` and `venu3-ciq-001`.
  `GET /devices` returns flat rows only (`api/db.py:499-512`,
  `api/main.py:525-531`); `GET /patients` nests a flat `devices` JSON array
  per patient (`api/db.py:670-752`, LATERAL at `:693-701`); the doctor detail
  renders chips from `d.display_name || d.device_id`
  (`app/screens/doctor/PatientDetailScreen.js:284-294`). The roster's live
  mapping still depends on the flat `patient.devices` array
  (`app/screens/doctor/rosterLive.js:17-37`,
  `app/screens/doctor/PatientDetailScreen.js:429`,
  `app/screens/doctor/DoctorAlertsScreen.js:35`,
  `app/screens/doctor/alertHistory.js:35`) -- it must stay.
- `DELETE /devices/{device_id}` removes one caller-owned row; deleting the
  caller's derived Garmin row also clears the Garmin key
  (`api/main.py:543-557`, `api/db.py:515-539`).

### 2.5 Transport and staging constraints

- The watch can only do HTTPS through Garmin Connect Mobile (phone online);
  no raw sockets/UDP/MQTT, one request at a time
  (`docs/design/ciq-venu3-live-source.md:44-47`, `:83-140`).
- Staging HTTPS is an ephemeral `trycloudflare` quick tunnel; the collector
  PRG had to be rebuilt/re-provisioned when the URL changed
  (`docs/design/ciq-venu3-live-source.md:556-575`; `docs/DEMO_SETUP.md:606-622`).
  Production needs a stable HTTPS host reachable through Garmin Connect
  Mobile.
- Watch-token provisioning UX is explicitly still open in the CIQ design note
  (`docs/design/ciq-venu3-live-source.md:610-613`).

## 3. Requirements and acceptance criteria

**Requirements**

- **R1 -- In-app Connect IQ onboarding.** An unconfigured watch can request
  pairing over HTTPS, display a short human code and expiry, the logged-in
  patient can enter that code in the SleepMonitor app, and the watch can claim
  a long-lived device-scoped token plus its device id/endpoints, then persist
  them and resume normal 1-min row upload. No USB, no password in a script, no
  12 h patient login JWT on the watch in the new flow.
- **R2 -- Device-scoped token.** The token is long-lived, bound to one
  `device_id`, stored hashed server-side, accepted by `api/ciq.py` alongside
  the existing patient JWT, and revoked immediately when the patient removes
  that source/device in the app. A device token must not authenticate against
  any non-CIQ endpoint and must not publish under another `deviceId`.
- **R3 -- Backward compatibility.** `POST /devices/bind` +
  JWT-in-body/`.SET` provisioning (`deploy/ciq-provision.py`) keeps working
  for staging; existing app builds keep working against the new API; old API
  responses stay parseable; ingest attribution is unchanged.
- **R4 -- Unified watch/source model.** One physical watch can own a
  `garmin_connect` source and a `connect_iq` source. The patient app shows one
  watch card with source sub-rows/badges; the doctor detail shows one chip per
  watch; per-source removal is available; the add-Connect-IQ entry is visible
  even when a watch already exists. Garmin key save and CIQ pairing both attach
  to the unified watch instead of creating unrelated rows.
- **R5 -- Unique device ids.** Pairing mints a unique server-side `device_id`
  per watch; the global `venu3-ciq-001` default is removed from the new path.
- **R6 -- Pairing security.** Short code with bounded TTL and attempt/poll
  limits, single-use claim, no secret logging, no oracle for valid codes
  beyond bounded lookup responses, confirm requires the patient's JWT.

**Acceptance criteria**

- **A1** Offline and DB-backed pytest suites green (new pairing tests plus
  existing bridge/device/Garmin/dual-stream tests), full sweep green on a
  laptop with local Postgres, ruff clean; DB-backed tests report **0 skipped**
  in the acceptance run (they self-skip when Postgres is unreachable,
  `tests/conftest.py:1-11`, `docs/DEMO_SETUP.md:591`).
- **A2** Sequence verified through the real endpoints: request -> confirm ->
  claim -> `POST /ciq/reading` with the device token (accepted, tier
  classified by `publisher/tier_rules.py`, published at `TIER_QOS`) ->
  delete device -> same token returns 401.
- **A3** Staging data backfill: after API start on an existing staging DB,
  `GET /devices` for patient2 returns `watches` with one `garmin_connect` and
  one `connect_iq` source, flat `devices` unchanged, and existing
  sessions/readings attribution untouched; re-running startup is a no-op.
- **A4** On-device (owner-side): a fresh/cleared collector requests a code,
  displays it, the patient confirms in the app, the watch claims, persists
  credentials, and uploads real rows accepted with the device token; removing
  the source in the app makes subsequent uploads fail 401 and the watch
  returns to pairing mode. Evidence: redacted device-log lines + screenshots.
- **A5** Legacy path still works: `deploy/ciq-provision.py` + `/devices/bind` +
  JWT body still accept rows exactly as before.
- **A6** UI: one watch card with `Garmin Connect -- nightly recorded` and
  `Connect IQ -- live relay` source rows; per-source remove; pair-code input
  visible while a watch exists; doctor detail one chip per watch and live
  mapping unchanged. Evidence: screenshots / manual checklist.
- **A7** Locked files untouched (`publisher/tier_rules.py`,
  `benchmark/README.md`, `mosquitto/mosquitto.conf`); `ingest/` has no code or
  schema change; transport-honesty wording present wherever CIQ is described.

**Non-goals:** QR codes, Garmin store distribution, overnight/clinical claims,
token rotation UI, multi-patient watch sharing, changes to tier rules or MQTT
topics.

## 4. Options considered

### 4.1 Onboarding flow

| Option | Description | Complexity / test impact | Main trade-off | Verdict |
|---|---|---|---|---|
| **A** | Garmin Connect Mobile settings-page paste of a device token: app asks API for a device token + server-assigned device id, patient pastes token/id/endpoint into the CIQ app settings page (properties already exist, `resources.xml:3-8`); watch reads properties at launch (`CollectorView.mc:445-500`). Smallest watch change (possibly none beyond a new endpoint default). | Low: token issuance endpoint + token auth in `api/ciq.py` + schema; barely any Monkey C; few new tests. | Manual copy of ~60-char token + device id through a buried settings UI; error-prone on a phone; still no watch-initiated flow; `.SET` persistence caveat (`collector README:118-121`); poor demo feel. | Rejected as the main flow (could remain as a fallback/debug path). |
| **B** | **Pairing-code claim flow:** watch requests a short code, shows it; patient confirms the code in the app; watch polls and claims a one-time device token/device id/endpoints, persists in `Application.Storage`, then collects. | Medium: 3 `/ciq/pair/*` endpoints + token table + limits + bridge auth branch; CollectorView state machine (~150-250 lines Monkey C); new backend tests + on-device checklist. | Adds owner-side Monkey C work and an on-device UI/polling dependency, but removes USB/manual secrets, gives every watch a unique server-minted id, and fits the "patient uses the app" product flow. | **Chosen.** |
| **C** | Connect IQ Mobile SDK BLE app-messaging: integrate the Garmin CIQ Mobile SDK into the Expo app and talk to the watch over BLE app messaging. | High: native iOS/Android modules or prebuild config, BLE permissions, app-messaging protocol, new failure modes; no test infrastructure for it. | Removes the HTTPS/code step but adds a heavy native dependency and demo fragility for no evaluation benefit; out of the FYP 2 backend-focused scope. | **Rejected** as heavy/native. |

### 4.2 Device display model

| Option | Description | Trade-off | Verdict |
|---|---|---|---|
| **D1 -- UI-only grouping** | Keep `devices` flat; the app heuristically groups rows by patient/name or id pattern into one card. | No schema, but doctor/server need the same heuristic; deleting a source, naming a watch, multi-device and backfill ambiguous; the Garmin job and CIQ rows remain unrelated. | Rejected. |
| **D2 -- Parent watch + source rows** | New `watches` (patient-owned) + `watch_sources` (`kind`, `device_id` FK to `devices`). Keep `devices` as the flat attribution map; API returns additive `watches` alongside `devices`. | Additive tables + idempotent backfill; API/query changes; but server is source of truth, ingest is untouched, old clients keep reading `devices`, and future sources fit the same model. | **Chosen.** |

## 5. Chosen design (B + D2)

### 5.1 End-to-end flows

**Flow 1 -- watch-initiated pairing (production path)**

```
Watch (unconfigured)                API                         SleepMonitor app
  |                                   |                               |
  | POST /ciq/pair/request            |                               |
  | {"client":"ciq-collector","version":1}                            |
  |---------------------------------->| mint 8-char code + ciq-<uuid> |
  | 200 {code, expiresInSeconds:600}  | store sha256(code), TTL 10min |
  |<----------------------------------|                               |
  | show code (XXXX-XXXX) + countdown; poll every 5 s                 |
  | POST /ciq/pair/claim {"code":...} |                               |
  |---------------------------------->| 202 {status:"pending"}         |
  |<----------------------------------|                               |
  |                                   |           patient enters code |
  |                                   |<-- POST /ciq/pair/confirm ----|
  |                                   |    (patient Bearer JWT, code)  |
  |                                   | create watch + device row +    |
  |                                   | watch_sources(connect_iq);     |
  |                                   | mark confirmed; extend claim   |
  |                                   | 200 {watch, deviceId}          |
  |                                   |------------------------------->|
  | next claim poll                   |                               |
  | POST /ciq/pair/claim {"code":...} |                               |
  |---------------------------------->| mint token, store SHA-256,     |
  | 200 {status:"claimed",deviceId,   | mark consumed (single use)     |
  |      token, endpoint,             |                               |
  |      sessionEndpoint}             |                               |
  |<----------------------------------|                               |
  | persist to Application.Storage; start collector; rows/session with token |
  | POST /ciq/reading {"deviceId":..., "token":"smon_ciq_v1_...", ...} |
  |---------------------------------->| auth device token -> patient;  |
  |                                   | classify + MQTT publish        |
```

**Flow 2 -- Garmin Connect key save attaches to the same watch**

`PUT /garmin/key` keeps its request/response shape (`api/main.py:606-633`):
encrypt key, upsert `garmin_keys`, upsert `devices` row
`garmin-<patient_uuid>` (display `Garmin Connect`), then
`ensure_watch_source(patient_id, "garmin_connect", device_id)`:
- if the patient has an existing watch without a `garmin_connect` source,
  attach the source there (so a CIQ-paired watch gains the Garmin badge);
- else create a watch and attach;
- if already attached, no-op.
The nightly job continues to publish as `garmin-<patient_uuid>` (unchanged).

**Flow 3 -- remove / revoke**

Patient removes a source from a watch card -> the app calls the existing
`DELETE /devices/{source.device_id}` (`api/main.py:543-557`). The server, in
one transaction: revokes/deletes CIQ token rows for that device, deletes the
`devices` row (cascades `watch_sources`, `ciq_device_tokens`), deletes the
parent watch when it has no sources left, and (for the derived Garmin id)
clears `garmin_keys` as today. Response stays
`{"removed": true, "garmin_key_cleared": <bool>}`. The watch's next upload
gets 401; the collector clears its stored CIQ credentials and re-enters
pairing mode (state machine in 5.5).

**Flow 4 -- legacy staging path stays alive**

`POST /devices/bind` still creates a flat `devices` row (not attached to a
watch -> shown under "Other devices" in the new app). `deploy/ciq-provision.py`
still writes `endpoint`/`sessionEndpoint`/`deviceId`/`token` into the `.SET`;
the collector reads property credentials when no paired credentials exist, and
`api/ciq.py` still accepts the patient JWT via body `token` or Bearer. This
path is staging/backward-compat only; production uses Flow 1.

### 5.2 Schema changes (additive)

Keep `devices` exactly as it is (`postgres/init/01_schema.sql:56-61`) -- it
stays the attribution map the ingest worker resolves. Add four tables:

```sql
-- Unified watch entity: one physical watch owned by a patient.
CREATE TABLE IF NOT EXISTS watches (
    watch_id     UUID PRIMARY KEY DEFAULT uuid_generate_v4(),
    patient_id   UUID NOT NULL REFERENCES users(user_id) ON DELETE CASCADE,
    display_name VARCHAR(100),
    created_at   TIMESTAMPTZ NOT NULL DEFAULT NOW()
);
CREATE INDEX IF NOT EXISTS idx_watches_patient ON watches (patient_id);

-- One ingestion device_id per source kind per watch. device_id is the key
-- ingest already resolves; deleting a device row cascades the source.
CREATE TABLE IF NOT EXISTS watch_sources (
    watch_id   UUID NOT NULL REFERENCES watches(watch_id) ON DELETE CASCADE,
    kind       VARCHAR(20) NOT NULL
               CHECK (kind IN ('garmin_connect', 'connect_iq')),
    device_id  VARCHAR(100) NOT NULL UNIQUE
               REFERENCES devices(device_id) ON DELETE CASCADE,
    created_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    PRIMARY KEY (watch_id, kind)
);

-- Unauthenticated watch pairing request: only the SHA-256 of the code is
-- stored; device_id is reserved here (devices row is created at confirm).
CREATE TABLE IF NOT EXISTS ciq_pairing_requests (
    request_id   UUID PRIMARY KEY DEFAULT uuid_generate_v4(),
    code_hash    CHAR(64) NOT NULL UNIQUE,
    device_id    VARCHAR(100) NOT NULL UNIQUE,
    status       VARCHAR(16) NOT NULL DEFAULT 'pending'
                 CHECK (status IN ('pending', 'confirmed', 'consumed')),
    patient_id   UUID REFERENCES users(user_id) ON DELETE CASCADE,
    created_at   TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    expires_at   TIMESTAMPTZ NOT NULL,
    confirmed_at TIMESTAMPTZ,
    consumed_at  TIMESTAMPTZ
);
CREATE INDEX IF NOT EXISTS idx_ciq_pairing_expires
    ON ciq_pairing_requests (expires_at);

-- Long-lived device-scoped token (only SHA-256 stored), one per device.
CREATE TABLE IF NOT EXISTS ciq_device_tokens (
    token_hash   CHAR(64) PRIMARY KEY,
    device_id    VARCHAR(100) NOT NULL UNIQUE
                 REFERENCES devices(device_id) ON DELETE CASCADE,
    created_at   TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    last_used_at TIMESTAMPTZ,
    revoked_at   TIMESTAMPTZ
);
```

**Placement per repo convention** (no migrations folder):

- Fresh DB: add the `watches`/`watch_sources` blocks after `devices`
  (`postgres/init/01_schema.sql:56-61`) and the two `ciq_*` blocks after
  `garmin_keys` (`:144-155`). No seed changes.
- Existing DB: add the same `CREATE TABLE IF NOT EXISTS` statements (and the
  backfill in section 6) inside `api/db.py:ensure_setup()`, next to the
  existing `CREATE TABLE IF NOT EXISTS devices` / `garmin_keys` blocks
  (`api/db.py:118-143`). It runs on every API start and is idempotent.
- `ingest/db.py:ensure_registry()` (`ingest/db.py:42-59`) is **not** changed:
  ingest only ever reads `devices`, which keeps its shape.

**Pairing constants/proposed formats**

- Code alphabet: reuse the doctor-code alphabet
  `_PAIRING_ALPHABET = "23456789ABCDEFGHJKLMNPQRSTUVWXYZ"` (32 symbols, no
  `0/O`, `1/I/L`; `api/db.py:278-285`).
- Watch pairing code: **8 symbols** = 40 bits, normalized uppercase with
  hyphen/space stripped, displayed as `XXXX-XXXX` (the doctor code is 12
  permanent symbols and is unrelated). TTL **10 minutes** from request; on
  confirm, `expires_at` is pushed to at least `confirmed_at + 5 minutes` so
  the polling watch has time to claim. Single-use claim.
- Server-minted device id: `ciq-` + lowercase UUID4 string, e.g.
  `ciq-3f6c9a2e-...` (40 chars; fits `VARCHAR(100)` and the bridge model's
  `deviceId max_length=100`, `api/ciq.py:114`). Never derived from patient
  data; never client-supplied in the new path.
- Device token: `smon_ciq_v1_` + 32 random bytes base64url-unpadded (43
  chars; 256-bit entropy), returned once in the claim response; DB stores
  only `SHA-256(token)` hex.

### 5.3 API contract (additive)

All watch-facing `/ciq/pair/*` endpoints parse raw JSON like
`_parse_json_body` (`api/ciq.py:140-160`) so a missing/odd `Content-Type`
cannot reject the watch; app-facing endpoints use normal FastAPI JSON.
Error details are generic strings (no distinction between unknown/expired
where it would help enumeration; claim/confirm exceptions below are the
explicit watch UX states).

| Method + path | Auth | Request | Success response | Errors / limits |
|---|---|---|---|---|
| `POST /ciq/pair/request` | none (watch) | `{"client":"ciq-collector","version":1}` (optional `deviceLabel` accepted but not trusted/stored) | `200 {"code":"ABCD-EFGH","expiresInSeconds":600}` | `422` bad body; `429` limit exceeded (5/min per client source, global pending cap 200); expired rows pruned opportunistically |
| `POST /ciq/pair/claim` | code in body (single-use bearer secret) | `{"code":"ABCD-EFGH"}` | `200 {"status":"claimed","deviceId":"ciq-...","token":"smon_ciq_v1_...","endpoint":"https://.../ciq/reading","sessionEndpoint":"https://.../ciq/session"}` when confirmed; `202 {"status":"pending","retryAfterSeconds":5}` while pending | `404` unknown/malformed code; `410` expired or already consumed (body `{"status":"expired"|"consumed"}`); `429` poll faster than every 5 s per code or per-source failed-lookup limit (20/min); `422` bad body. Claim marks the row `consumed` atomically, so a replay is `410` |
| `POST /ciq/pair/confirm` | patient `Authorization: Bearer` JWT (app) | `{"code":"ABCD-EFGH","display_name":"optional watch name"}` (`display_name` <= 100, optional) | `200 {"watch": {watch object}, "deviceId":"ciq-..."}`; creating the watch/`devices` row/`watch_sources(connect_iq)` row is atomic; repeat by the same patient while not consumed is idempotent `200` | `401` missing/invalid token; `403` non-patient; `404` unknown code; `410` expired; `409` already confirmed by another patient or consumed; `422` bad code/name; `429` 10/min per patient |
| `POST /ciq/reading` | device token (body `token` or Bearer) **or** patient JWT | unchanged `CiqReadingRequest` (`api/ciq.py:111-124`) | unchanged `200 {"ok":true,"tier","qos"}` | `401` missing/invalid/expired/revoked token; `403` wrong role, device-token `deviceId` mismatch, or JWT device not bound; `422`; `429` existing 55 s/device (`api/ciq.py:83-87`); `503` broker down |
| `POST /ciq/session` | same as `/ciq/reading` | unchanged `CiqSessionRequest` (`api/ciq.py:126-135`) | unchanged `200 {"ok":true,"event","qos":1}` | `401`/`403`/`422`/`503` unchanged |
| `GET /devices` | patient Bearer | -- | `200 {"devices":[existing flat rows unchanged],"watches":[{watch object}]}`; watch object = `{watch_id, display_name, created_at, sources:[{kind, device_id, display_name, created_at}]}` | `401`/`403` |
| `DELETE /devices/{device_id}` | patient Bearer | -- | unchanged `200 {"removed":true,"garmin_key_cleared":bool}`; also revokes/deletes CIQ tokens for the device and prunes an emptied watch | unchanged `401`/`403`/`404`; `404` when not caller-owned (no ownership oracle) |
| `POST /devices/bind` | patient Bearer | unchanged | unchanged (legacy flat row, no watch source) | unchanged `401`/`403`/`409`/`422` |
| `PUT /garmin/key` | patient Bearer | unchanged | unchanged body; side effect attaches `garmin_connect` source via `ensure_watch_source` | unchanged `401`/`403`/`422`/`503` |
| `GET /patients` (doctor) | doctor Bearer | -- | roster rows keep every existing field including flat `"devices"`; add `"watches":[same watch object]` per patient | unchanged `401`/`403` |

Notes:

- Pairing response `endpoint`/`sessionEndpoint`: built from a new optional
  `CIQ_PUBLIC_BASE_URL` env when set, else from the incoming request origin
  (`<scheme>://<host>`), so a staging tunnel or production domain both work
  without rebuilding the watch. The watch stores the returned values; if they
  are absent it falls back to its compiled `apiBase` + `/ciq/reading` /
  `/ciq/session`.
- The `devices` array in `GET /devices` and `GET /patients` stays byte-shape
  compatible: existing app and doctor-live code read it
  (`app/screens/doctor/rosterLive.js:17-37`). `watches` is presentation-only
  grouping; no endpoint removes or renames fields.
- Rate limiters use the same in-process pattern as `_last_accepted_at`
  (`api/ciq.py:83-87`); DB row state (`status`, `patient_id`, TTL) is the
  durable part. Single API process is assumed; multi-worker deployments would
  weaken per-IP buckets (open question 10).

### 5.4 Security analysis

- **No patient password or 12 h patient JWT on the watch in the new flow.**
  The watch only ever holds the device token. The patient's login JWT stays in
  the app. The legacy JWT-in-`.SET` path remains accepted for staging
  compatibility only and is documented as transitional (`ciq-provision.py`,
  `api/ciq.py:171-204`).
- **Device-scoped token, not a user token.** A device token resolves only in
  `/ciq/*` (`_authenticate_ciq` helper): hash lookup -> live, non-revoked
  token row -> `devices.patient_id`. It cannot call `/auth/*`, `/devices*`,
  `/readings/latest`, `/patients`, `/admin/*` because those use
  `require_bearer`/`decode_token` (`api/main.py:239-253`), and the token is
  not a JWT. A token for device A sending `deviceId` B gets `403`.
- **Token hashing.** 256-bit random tokens need no slow KDF; `SHA-256(token)`
  is stored as the lookup key (fast indexed equality, no plaintext at rest,
  DB dump gives no usable bearer token). Token is returned exactly once, in
  the claim 200 body; never logged; `ciq-provision.py` keeps masking tokens in
  display (`deploy/ciq-provision.py:149-164`).
- **Pairing code entropy/TTL/attempts.** 8 symbols from a 32-symbol alphabet
  = 40 bits; 10 min TTL; single-use; confirm needs the patient's JWT. Poll
  limit 5 s, failed-lookup limit 20/min per source, confirm 10/min per
  patient, request 5/min per source + global pending cap. Even at 60 guesses
  per minute over the 10-min window, `600 / 2^40` is about 5.5e-10 per code;
  distributed brute force against a 10-min code is not a realistic threat for
  the FYP, and the code is only useful while the watch is displaying it.
  Optional hardening if the owner wants parity with the doctor code: 10 or 12
  symbols (same alphabet, 50-60 bits) at the cost of typing more.
- **Pairing hijack residual risk.** A pending code claim returns `202`, which
  confirms validity to someone who already guessed the code. An attacker who
  sees/guesses a displayed code and confirms it from their own patient
  account first could bind the watch to their account; when the watch polls,
  it would receive a token bound to that attacker account. Mitigations:
  short TTL, rate limits, code only shown on the wrist, single-use. Residual
  risk is accepted and listed in section 9.
- **Revocation.** `DELETE /devices/{device_id}` removes the `devices` row and
  cascades `watch_sources` and `ciq_device_tokens` (and the endpoint explicitly
  clears token rows in the same transaction); every later `/ciq/*` request
  with that token returns `401`. The watch clears stored credentials on 401
  and returns to pairing. Removing Garmin source keeps today's key-clearing
  side effect. If the patient is deleted, `users` cascade removes devices and
  tokens.
- **Token in the JSON body rationale.** The watch's working request shape is a
  Dictionary in `parameters` with a JSON `Content-Type` header; `:body` is
  ignored on CIQ 5.2.0 (`connectiq/collector/README.md:23-32`, `:266-272`).
  The existing wire contract already carries `token` in the JSON body
  (`collector README:213-231`; `api/ciq.py:171-177`), and the bridge accepts
  body token or Bearer. Keeping the body field avoids adding a new header
  path to the watch transport; Bearer stays for tests/app clients. Tokens
  must not be put in query strings (URLs are logged; same rule as
  `api/main.py:239-244`).
- **No secret logging.** Watch logs record only state/status (`PAIRREQ
  exp=600`, `PAIRCLM code=200`, `PAIRED`), never the code or token; server
  logs never include the token, code hash is used only as a DB key.
- **Time/TTL.** Server uses DB/Python UTC (`NOW()` / `datetime.now(UTC)`);
  the watch receives `expiresInSeconds` and counts down with its monotonic
  timer (`System.getTimer()`), never trusting the watch wall clock.
- **Device id uniqueness.** Server mints `ciq-<uuid4>` at request time; the
  old shared default `venu3-ciq-001` is never minted in the new flow, so no
  `devices` PK collision or cross-patient 409 can occur.

### 5.5 Watch app state machine (Monkey C -- owner-side)

Monkey C work in this phase; note the staffing gap: **no specialist owns
`connectiq/`** (design note section 6, `docs/design/ciq-venu3-live-source.md:287-306`).
It is owner/user-side or an explicit scope extension for backend-dev; the
backend wire contract and tests are the review gate.

**State machine** (inside `CollectorView.mc`, no new manifest permissions --
`Communications` already declared, `manifest.xml:7-11`):

```
BOOT
  | load credentials: Storage ciq_* keys, else legacy Properties
  | (token+deviceId+endpoint present?) --yes--> COLLECTING (legacy-compatible)
  | --no--> PAIR_REQUEST
PAIR_REQUEST
  | POST apiBase + "/ciq/pair/request" (Dictionary parameters, JSON header)
  | 200 -> store code in memory + expiry from expiresInSeconds -> PAIR_WAIT
  | failure/non-200 -> show PAIR ERR; retry with 30 s backoff
PAIR_WAIT
  | screen: code XXXX-XXXX + countdown + "enter in app"
  | every 5 s: POST apiBase + "/ciq/pair/claim" {"code": code}
  | 202 pending -> keep waiting (respect 429 retryAfterSeconds)
  | 200 claimed -> persist ciq_token/ciq_device_id/ciq_endpoint/
  |                ciq_session_endpoint to Application.Storage -> COLLECTING
  | 404/410 -> log PAIREXP; after short delay -> PAIR_REQUEST (new code)
  | network/non-200 -> backoff 10-30 s, keep code until local expiry
  | local expiry -> PAIREXP -> PAIR_REQUEST
COLLECTING
  | existing 1-min aggregation, queue and uploader (unchanged)
  | upload response 401 -> log PAIRREVOKE; clear ciq_* Storage; drop
  |   pending rows; go to PAIR_REQUEST
  | 200/429/503/network -> existing retry/backoff behavior unchanged
```

**Collector changes (small, bounded):**

1. **Credential precedence:** read `Application.Storage` keys
   `ciq_token`, `ciq_device_id`, `ciq_endpoint`, `ciq_session_endpoint`
   first; if absent, fall back to the existing app properties `token`,
   `deviceId`, `endpoint`, `sessionEndpoint` (`CollectorView.mc:445-500`).
   If neither yields token+deviceId, enter pairing mode. Legacy `.SET`
   provisioning therefore keeps working; a fresh watch pairs.
2. **Pairing calls:** reuse the proven request shape -- Dictionary in
   `parameters`, `:headers {"Content-Type" => REQUEST_CONTENT_TYPE_JSON}`,
   `:responseType` JSON, no `:body` (`CollectorView.mc:359-370`). Keep one
   request in flight; add pairing kinds to the existing `_inFlightKind`
   handling (`:390-424`) rather than opening a second request path. Parse
   response Dictionary: `code`, `expiresInSeconds`, `status`, `deviceId`,
   `token`, `endpoint`, `sessionEndpoint`.
3. **Storage and start:** on claim 200 write the four `ciq_*` Storage keys,
   replace endpoints/deviceId/token used by `_finalizeEpoch` and
   `_sessionParams` (`:214-230`, `:324-338`), call `_enqueueSessionStart()`
   and let collection continue. The sensor listener is already registered in
   `CollectorApp.mc:15-31`; reset the epoch accumulators when entering
   `COLLECTING` after pairing.
4. **Screen:** extend `onUpdate` line list (`:528-544`): pairing states show
   `SLEEP COLLECTOR`, `PAIR WATCH`, `CODE XXXX-XXXX`, `expires M:SS`,
   `enter in app`, state line (`waiting...`, `PAIR ERR`, `CODE EXPIRED`);
   collecting state keeps today's 7-line display. Use `FONT_XTINY` first;
   verify legibility on the Venu 3 (open question 2).
5. **Logs:** `PAIRREQ exp=600`, `PAIRCLM code=<c>`, `PAIRED`,
   `PAIREXP`, `PAIRREVOKE` -- never the code or token. Device log is 5 KiB
   rotating (`connectiq/collector/README.md:99-102`, `:194-207`), so keep
   lines compact.
6. **Defaults:** `resources.xml` adds `apiBase` property (production HTTPS
   base, default set in Phase 4) and changes `deviceId` default to empty
   string; `token` default stays empty. Existing `endpoint`/
   `sessionEndpoint` properties stay for legacy provisioning/settings. Delete
   `GARMIN/APPS/SETTINGS/SleepCollector.SET` (or clear its old
   `venu3-ciq-001`/JWT values) when moving a development watch to the new
   flow -- persisted props override new defaults
   (`connectiq/collector/README.md:118-121`). `deploy/ciq-provision.py` can
   later gain an optional `--api-base` flag (or owner can set `apiBase` via
   settings) for staging validation without a rebuild; the pairing response
   returns same-host endpoints, so staging tunnels do not require a rebuild.

**Staffing flag:** the Monkey C collector edit is unowned in the standard
roster. Options from the CIQ note remain: owner-authored (recommended, owner
has the watch/toolchain; reviewed against this contract) or explicit scope
extension to backend-dev; it cannot be silently assigned to app-dev (Expo
does not cover Monkey C).

### 5.6 App UI changes (app/ -- app-dev)

**Patient DeviceScreen (`app/screens/DeviceScreen.js`)**

- `fetchDevices()` (`app/auth/apiAuth.js:411-415`) returns the new object
  shape `{devices, watches}` (it is called only from
  `DeviceScreen.js:141`); missing `watches` falls back to `[]` for an older
  API.
- Render **one card per watch** in `watches`: title
  `watch.display_name || 'My watch'`; each `source` as a sub-row with label:
  - `garmin_connect` -> "Garmin Connect -- nightly recorded" (optionally
    append existing `garminStatus.last_fetch_status` text via
    `formatGarminFetchStatus`, `DeviceScreen.js:41-50`);
  - `connect_iq` -> "Connect IQ -- live relay".
  - Per-source **Remove** button calls existing `deleteDevice(source.device_id)`
    (`apiAuth.js:437-442`); keep existing notice/error behavior. Deleting the
    last source removes the watch server-side.
- `devices` entries not referenced by any watch source render as before
  under an "Other devices" section (simulated bands, legacy manual binds),
  using the existing `DeviceRow` (`DeviceScreen.js:75-111`, `:452-462`).
- **Connect cards are no longer gated on an empty device list.** Replace
  `showConnectOptions = devicesLoaded && devices.length === 0`
  (`DeviceScreen.js:339`) with `devicesLoaded` so the cards render after load
  regardless of existing watches. Add a new **"Add Connect IQ watch"** card
  with a code input (`autoCapitalize="characters"`, placeholder `XXXX-XXXX`)
  and a "Pair watch" button -> new `confirmCiqPairing(code)` in
  `apiAuth.js` (`POST /ciq/pair/confirm`, body `{code}`, Bearer via
  `authedFetch`, `apiAuth.js:351-385`). Hint: "Open Sleep Collector on the
  watch and enter the code shown on its screen." On success show notice
  ("Watch paired -- waiting for the watch to claim") and reload
  `fetchDevices()`. Error text comes through `authedFetch`'s `detail`
  handling (`apiAuth.js:368-372`): 404/409/410/429 surface verbatim.
- Keep the existing Garmin Connect card and simulated-band bind form in the
  same always-visible connect area (or the bind form under a "Demo band"
  heading); Garmin save already reloads devices/status
  (`DeviceScreen.js:254-282`).

**Doctor detail (`app/screens/doctor/PatientDetailScreen.js`)**

- Chips at `:284-294`: if `patient.watches` is present and non-empty, map one
  chip per watch (`watch.display_name || 'Watch'`); otherwise fall back to
  the existing `patient.devices` mapping (`d.display_name || d.device_id`).
  Keep flat `patient.devices` for live mapping/`PatientListScreen`
  (`PatientDetailScreen.js:429`, `rosterLive.js:17-37`,
  `PatientListScreen.js:63,108-109`, `DoctorAlertsScreen.js:35`,
  `alertHistory.js:35`) -- do not replace those consumers.

### 5.7 Ingest impact

**Zero changes.** `devices` keeps its columns/PK (`postgres/init/01_schema.sql:56-61`);
the bridge and publisher payloads do not change; the worker continues
resolving via `patient_for_device`/`resolve_session_patient`
(`ingest/db.py:62-76`, `ingest/worker.py:287-320`). New `ciq-<uuid4>` ids are
ordinary `devices` rows; `watch_sources` is read/written only by the API.
`ingest/db.py:ensure_registry` (`:42-59`) stays untouched. Existing tests
`tests/test_ingest_worker.py` and `tests/test_dual_stream.py` guard this.

### 5.8 Garmin Connect path impact

- **No change to `garmin/patient_job.py`** in the recommended plan: it keeps
  publishing `garmin-<patient_uuid>` (`garmin/patient_job.py:39-40`,
  `:111-113`, `:289-306`) and upserting the `devices` row (`:251-268`,
  `:423-433`). `garmin_keys` and its status fields are untouched.
- New attachment is API-side: `PUT /garmin/key` calls
  `ensure_watch_source(patient_id, "garmin_connect", device_id)`, and the
  startup backfill (section 6) attaches existing Garmin rows. If a direct
  job run ever creates a Garmin row without a watch source, it still ingests
  correctly (grouping only); the next API start or key save self-heals it.
  A tiny self-heal inside `PostgresKeyStore.bind_garmin_device` is an
  optional Phase 2b owned by qos-sim-dev (see section 8); not required for
  correctness.
- The nightly job's existing tests remain unchanged unless Phase 2b is
  approved.

## 6. Backward compatibility and staging data backfill

**Compatibility matrix**

| Client / path | Behavior after this design |
|---|---|
| Old app build | `GET /devices` still returns the same flat `devices` array; `GET /patients` keeps `devices`; `POST /devices/bind`, `DELETE /devices/{id}`, `PUT /garmin/key` request/response shapes unchanged. Old UI keeps showing two flat rows; no crash. |
| Legacy collector + `deploy/ciq-provision.py` | `.SET` properties (`endpoint`, `sessionEndpoint`, `deviceId`, `token`=patient JWT) still read; bridge accepts patient JWT via body/Bearer exactly as today (`api/ciq.py:171-204`); device bound via `/devices/bind`; device id `venu3-ciq-001` still works on staging until removed. |
| New app + old API | `body.watches` absent -> `[]`; app falls back to flat devices rendering. |
| New API + old app/doctor build | Extra JSON keys ignored; no existing field renamed or removed. |
| Ingest worker | Unchanged; `devices` unchanged; unknown/unbound warning behavior unchanged. |

**Backfill in `api/db.py:ensure_setup()` (idempotent, runs on every API
start after DDL; no ingest dependency):**

1. For each `devices` row with `device_id LIKE 'garmin-%'` and no
   `watch_sources` row: attach as `garmin_connect` to the patient's existing
   watch lacking a `garmin_connect` source if one exists, otherwise create a
   new `watches` row for that patient and attach. `watches.display_name`
   stays NULL (app renders "My watch"); existing `devices.display_name`
   (`Garmin Connect`) is untouched.
2. For the known legacy CIQ default `device_id = 'venu3-ciq-001'` with no
   `watch_sources` row: attach as `connect_iq` to that patient's existing
   watch lacking a `connect_iq` source, otherwise create a watch and attach.
   (For patient2, pass 1 creates the watch and pass 2 attaches the second
   source -> one watch card with two source labels.)
3. All other pre-existing rows (`sleepband-001`, `venu3-001`, custom binds)
   get no watch source and remain visible as legacy "Other devices"; nothing
   is deleted or re-bound.
4. Re-running startup finds the `watch_sources` rows and is a no-op; every
   insert is `WHERE NOT EXISTS`/idempotent under the unique keys.

**Staging migration notes**

- After deploying the API, verify patient2:
  `GET /devices` returns one watch with `garmin_connect` + `connect_iq`
  sources (and flat `devices` still has both rows).
- `venu3-ciq-001` has no device token yet; its `.SET`-provisioned JWT keeps
  working until its 12 h expiry. To move the physical watch to the new flow:
  delete `GARMIN/APPS/SETTINGS/SleepCollector.SET` (clears the legacy
  `token`/`deviceId` properties; `_refreshToken` then clears the mirrored
  Storage token, `CollectorView.mc:478-500`), install the updated collector
  PRG, open the app and pair via the on-screen code. No staging sessions or
  readings were attributed through watch tables before, so nothing else
  migrates.
- `deploy/ciq-provision.py` remains for staging fallback; do not use it to
  provision production watches (its default `venu3-ciq-001` is the collision
  this design removes). An optional small cleanup (require explicit
  `--device-id` or add `--api-base`) can ride in Phase 4/5.

## 7. Test plan and acceptance evidence

DB-backed tests self-skip when local Postgres is unreachable
(`tests/conftest.py:1-11`, `docs/DEMO_SETUP.md:591`); acceptance evidence must
come from a run with Postgres up and **0 skipped** for the DB-backed files.
Offline tests follow `tests/test_ciq_bridge.py:1-7` (TestClient without
lifespan context, monkeypatched DB/publish). There is no automated test
runner for the Expo app (`app/package.json:5-10`) and no pytest harness for
Monkey C (`docs/design/ciq-venu3-live-source.md:221-224`); those layers use
the on-device/manual checklist with recorded evidence.

**Backend (api/ + postgres/)**

- New `tests/test_ciq_pairing.py` (offline + DB-backed sections):
  - code format: 8 symbols, alphabet excludes ambiguous chars, normalization
    (case/hyphen), TTL 10 min, confirm extends claim window, `expiresInSeconds`
    returned;
  - request endpoint: 200 shape, validation, rate limit 429, global pending
    cap;
  - claim: 202 pending, 200 claimed once with token/deviceId/endpoint/
    sessionEndpoint, replay 410, unknown 404, expired 410, poll-too-fast 429,
    single-use atomicity;
  - confirm: 401/403 auth gates, unknown 404, expired 410, other-patient 409,
    same-patient idempotent 200, creates exactly one watch + device row +
    `connect_iq` source with server-minted `ciq-<uuid4>`;
  - hashes only: assert stored `code_hash`/`token_hash` == SHA-256 of the
    plaintext and no plaintext column exists; assert claim response token
    matches stored hash.
- Extend `tests/test_ciq_bridge.py`: device token accepted for `/ciq/reading`
  and `/ciq/session`; revoked/deleted token 401; token `deviceId` mismatch
  403; device token cannot call `/auth/*`; legacy patient JWT path unchanged
  (all existing auth/bind/rate/tier/QoS tests stay green).
- Extend `tests/test_api_devices.py` / `tests/test_api_garmin.py` /
  `tests/test_api_patients.py`:
  - `GET /devices` additive `watches` shape, flat `devices` unchanged;
  - `PUT /garmin/key` attaches `garmin_connect` source to sole watch /
    creates watch; re-save idempotent;
  - `DELETE /devices/{id}` revokes CIQ tokens (401 after), prunes emptied
    watch, keeps Garmin key clearing semantics;
  - `GET /patients` additive `watches`, existing fields untouched;
  - backfill test: seed legacy `garmin-<uuid>` + `venu3-ciq-001` rows,
    run `ensure_setup` twice -> one watch, two sources, no duplicates;
  - direct check that unknown/legacy rows remain unmapped.
- Regression untouched: `tests/test_garmin_patient_job.py`,
  `tests/test_dual_stream.py`, `tests/test_device_registry.py`,
  `tests/test_ciq_provision.py`, `tests/test_ingest_worker.py`.
- Exact commands:
  ```bash
  .venv-dev/bin/python -m pytest tests/test_ciq_pairing.py tests/test_ciq_bridge.py tests/test_api_devices.py tests/test_api_garmin.py tests/test_api_patients.py tests/test_garmin_patient_job.py tests/test_dual_stream.py tests/test_device_registry.py tests/test_ciq_provision.py -q
  .venv-dev/bin/python -m pytest tests/ benchmark/tests/ ai/tests/ -q
  ruff check api ingest publisher garmin tests
  ```
  (Standing sweep per `docs/DEMO_SETUP.md:761-767` and
  `docs/design/real-use-hardening.md:19`; the current baseline is 619 passed,
  `docs/design/ciq-venu3-live-source.md:497-498`.)
- Evidence expected: pytest summary line with counts and `0 skipped` for
  DB-backed runs; `git diff --name-only` shows no change to locked files;
  SQL check of backfill:
  ```sql
  SELECT w.watch_id, w.display_name, ws.kind, ws.device_id
  FROM watches w JOIN watch_sources ws USING (watch_id)
  WHERE w.patient_id = '00000000-0000-0000-0000-000000000004';
  ```
  -> two rows (`garmin_connect`, `connect_iq`) sharing one `watch_id`.

**App (app/ -- manual, no JS test harness)**

- Manual Expo checklist added to `docs/DEVICE_TESTING.md` (existing
  on-device checklist style):
  - fresh patient: no devices -> "Add Connect IQ watch" card visible;
  - after pairing (simulated via API/curl or the real watch), one watch card
    with two source rows; remove each source separately; Garmin key save
    attaches to the existing watch rather than adding a second watch;
  - `showConnectOptions` regression: cards remain visible with a watch
    present; legacy `devices` still appear under "Other devices";
  - doctor detail: one chip per watch; old-API fallback still renders chips
    from `patient.devices`; live mapping is unaffected.
- Evidence: screenshots (patient DeviceScreen, doctor PatientDetailScreen)
  plus checklist checkmarks recorded after deploy.

**Watch (Monkey C -- owner-side)**

- Build with `connectiq/collector/README.md:65-87`:
  ```bash
  export CIQ_SDK="$HOME/.Garmin/ConnectIQ/Sdks/connectiq-sdk-lin-9.3.1-2026-12-07-7ab200325"
  export CIQ_KEY="$HOME/connectiq-keys/developer_key.der"
  mkdir -p connectiq/collector/bin
  "$CIQ_SDK/bin/monkeyc" -f connectiq/collector/monkey.jungle -d venu3 \
    -o connectiq/collector/bin/SleepCollector.prg -y "$CIQ_KEY" -w
  ```
- On-device acceptance (redacted evidence into a design-note results
  appendix): fresh watch (delete `.SET`) shows a code; app confirm; watch log
  shows `PAIRREQ` -> `PAIRCLM code=202` -> `PAIRCLM code=200` -> `PAIRED` ->
  `POST seq=1 code=200`; 401 path shows `PAIRREVOKE` and a new code after
  source removal in the app; legacy `.SET`-provisioned watch still uploads
  (backward compatibility). Verify code legibility and expiry countdown on
  Venu 3. **Results: A4 passed 2026-12-31 — see §10.**

## 8. Phased implementation and specialist mapping

Every phase is independently shippable; no phase touches locked files. The
Monkey C collector is **unowned in the standard roster**
(`docs/design/ciq-venu3-live-source.md:287-306`) -- flagged for owner/user or
explicit-scope assignment; it cannot be delegated to app-dev as normal work.

| Phase | Specialist | Scope / files | Deliverable | Depends on / shippable when |
|---|---|---|---|---|
| **1 -- Unified watch model + backfill** | backend-dev | `postgres/init/01_schema.sql`, `api/db.py` (`ensure_setup`), `api/main.py` (`GET /devices`, `GET /patients`, `PUT /garmin/key`, `DELETE /devices/{id}`), tests `test_api_devices.py`, `test_api_garmin.py`, `test_api_patients.py` | Additive `watches`/`watch_sources` schema + idempotent startup backfill; additive `watches` in `GET /devices`/`GET /patients`; Garmin source attach; delete cleanup. | Independently shippable API-only: old app/old doctor layouts keep working; flat `devices` unchanged; no pairing yet. |
| **2 -- Pairing endpoints + device tokens** | backend-dev | `postgres/init/01_schema.sql`, `api/db.py`, `api/ciq.py` (pair endpoints + `_authenticate_ciq`), `api/main.py` (router/docs), optional `api/config.py` (`CIQ_PUBLIC_BASE_URL`), tests `test_ciq_pairing.py`, `test_ciq_bridge.py` | `watches`/`watch_sources` + `ciq_pairing_requests` + `ciq_device_tokens`; 3 pairing endpoints; token auth alongside JWT; revoke on delete; rate limits; hashing. | Depends Phase 1; shippable API-only with legacy JWT path unchanged; endpoints dormant until app/watch use them. |
| **2b -- Optional Garmin self-heal** | qos-sim-dev (only if approved) | `garmin/patient_job.py` `PostgresKeyStore.bind_garmin_device` (+ `tests/test_garmin_patient_job.py`) | Self-heal attach `garmin_connect` source on direct job bind. **Not planned by default** -- API key-save hook + backfill is sufficient; if backend-dev finds a gap, qos-sim-dev owns this small Python change and its tests. Otherwise qos-sim-dev is not required to touch code; review `test_garmin_patient_job.py`/`test_dual_stream.py` regression. | Optional; Phase 1 API hook must exist first. |
| **3 -- App UI** | app-dev | `app/auth/apiAuth.js` (`fetchDevices` shape + `confirmCiqPairing`), `app/screens/DeviceScreen.js`, `app/screens/doctor/PatientDetailScreen.js`; `docs/DEVICE_TESTING.md` checklist | Unified watch cards + source labels, per-source remove, always-visible connect cards incl. Connect IQ code input, doctor one-chip-per-watch with fallback; manual evidence. | Depends Phases 1-2 endpoints deployed; shippable as an app update (graceful when API lacks `watches`). |
| **4 -- Collector pairing + defaults** | **unowned Monkey C -- owner/user-side (or explicit backend-dev scope extension)**; optional `deploy/ciq-provision.py` cleanup backend-dev | `connectiq/collector/resources/resources.xml` (`apiBase`, empty `deviceId` default, settings entry), `connectiq/collector/source/CollectorView.mc` (state machine, storage keys, 401 handling, screen), `connectiq/collector/README.md` (section 7 update likely Phase 5) | Updated `SleepCollector.prg` with pairing state machine; on-device acceptance evidence; legacy `.SET` path still works. | Depends Phase 2 endpoints; separately shippable as a sideloaded PRG; build/sideload/device run is owner-side. |
| **5 -- Docs + honesty + QA pass** | fyp-doc-reviewer (qa-tester verification pass if assigned) | `docs/AUTH_API.md`, `docs/DATABASE.md`, `docs/DATA_MODEL.md`, `docs/DEMO_SETUP.md` section 7.5, `docs/PROJECT_OVERVIEW.md`, `docs/ARCHITECTURE.md`, `docs/NFR_EVIDENCE.md` (honesty wording if touched), `connectiq/collector/README.md` | Document endpoints, schema tables/backfill, pairing runbook (incl. deleting `.SET` for migration), updated test counts and CIQ honesty wording; verify no overclaim wording and locked files untouched. | Runs after the phase(s) it documents; can be done per phase incrementally. |

Each phase's acceptance is its own pytest/checklist evidence (section 7); the
only cross-phase rule is that Phase 1/2 ship first so the app and watch have
stable endpoints, and Phase 4's owner-side work never blocks the recorded
dual-stream demo path.

## 9. Open questions and risks

| # | Question / risk | Impact | Proposed default / mitigation |
|---|---|---|---|
| 1 | **Garmin Connect Mobile proxy behavior and source IP.** All watch traffic is proxied through the phone/Garmin Connect Mobile; request pacing/limits, timeouts and the egress IP seen by the API are not measured for pairing polls (5 s poll for up to 10 min = up to ~120 HTTPS requests per pairing attempt). Per-IP rate-limit keys may be shared if Garmin relays requests. | Could throttle all watches behind one IP, delay claim, or drain battery during pairing. | Poll slowly (5 s; fall back to 10 s/backoff on errors), rely primarily on per-code limits/state. **On-device 2026-12-31:** 5 s claim polling through Garmin Connect Mobile returned `202` ×3 then `200`, and uploads returned `200` (provider latency 1.2–2.5 s) with no throttling on one watch; egress IP and multi-watch pacing remain unmeasured — keep the single-API-process rate-limit assumption. |
| 2 | **Code legibility on the Venu 3 screen.** Current UI uses `FONT_XTINY` in 7 lines (`CollectorView.mc:528-544`); `XXXX-XXXX` + countdown + hint must be readable at wrist distance. | UX/demo failure if code misread. | **RESOLVED on-device 2026-12-31:** the 8-character `XXXX-XXXX` code was readable at wrist distance (owner read and entered it); the screen showed `SLEEP COLLECTOR / PAIR WATCH / CODE XXXX-XXXX / expires M:SS / enter in app / waiting...` (§10). |
| 3 | **Stale `.SET` properties override new defaults.** An existing watch has `deviceId=venu3-ciq-001` and a 12 h JWT persisted in `.SET`; new `resources.xml` defaults do not apply until `.SET` is deleted (`collector README:118-121`). | Old-provisioned watch would keep legacy path and never enter pairing, especially after JWT expiry (401 loop unless new code handles it). | Document deleting `.SET` as the migration step; new collector treats upload 401 as "clear ciq_* and pair" (legacy property token remains user-managed). **Implemented 2026-12-31:** boot guard requires token + deviceId + endpoint (else pairing) and standalone `ciq-provision.py --api-base` writes a pairing-only `.SET`; the staging watch was migrated by clearing `.SET` and pairing (`.env.development` `CIQ_PUBLIC_BASE_URL` set — see #5). |
| 4 | **Unauthenticated pairing endpoints abuse / code hijack.** No auth is possible before pairing; `POST /ciq/pair/request` can be spammed; a guessed/observed code could be confirmed by another patient before the owner (attribution hijack). | Resource spam; mis-bound watch; data attributed to wrong account. | Short TTL (10 min), 40-bit code, single-use claim, rate limits + global pending cap, no secrets in logs; residual hijack risk accepted with watch-side code display only. Optional 10/12-symbol code if owner wants stronger parity with doctor codes. |
| 5 | **Stable HTTPS production host.** Staging is an ephemeral quick tunnel (`docs/design/ciq-venu3-live-source.md:556-575`); Garmin Connect Mobile needs a stable HTTPS URL trusted by the phone. | Pairing/upload needs rebuild or property change when host changes. | Compile production `apiBase` default in `resources.xml` once the deployment host is fixed; server returns same-origin `endpoint`/`sessionEndpoint`; staging overrides via property (standalone `ciq-provision.py --api-base` pairing-only `.SET`). **Staging finding 2026-12-31:** behind cloudflared, uvicorn does not trust the forwarded proto, so the claim response returned `http://…` endpoints until `CIQ_PUBLIC_BASE_URL=https://files-discretion-scsi-staying.trycloudflare.com` was set in staging `.env.development` (then `https://<host>/ciq/reading` + `/ciq/session`). Open: which production host/domain (owner/deploy decision). |
| 6 | **Confirm/claim window edge.** Confirm near the 10-min expiry could leave too little time for the watch poll. | Watch gets expired before claiming; user retries. | On confirm, server extends `expires_at` to at least `confirmed_at + 5 min`; watch auto-requests a new code on `410`; document retry. |
| 7 | **Multi-watch Garmin attach ambiguity.** `PUT /garmin/key` has one patient-level key (`garmin_keys` PK patient_id) but a patient may have multiple watches after this model. | Garmin source could attach to the "wrong" watch card. | Attach to the patient's sole watch; if none create one; if multiple, attach to the oldest/only watch without `garmin_connect` (proposed; confirm with owner). Only staging patient2 currently has one watch. |
| 8 | **Token lifetime / rotation.** Long-lived token has no expiry; watch loss relies on app removal; no rotation UI. | Stolen watch token valid until source removal. | Revoke via delete in app (cascades/401); list as future work; optional `revoked_at` kept for audit. **Verified on-device 2026-12-31:** `DELETE /devices/ciq-<uuid>` → next session POST `401` → watch clears `ciq_*` and re-pairs. Owner confirm no expiry policy needed for FYP. |
| 9 | **CIQ distribution remains sideload.** Pairing does not add Garmin store distribution; owner still builds with the CIQ SDK and sideloads the PRG; production default host changes require rebuild/re-sideload. | Operational step for any host/collector change; no self-service patient install. | Accepted as existing CIQ constraint (`docs/design/ciq-venu3-live-source.md:139-140`); document build/sideload in README. |
| 10 | **In-process rate limiting assumes one API process.** Buckets like `_last_accepted_at` (`api/ciq.py:83-87`) are per process; multi-worker deployment weakens per-IP/poll limits. | Brute-force/poll limits weaker under multi-worker. | Current stack runs one API process; document assumption and keep DB `status`/TTL as the durable guard; move buckets to DB/REDIS only if deployment scales. |
| 11 | **Legacy JWT-on-watch deprecation.** Staging `.SET` still stores a 12 h patient JWT; new path removes it. | Transitional credential remains until staging is migrated. | Keep legacy accepted for staging/backward compat (requirement R3); mark staging-only and retire after the watch/app migration is proven; owner to confirm timeline. **2026-12-31:** the staging Venu 3 is now on the paired flow (device `ciq-…`, token in `Application.Storage`; legacy `.SET` path untouched for backward compatibility). |
| 12 | **Pairing code tests and app/watch coverage.** No JS test runner (`app/package.json:5-10`) or Monkey C pytest harness; DB tests skip without Postgres. | Regressions in UI/watch could pass automated sweep silently. | Manual/on-device checklists with screenshots/logs; acceptance runs must show `0 skipped` with local Postgres and explicit owner-signed device evidence. **2026-12-31:** A4 on-device evidence recorded in §10 (redacted log lines, local-only copy); DB sweep 713 passed / 0 skipped; app-side screenshot checklist items remain manual (`docs/DEVICE_TESTING.md` §K). |

## 10. On-device acceptance results (2026-12-31) — A4 passed

Redacted evidence from the Venu 3 run against staging on 2026-12-31
(~15:11–15:22 UTC). Raw device-log copies kept local-only (not committed —
contain biometrics): `/tmp/opencode/sleepcollector-device-log-2319.txt`
(first pairing + upload) and the final copy
`/tmp/opencode/sleepcollector-device-log-final-2328.txt` (adds the
revoke → re-pair sequence).
Transport framing is unchanged: the watch never speaks MQTT, the
watch→phone→HTTPS leg is **outside the MQTT QoS evaluation**, rows are
`event = unlabeled` (no live apnea claim, no QoS guarantee on the watch leg),
and the recorded-night dual-stream replay remains the demo backbone/fallback.

**Pairing + upload (first try after the `25cd35f` fix).** Device-log sequence
(rows redacted to window-level facts):

```
PAIRREQ exp=600
PAIRCLM code=202   (×3, 5 s poll)
PAIRCLM code=200
PAIRED
SESSSTART
ACCOK t=1s n=25
SESSPOST event=start code=200 ms=1228
RROK t=3s n=1
ROW t=60s seq=1 spo2=93.0s hr=66.3s hrv=40.1s mo=0.02s
POST seq=1 code=200 ms=1801          (seq 2..7 likewise code=200)
SESSEND sent=7
SESSIONEND sent=7 pending=1
```

**Staging data (patient2 `…0004`).** Device
`ciq-0bd32fed-6060-42a9-b2ae-6966133633d8` attached as a `connect_iq` source
to the existing unified watch `5c2ec0d1-bde0-4d2b-827a-12dabd4feb14` alongside
`garmin_connect:garmin-…0004` (one watch card, two sources). Session
`7c671049-bffa-554d-9173-beb0eae6e85f`, 15:11:51→15:19:51 UTC, 7 readings
(`Important` / QoS 1, SpO2 93, HR ~66–73, HRV 40–82), 3 Important alerts
persisted; tier/QoS classified server-side by `publisher/tier_rules.py`.

**Revoke → re-pair (confirmed device-side in the final log).**
`DELETE /devices/ciq-0bd32fed…` →
`{"removed":true,"garmin_key_cleared":false}`; the final device log
(`/tmp/opencode/sleepcollector-device-log-final-2328.txt`) shows:

```
SESSSTART
SESSPOST event=start code=401 ms=948
PAIRREVOKE
(pairing screen / new code)
PAIRREQ exp=600
PAIRCLM code=202   (×2)
PAIRCLM code=200
PAIRED
SESSSTART
SESSPOST event=start code=200 ms=1345
ROW/POST seq=1..7 code=200          (×7)
SESSEND sent=7
SESSPOST event=end code=-104 ms=1
SESSIONEND sent=7 pending=1
```

The watch's next `POST /ciq/session` got `401` (revoked token rejected), it
cleared its `ciq_*` storage and showed a new code (`PAIRREQ exp=600`); after
the app confirm it claimed (`202` ×2 → `200`), logged `PAIRED`, started a new
session (`SESSPOST event=start code=200 ms=1345`) and uploaded 7 rows under
the new device `ciq-b093cad7-654f-4b4a-b335-c3a1c0d8b7c9` (reading `seq=1` at
15:21:18 UTC; same watch, `connect_iq` source re-attached). Confirms the
`DELETE` revocation path and automatic re-pair on `401` device-side.

The run exited while the watch was plugged to USB, so the session end was not
flushed: `SESSPOST event=end code=-104 ms=1`, `SESSIONEND sent=7 pending=1`,
and staging session `9a0cb506-f052-5ee6-b016-ea9859bb6882` has 7 readings with
`ended_at` NULL — the documented early-exit caveat (`docs/DEMO_SETUP.md` §7.5
step 6), not a pairing/upload failure. The first-pairing log ended
`SESSEND sent=7`; the earlier pre-pairing log's `sent=0` was the same
`==`-on-Strings `_sent` bug fixed in `25cd35f`.

**Bug found and fixed (`25cd35f`).** In Monkey C, `==` on Strings is reference
equality, so the state machine's string comparisons
(`_mode == MODE_PAIR_REQUEST`, `kind == "row"`, `status == "claimed"`, etc.)
silently evaluated false — the watch sat on the pairing screen (`CODE --`),
and the old collector's `SESSEND sent=0` after 187 uploads was the same
latent bug (the `_sent` counter only incremented when `kind == "row"` was
true). Fix: numeric mode enum (`MODE_COLLECTING=0`, `MODE_PAIR_REQUEST=1`,
`MODE_PAIR_WAIT=2`) plus 9 `.equals(...)` conversions
(`connectiq/collector/source/CollectorView.mc:27-29,354,391,451,471,476,483,497,583,850`).
Pre-device verification: the state machine was exercised in the Connect IQ
simulator (pair request → `202` polling) and the full pair/claim/session flow
in the simulator against staging through the tunnel before the watch retry;
the on-device run then passed first try.

**Legibility.** The 8-character `XXXX-XXXX` pairing code was readable on the
Venu 3 screen (owner read and entered it); the screen showed
`SLEEP COLLECTOR / PAIR WATCH / CODE XXXX-XXXX / expires M:SS / enter in app /
waiting...` — resolves §9 #2.

**Staging config learning.** Behind cloudflared, uvicorn does not trust the
forwarded proto, so the claim response returned `http://…` endpoints until
`CIQ_PUBLIC_BASE_URL=https://files-discretion-scsi-staying.trycloudflare.com`
was set in staging `.env.development`; the claim then returns
`https://<host>/ciq/reading` + `/ciq/session`.

**Diagnostics removed.** Pre-fix log lines `PAIRQ`/`PAIRK`/`BOOT`/`SHOW`/
`DRAW`/`TICK` were temporary diagnostics and were removed in `25cd35f`; the
documented log set is unchanged (`PAIRREQ exp=`, `PAIRCLM code=`, `PAIRED`,
`PAIREXP`, `PAIRREVOKE`, `PAIRERR ...`).

## Handoff

Design discussed and agreed in direction (owner, 2026-12-31): pairing-code
in-app onboarding (Option B) and the parent-watch + source model (Option D2).
No code, config, benchmark or locked file was changed by this note. Next step:
`fyp-manager` scope check, task breakdown and delegation per section 8 --
flagging Phase 4 (Monkey C collector) as unowned/owner-side or explicit-scope
work, and Phases 2b/9 decisions as owner questions.
