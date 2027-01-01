# Auth API (Login) Setup Guide

How the Expo app's login screen talks to PostgreSQL. This replaces the
client-side `mockAuth.js` (hardcoded credentials) with a real HTTP service
that bcrypt-verifies passwords and issues short-lived JWTs.

> **Quick runbook:** the README's [Run the Full Stack](../README.md#run-the-full-stack)
> section has the terminal-by-terminal version (the API is Terminal 3).
> Database schema details live in [`DATABASE.md`](DATABASE.md#users--login).

**Last updated:** 2027-01-01
**Branch:** `feature/day-scope-and-sleep-report` off `staging` @ `a70cb93` — patient-only `GET /readings/day` day summary + day-scoped Sleep report (on top of in-app Connect IQ pairing onboarding + unified watch/source device model, persisted latest-session load `GET /readings/latest`)

---

## System Overview

```
Expo app (app/auth/apiAuth.js)
      │  POST /auth/login {email, password}
      ▼
FastAPI  (api/main.py, host venv, :8000)
      │  bcrypt.checkpw(password, users.password_hash)
      ▼
PostgreSQL :5432  (sleep_monitor.users, doctor_patients, devices, watches, watch_sources, garmin_keys, ciq_pairing_requests, ciq_device_tokens)
```

The password is sent once per login as a JSON body; it is **never persisted**
— not in the database anyway (only the bcrypt hash is stored) and not by the
app — and the hash never leaves the server. On success the client gets the
user object, a **12-hour HS256 JWT** stored in encrypted native storage, and —
when `MQTT_AUTH_SECRET` is set — that account's **derived MQTT broker
credential** (`mqtt: {username, password}`; `null` on the anonymous local dev
broker). One precise exception to keep in mind: the *demo* password is also a
plaintext literal in the server-side seed list (`api/db.py`, `SEED_USERS`),
hashed on first startup; everything else acts on it only through bcrypt.

| File | Responsibility |
|---|---|
| `api/main.py` | FastAPI app — endpoints, CORS, lifespan setup, Garmin key encryption boundary |
| `api/db.py` | `users`, devices, unified watches/sources, roster, `garmin_keys`, CIQ pairing/token access layer; idempotent migrations + demo-user seeding |
| `api/ciq.py` | Connect IQ bridge + watch pairing endpoints (`/ciq/pair/*`, `/ciq/reading`, `/ciq/session`), device-token auth |
| `api/security.py` | bcrypt hash/verify, JWT create/decode |
| `api/mqtt_auth.py` | Per-account MQTT credential derivation + broker ACL generation (stdlib only; imported by the sync script and Python services) |
| `api/config.py` | Loads `.env.development` first; exposes `DATABASE_URL`, `JWT_SECRET` (enforced: ≥ 32 chars, no placeholders), `MQTT_AUTH_SECRET`, `GARMIN_KEY_ENC_KEY`, `CIQ_PUBLIC_BASE_URL`, `SEED_DEMO_USERS`, `GOOGLE_CLIENT_ID` |

---

## Quick Start

```bash
# 1. Python deps in the existing host venv (.venv-dev is already gitignored)
.venv-dev/bin/pip install -r api/requirements.txt

# 2. JWT secret — inspects ONLY the JWT_SECRET assignment value: replaces it
#    in place when empty or a known placeholder, appends when missing, and
#    leaves every other value (and line) untouched. Safe to re-run.
#    (MQTT_AUTH_SECRET + GARMIN_KEY_ENC_KEY are optional for local dev;
#     CIQ_PUBLIC_BASE_URL is optional too — empty uses the request origin.
#     On the container stack ./deploy/bootstrap.sh generates both secrets and
#     syncs the broker.)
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

# 3. Postgres must be up first (credentials are verified against it)
docker compose --env-file .env.development up -d

# 4. Run the API — from the repository root, bound to the LAN
.venv-dev/bin/uvicorn api.main:app --host 0.0.0.0 --port 8000
```

On startup the lifespan hook calls `ensure_setup()`: it adds the
`password_hash` column when missing (`ADD COLUMN IF NOT EXISTS`), creates
`devices`, `watches`, `watch_sources`, `garmin_keys`, `ciq_pairing_requests`
and `ciq_device_tokens` when missing and runs the idempotent legacy-watch
backfill (`api/db.py:92-249,672-722`), and seeds bcrypt hashes for the demo
users — **only when the stored hash is still empty**. Demo seeding is controlled by `SEED_DEMO_USERS` in
`.env.development` (default `true`; set `false` beyond the demo deployment
and provision accounts separately). Three consequences:

* The API must start **at least once** before anyone can log into a fresh
  database (SQL init intentionally stores no plaintext passwords).
* Restarting the API never resets a password changed later.
* `SEED_DEMO_USERS=false` skips demo account creation entirely — schema
  migration still runs.

---

## Endpoints

| Method | Path | Purpose |
|---|---|---|
| GET | `/auth/health` | Liveness probe |
| POST | `/auth/login` | Verify credentials, `{user, token, mqtt}` or 401 |
| GET | `/auth/mqtt-credentials` (any role) | Caller's derived MQTT credential `{mqtt: {username, password} \| null}` or 401 |
| GET | `/auth/verify` (Authorization: Bearer) | Decode/validate a JWT (claims echo or 401) |
| DELETE | `/auth/my-doctor` (patient) | Remove every doctor link for the caller (idempotent) — `{unlinked: true}` or 401/403 |
| GET | `/devices` (patient) | Caller's bound devices, oldest first, plus additive unified watch groups — `{devices: [{device_id, patient_id, display_name, created_at}], watches: [{watch_id, display_name, created_at, sources: [{kind, device_id, display_name, created_at}]}]}` or 401/403 |
| POST | `/devices/bind` (patient) | Bind (or rename) a device to the caller and attach it as a `demo_band` watch source — `{device}` or 401/403/409/422 |
| DELETE | `/devices/{device_id}` (patient) | Remove one of the caller's own devices — `{removed: true, garmin_key_cleared}` or 401/403/404; deleting `garmin-<patient_uuid>` also clears the caller's Garmin key; also revokes CIQ device tokens and prunes an emptied watch |
| GET | `/readings/latest` (patient) | Caller's newest reading-bearing session snapshot from Postgres — `{session: {...} \| null}` or 401/403 |
| GET | `/readings/day?from=<ISO>&to=<ISO>` (patient) | Caller's persisted readings and day aggregates in a tz-aware half-open `[from, to)` window (≤ 48 h) — `{window, stats, vitals, sessions, readings, truncated, totalReadings}` or 401/403/422 |
| PUT | `/garmin/key` (patient) | Save the caller's Garmin Personal API key encrypted at rest, auto-bind their `garmin-<patient_uuid>` device row and attach the `garmin_connect` watch source — `{configured, key_last4, expires_on, updated_at}` or 401/403/422/503 |
| GET | `/garmin/status` (patient) | Garmin key/fetch status without the key — `{configured, key_last4, expires_on, updated_at, last_fetch_at, last_fetch_night, last_fetch_status}` (`last_fetch_status` is `queued` right after a key save) or 401/403/503 |
| DELETE | `/garmin/key` (patient) | Remove the stored Garmin key (idempotent) — `{configured: false}` or 401/403/503 |
| POST | `/ciq/pair/request` (none — watch) | Mint a short watch pairing code — `{code: "XXXX-XXXX", expiresInSeconds: 600}` or 422/429 |
| POST | `/ciq/pair/claim` (pairing code in body) | Watch polls its code; once confirmed returns `{status: "claimed", deviceId, token, endpoint, sessionEndpoint}` (single-use) or 202 pending / 404/410/429 |
| POST | `/ciq/pair/confirm` (patient Bearer JWT) | Confirm the code shown on a watch — creates/attaches the watch + `devices` row + `connect_iq` source atomically, `{watch, deviceId}` or 401/403/404/409/410/422/429 |
| POST | `/ciq/reading` (device token or patient JWT) | Watch row → classify + MQTT publish — `{ok, tier, qos}` or 401/403/422/429/503 |
| POST | `/ciq/session` (device token or patient JWT) | Watch session start/end → MQTT publish — `{ok, event, qos}` or 401/403/422/503 |
| GET | `/admin/users` (admin) | Every account — id, name, email, role, created_at |
| POST | `/admin/users` (admin) | Provision an account with any role (admin included) |
| POST | `/admin/users/{id}/reset-password` (admin) | Set a new password for any account |
| DELETE | `/admin/users/{id}` (admin) | Hard-delete an account; dependent rows cascade — `{removed: true, user: {id, email, name, role}}` or 400 self-delete / 401/403/404 |
| GET | `/admin/health` (admin) | API + DB + broker status, last data received |
| GET | `/admin/qos-sessions` (admin) | Recent QoS delivery accounting (20 newest) |

### `POST /auth/login`

```bash
curl -s -X POST http://localhost:8000/auth/login \
  -H 'Content-Type: application/json' \
  -d '{"email":"patient@sleep.com","password":"1234"}'
```

Success (200):

```json
{"user":{"id":"00000000-0000-0000-0000-000000000002",
         "email":"patient@sleep.com","name":"Ali Hassan","role":"patient"},
 "token":"eyJhbGciOiJIUzI1NiIsInR5cCI6IkpXVCJ9.eyJzdWIiOiIwMDAwMDAwMC0wMDAwLTAwMDAtMDAwMC0wMDAwMDAwMDAwMDIiLCJyb2xlIjoicGF0aWVudCIs…",
 "mqtt":{"username":"p-00000000-0000-0000-0000-000000000002",
         "password":"<43-char unpadded base64url HMAC-SHA256>"}}
```

The `mqtt` block is the caller's own derived broker credential
(`api/main.py:213-228`, `api/mqtt_auth.py:48-67`): username is
`p-<patient_uuid>` / `d-<doctor_uuid>` / `a-<admin_uuid>` and the password is
unpadded base64url HMAC-SHA256(`MQTT_AUTH_SECRET`, username). When
`MQTT_AUTH_SECRET` is unset (anonymous local dev) the block is **`null`** and
the response shape stays stable. The same body is returned by
`POST /auth/register` and `POST /auth/google` (`api/main.py:334,352,408`).

Bad password (401): `{"detail":"Invalid email or password"}` — the same
message is returned for an unknown email, so the endpoint does not leak
which accounts exist.

### `GET /auth/mqtt-credentials`

Bearer, any role (`api/main.py:478-496`). Derives the credential from the
token's `role` + `sub` claims — used by the app on session restore and after
`MQTT_AUTH_SECRET` rotation; a token with an unusable role/sub gets 401.

```json
{"mqtt":{"username":"p-00000000-0000-0000-0000-000000000002","password":"…"}}
```

`{"mqtt": null}` when `MQTT_AUTH_SECRET` is unset. The server secret itself
never leaves the server; only the caller's derived credential is returned.

### Seeded accounts (in `users`, not in any client code)

| Email | Password | Role | user_id |
|---|---|---|---|
| `doctor@sleep.com` | `1234` | doctor | `00000000-0000-0000-0000-000000000001` |
| `patient@sleep.com` | `1234` | patient | `00000000-0000-0000-0000-000000000002` |
| `admin@sleep.com` | `1234` | admin | `00000000-0000-0000-0000-000000000003` |
| `patient2@sleep.com` | `1234` | patient | `00000000-0000-0000-0000-000000000004` |

Rows come from the server-side seed list (`api/db.py` `SEED_USERS`); a
fresh volume also gets the identity rows from
`postgres/init/01_schema.sql:213-217`. `patient2@sleep.com` (`Patient Two`)
is the second patient for the dual-stream Garmin Venu 3 replay
(`docs/DEMO_SETUP.md` §7.4): no physical profile (the doctor detail screen
shows `—`) and seeded unlinked, so it appears in `GET /patients` only after
`POST /auth/link-doctor`. Broker credentials for all four accounts are
derived at login / sync time (`docs/MQTT_SETUP.md` §6.1) — no MQTT password
is stored in `users`.

### `DELETE /auth/my-doctor`

Patient-only (`api/main.py:459-476`): doctor/admin callers get **403**
`Only patients unlink from a doctor`, and a missing/expired bearer or a valid
token whose `users` row was deleted gets **401** `Invalid or expired token`.
Deletes **every** `doctor_patients` row for the caller (`api/db.py:526-538`) —
a patient may be linked to several doctors and `GET /auth/my-doctor` only
reports the newest, so no stale link survives. Idempotent: an unlinked patient
or a repeat call still returns `200 {"unlinked": true}`. Other patients linked
to the same doctor keep their rows.

```bash
curl -s -X DELETE http://localhost:8000/auth/my-doctor \
  -H "Authorization: Bearer $PATIENT_TOKEN"
```

Response (200): `{"unlinked": true}`.

Broker ACLs are regenerated from `users` + `doctor_patients` by
`deploy/sync-mqtt-auth.sh` (`docs/MQTT_SETUP.md:407-410`); the endpoint does
not reload the broker — the same operational contract as
`POST /auth/link-doctor` (`api/main.py:464-466`). Run the sync afterwards for
the revoked link's ACL to drop. Covered by `tests/test_api_pairing.py:185-277`
(round trip, double unlink, multi-doctor unlink, co-patients untouched, 403
role gate, 401 bearer/deleted user row).

---

## Garmin Personal API key endpoints (patient only)

Per-patient Garmin keys for the nightly batch replay (`garmin/patient_job.py`;
design [`design/real-use-hardening.md`](design/real-use-hardening.md) §C).
Every `/garmin/*` endpoint requires a valid bearer (**401**), answers **403
`Only patients …`** for doctor/admin callers, and answers **503
`Garmin key storage not configured`** when `GARMIN_KEY_ENC_KEY` is unset or
malformed (`api/main.py:274-291`).

| Method | Path | Request | Response |
|---|---|---|---|
| `PUT` | `/garmin/key` | `{api_key: str (min 1, max 512), expires_on?: "YYYY-MM-DD"\|null}` | `200 {configured: true, key_last4, expires_on, updated_at}` — encrypts + upserts, sets `status='active'` and `last_fetch_status='queued'` (a re-save re-queues; `updated_at` bumped, `last_fetch_night` preserved; `api/db.py:1164-1199`), then auto-binds the caller's `garmin-<patient_uuid>` device (`Garmin Connect`) and attaches it as a `garmin_connect` watch source (`ensure_watch_source`, `api/main.py:640-641`) |
| `GET` | `/garmin/status` | — | `200 {configured, key_last4, expires_on, updated_at, last_fetch_at, last_fetch_night, last_fetch_status}`; `last_fetch_status` may be `"queued"` after a key save; `configured: false` with nulls when no row exists |
| `DELETE` | `/garmin/key` | — | `200 {configured: false}` (idempotent, deletes only the caller's row) |

- The API key is encrypted with `cryptography.fernet.Fernet` using
  `GARMIN_KEY_ENC_KEY` (urlsafe-base64 32 bytes; `api/config.py:45-47`) and
  stored in `garmin_keys.api_key_enc` (`api/db.py:1164-1199`). Only `key_last4`
  is kept for display; **the key is never returned, never logged, and never
  put in a URL** (`GET` deliberately never selects `api_key_enc`,
  `api/db.py:1202-1243`). Validation failures (empty/oversized key, bad
  `expires_on` date) are 422 (`api/main.py:198-200`, `tests/test_api_garmin.py`).
- Each patient can touch only their own row (`claims["sub"]`); admin/doctor
  have no endpoint to read any key (`api/main.py:617-667`).
- The host job records outcomes on `last_fetch_at` / `last_fetch_night` /
  `last_fetch_status` (`queued` is set by `PUT /garmin/key`, then the worker
  writes `ok | no_data | auth_failed | rate_limited | adapter_refused:<Class> |
  publish_failed`; `garmin/patient_job.py:135-150,270-286,289-443`);
  HTTP 401/403 flips `status` to `invalid` until the patient saves a key
  again, which resets it to `active` and re-queues the fetch. The
  every-minute `--queued` host cron (`docs/DEMO_SETUP.md` §6.2) consumes the
  `queued` flag (`garmin/patient_job.py:225-237,605-606`); `--queued --dry-run`
  leaves it `queued` (`:324-333,414-420`). The `--all` sweep runs at 07:17,
  09:17 and 12:17 `Asia/Kuala_Lumpur` (three morning retries, converted to
  server-local cron hours) and is date-idempotent: `list_due_keys(night)`
  selects `status='active' AND (last_fetch_night IS DISTINCT FROM <night> OR
  last_fetch_status IS DISTINCT FROM 'ok')` (`:70-71,207-223,607-608`), so it
  skips rows already `ok` for that night and retries `no_data`/failures/other
  nights; with nothing due it prints `no due garmin_keys rows for <night> —
  nothing to do` and exits 0 (`:613-618`). `--patient-id` is unchanged
  (`:599-604`).

---

## Device registry endpoints (patient only)

`GET /devices`, `POST /devices/bind` and `DELETE /devices/{device_id}` require
a valid bearer (**401**) and are patient-only (**403** for doctor/admin)
(`api/main.py:513-566`).

| Method | Path | Request | Response |
|---|---|---|---|
| `GET` | `/devices` | — | `200 {devices: [{device_id, patient_id, display_name, created_at}], watches: [watch object]}` — only the caller's devices, oldest first, plus additive watch groups (`api/main.py:532-542`, `api/db.py:761-814`) |
| `POST` | `/devices/bind` | `{device_id: str (1–100), display_name?: str (≤100)}` | `200 {device: {…}}`; same-patient re-bind only refreshes `display_name`; **409** when the device belongs to another patient (`api/db.py:544-587`); after a successful bind the handler attaches a `demo_band` watch source via `ensure_watch_source` (`api/main.py:528`, `api/db.py:744-758`), creating the patient's watch if none exists; same-patient rebind is idempotent (`POST /devices/bind` response shape unchanged) |

- **Source kinds:** `watch_sources.kind` is the named `watch_sources_kind_check`
  constraint with `('garmin_connect', 'connect_iq', 'demo_band')`
  (`postgres/init/01_schema.sql:79-80`, `api/db.py:148-149`); `_WATCH_KINDS`
  lists the same three (`api/db.py:605`). `ensure_setup()` runs an idempotent
  DO-block widening migration before the backfill (`api/db.py:157-198`):
  legacy two-kind `watch_sources_kind_check(_[0-9]+)?`/kind constraints are
  dropped and the named three-kind constraint is added; a current constraint
  is left untouched (re-running is a no-op). Every bound device now belongs
  to a watch via `POST /devices/bind` or the startup backfill — “Other
  devices” is an edge case only (old-API/unmapped rows).
| `DELETE` | `/devices/{device_id}` | — | `200 {removed: true, garmin_key_cleared: bool}`; **404** when the device is absent or owned by another patient — callers cannot distinguish the two; also deletes the device's CIQ token rows and prunes a watch left with no sources (`api/db.py:860-888`) |

- **Watch grouping:** a `watch object` is
  `{watch_id, display_name, created_at, sources: [{kind, device_id, display_name, created_at}]}`
  (`api/db.py:761-808`); `sources[].kind` is one of `garmin_connect`,
  `connect_iq` or `demo_band` (`watch_sources_kind_check`). `devices` stays
  byte-shape compatible for existing clients; `watches` is presentation-only
  grouping and `devices` is still the attribution map ingest resolves. A
  second device bound with `POST /devices/bind` creates a second watch (PK
  `(watch_id, kind)` allows one `demo_band` per watch — accepted, see
  `docs/DATA_MODEL.md`). See
  [Connect IQ bridge & watch pairing](#connect-iq-bridge--watch-pairing) for
  the pairing flow and `CIQ_PUBLIC_BASE_URL`.
- **Garmin auto-device:** `PUT /garmin/key` also binds the caller's derived
  `garmin-<patient_uuid>` row with display name `Garmin Connect`
  (`api/main.py:617-646`), so `GET /devices` lists the watch immediately
  after a key save. It also attaches a `garmin_connect` source via
  `ensure_watch_source` (`api/main.py:640-641`, `api/db.py:744-758`): to the
  patient's oldest watch lacking that source, or a new watch when none
  exists (idempotent on re-save). If that `device_id` is already bound to
  another patient the conflict is ignored — the other owner's row is left
  untouched and the caller's key still saves.
- **Removal side effect:** `DELETE /devices/{device_id}` deletes only the
  caller's own row. For a Connect IQ device it deletes its
  `ciq_device_tokens` rows in the same transaction (the FK cascade also
  removes them); the watch's next upload gets **401** and the collector
  clears its stored `ciq_*` credentials and re-pairs (`PAIRREVOKE`). When
  `device_id` is the caller's derived `garmin-<patient_uuid>`, the caller's
  `garmin_keys` row is deleted in the same transaction
  (`api/db.py:860-888`), so the nightly job stops and `GET /garmin/status`
  answers `configured: false` (`api/main.py:554-568`); deleting any other
  device leaves the key untouched. If the derived Garmin row belongs to
  another patient, the request answers **404** and the caller's key is kept.
  Removing the last source of a watch deletes the watch row
  (`_prune_empty_watches`, `api/db.py:824-835`).
- **Legacy backfill:** on API start `ensure_setup()` runs three passes
  (`_backfill_watches`, `api/db.py:672-722`): existing `garmin-%` rows →
  `garmin_connect`; `venu3-ciq-001` → `connect_iq`; then every remaining
  un-sourced `devices` row → `demo_band` (oldest watch lacking that kind,
  else a new watch, ordered by `created_at, device_id`). Rows already
  referenced by `watch_sources` are skipped, so re-running startup is a
  no-op; “Other devices” remains only as a fallback for old-API/unmapped
  rows.
- Test coverage: `tests/test_api_devices.py`, `tests/test_api_garmin.py`
  and `tests/test_api_patients.py` cover own-device removal, Garmin key
  side-effect isolation, 404 for foreign/missing devices and repeated
  deletion, 401/403 gates, additive `watches` on `GET /devices` and
  `GET /patients`, Garmin source attach/idempotency, CIQ token revocation
  and watch pruning, `demo_band` bind/join/idempotent-rebind/409-no-source,
  watch prune on demo-band delete, the idempotent three-kind constraint
  migration and the three-source legacy backfill.

---

## Connect IQ bridge & watch pairing

The optional Venu 3 live source (`connectiq/collector/`, `api/ciq.py`) is a
**live vitals relay**: the watch never speaks MQTT, and the
watch→phone→HTTPS leg is **outside the MQTT QoS evaluation** (QoS 2 delivery
claims remain proven only on the synthetic corpus under
`benchmark/README.md`). Rows carry `event = unlabeled` (no live apnea claim,
no QoS guarantee on the watch leg); the recorded-night dual-stream replay
remains the demo backbone/fallback
(`docs/design/ciq-venu3-live-source.md`). Pairing changes only how the watch
obtains credentials — nothing about the transport claims.

### Pairing flow (in-app onboarding)

1. **Watch requests a code** — unauthenticated `POST /ciq/pair/request` with
   `{"client":"ciq-collector","version":1}`; the API mints a random 8-symbol
   code (32-symbol alphabet minus `0/O/1/I/L`, 40 bits) and a reserved
   server-minted `ciq-<uuid4>` device id, stores only `SHA-256(code)` with a
   10-minute TTL, and returns `{"code":"XXXX-XXXX","expiresInSeconds":600}`
   (`api/ciq.py:450-468`, `api/db.py:906-954`). The watch shows the code and
   polls every 5 s.
2. **Patient confirms in the app** — `POST /ciq/pair/confirm` (patient
   `Authorization: Bearer` JWT only) with `{"code","display_name"?}`. In one
   transaction the API creates the `devices` row (display name `Connect IQ`),
   attaches a `connect_iq` `watch_sources` row to the patient's unified watch
   (reusing a watch lacking that source, else creating one; `display_name`
   only fills a NULL watch name and is otherwise ignored), marks the request
   `confirmed` and extends `expires_at` to at least `confirmed_at + 5 min`
   (`api/ciq.py:516-543`, `api/db.py:980-1065`). Repeat confirm by the same
   patient while unconsumed is idempotent `200`.
3. **Watch claims** — its next `POST /ciq/pair/claim` returns
   `{"status":"claimed","deviceId":"ciq-...","token":"smon_ciq_v1_...","endpoint":"<base>/ciq/reading","sessionEndpoint":"<base>/ciq/session"}`
   once; the row is marked `consumed` atomically so a replay is `410`
   (`api/ciq.py:471-513`, `api/db.py:1068-1105`). The watch persists the
   token, device id and endpoints in `Application.Storage` (`ciq_token`,
   `ciq_device_id`, `ciq_endpoint`, `ciq_session_endpoint`) and starts
   uploading with the device token (`connectiq/collector/README.md`).

`endpoint`/`sessionEndpoint` are built from the optional
`CIQ_PUBLIC_BASE_URL` env (`api/config.py:58`; committed empty in
`.env.example:31`) when set, else from the
incoming request origin (`<scheme>://<host>`, `_public_base_url`,
`api/ciq.py:425-429`), so a staging tunnel or a production domain works
without rebuilding the watch. The watch's `apiBase` app property must point at
the same HTTPS host for `/ciq/pair/*` (`connectiq/collector/README.md` §7).

### Pairing endpoints

All watch-facing `/ciq/pair/*` endpoints parse the raw JSON body regardless of
`Content-Type` (`_parse_json_body`, `api/ciq.py:153-173`).

| Method | Path | Auth | Request | Response / status codes |
|---|---|---|---|---|
| `POST` | `/ciq/pair/request` | none (watch) | `{"client":"ciq-collector","version":1}` (`deviceLabel` accepted, ignored) | `200 {"code":"XXXX-XXXX","expiresInSeconds":600}`; `422` bad body; `429` rate limit (`5/min` per client source) or global pending cap (`200` pending requests; expired pending rows pruned opportunistically) |
| `POST` | `/ciq/pair/claim` | pairing code in body (single-use bearer secret) | `{"code":"XXXX-XXXX"}` (normalized: case-insensitive, hyphens/spaces stripped) | `200 {"status":"claimed","deviceId":"ciq-<uuid4>","token":"smon_ciq_v1_<43 base64url chars>","endpoint":"<base>/ciq/reading","sessionEndpoint":"<base>/ciq/session"}` when confirmed; `202 {"status":"pending","retryAfterSeconds":5}` while pending; `404` unknown/malformed code; `410 {"status":"expired"\|"consumed"}`; `429` polled faster than `5 s` per code or `20` failed lookups/min per source; `422` bad body |
| `POST` | `/ciq/pair/confirm` | patient `Authorization: Bearer` JWT only | `{"code":"XXXX-XXXX","display_name"?}` (`display_name` ≤ 100) | `200 {"watch": <watch object>, "deviceId":"ciq-..."}` (atomic watch + `devices` + `connect_iq` source create); idempotent `200` for the same patient while not consumed; `401` missing/invalid token; `403` non-patient; `404` unknown code; `410` expired; `409` confirmed by another patient or consumed; `422` bad code/name; `429` `10/min` per patient |

### Device-token auth on `/ciq/reading` and `/ciq/session`

- A claimed device token is `smon_ciq_v1_` + 32 random bytes base64url
  unpadded (43 chars, `api/ciq.py:224,383-386`); the API stores only
  `SHA-256(token)` hex in `ciq_device_tokens` (`api/db.py:1108-1147`).
- Both endpoints accept the token in the JSON body `token` field (the watch
  cannot send custom headers alongside a POST body, see
  `connectiq/collector/README.md`) or as `Authorization: Bearer <token>`
  (`_ciq_token_from_request`, `api/ciq.py:184-202`). A token that is not
  prefixed `smon_ciq_v1_` takes the legacy patient-JWT path unchanged
  (`_authenticate_ciq`, `api/ciq.py:227-244`): patient role required, device
  must be bound to the patient (`403` otherwise). The 12 h patient-JWT path
  is **transitional** staging compatibility (`.SET` provisioning) and is not
  used by the paired flow.
- A device token resolves `token_hash → live, non-revoked row →
  devices.patient_id`; its `deviceId` must match the token's device (`403`
  mismatch), and an invalid/revoked/deleted token returns `401`
  (`api/db.py:1129-1147`). A device token is **not a JWT** and cannot call
  any non-CIQ endpoint (`/auth/*`, `/devices*`, `/readings/latest`,
  `/readings/day`, `/patients`, `/admin/*`). The legacy patient JWT keeps its existing role
  gate on these same endpoints.
- The row still classifies server-side via `publisher/tier_rules.py` and
  publishes at `TIER_QOS`; the per-device rate limit remains ~1 row/min
  (`55 s` in-process, `api/ciq.py:99-100`; `429` does not consume the
  window). Broker failure stays `503`.

### Security notes

- **Hashed secrets only.** `ciq_pairing_requests.code_hash` and
  `ciq_device_tokens.token_hash` store SHA-256 hex; plaintext codes/tokens
  are never stored, are returned only once (code at request, token at claim),
  and are never logged — watch logs carry only state/status
  (`connectiq/collector/README.md`), server logs only generic messages.
- **Bounded pairing.** Code = 8 symbols from the shared 32-symbol alphabet
  (40 bits), 10-minute TTL, single-use claim, confirm requires the patient's
  JWT, and confirm extends the claim window to ≥ `confirmed_at + 5 min`. Rate
  limits: request `5/min` per client source + global pending cap `200`; claim
  `5 s` minimum poll per code + `20` failed lookups/min per source; confirm
  `10/min` per patient. All buckets are in-process, assuming one API process
  (the DB `status`/TTL is the durable guard) (`api/ciq.py:340-351,393-422`).
- **Residual pairing-hijack risk.** A code shown on the wrist could in
  principle be confirmed by another patient first; short TTL, single-use,
  rate limits and wrist-only display bound it. Accepted for the FYP scope.
- **Long-lived device tokens.** No expiry or rotation UI; revocation is
  removing the source/device in the app (or deleting the patient account,
  which cascades). A token is scoped to one `device_id` and only `/ciq/*`.
- Test coverage: `tests/test_ciq_pairing.py` (offline + DB-backed) covers code
  format/normalization, hashing-only storage, TTL/extension, request
  validation/limits/pending cap, claim pending/200-once/404/410/429, confirm
  auth gates/404/410/409/idempotency, atomic watch+device+source creation and
  `CIQ_PUBLIC_BASE_URL`; `tests/test_ciq_bridge.py` covers device-token auth,
  revocation, device-mismatch 403 and the unchanged legacy JWT path.

---

## Latest session snapshot endpoint (patient only)

`GET /readings/latest` returns the calling patient's newest persisted
reading-bearing session — the app uses it to show the last batch night after
reopening without the replay publisher running (`docs/ARCHITECTURE.md`). It
requires a valid bearer (**401** when missing or invalid) and is patient-only:
doctor/admin callers get **403** `Only patients view their latest readings`
(`api/main.py:602-616`). The query layer is `latest_patient_session()`
(`api/db.py:1499-1594`).

```bash
curl -s http://localhost:8000/readings/latest \
  -H "Authorization: Bearer $PATIENT_TOKEN"
```

| Aspect | Contract |
|---|---|
| Selection | Newest `sessions` row by `started_at DESC, session_id DESC` where `sessions.patient_id = caller` **and** at least one matching `readings` row has `readings.patient_id = caller` — zero-reading sessions are skipped (`api/db.py:1514-1530`) |
| No data | `200 {"session": null}` (`api/db.py:1531-1533`) |
| Session fields | `sessionId`, `deviceId`, `startedAt`, `endedAt`, `totalReadings`, `stats`, `latest`, `readings` (`api/db.py:1579-1594`) |
| Timestamps | `startedAt` / `endedAt` / `ts` are UTC ISO-8601 strings (`endedAt` may be `null`); `publishedAt` is epoch milliseconds (`int`) or `null` (`api/db.py:1450-1460`) |
| `stats` | `{critical, important, normal, background, total}` counted from persisted `readings` only; `total` is their sum and equals `totalReadings`. Background-stats messages are never stored in `readings`, so this intentionally differs from the publisher's live `stats` (`api/db.py:1506-1508,1535-1549`) |
| `readings` | Newest **500** `seq` rows in `seq ASC` order; each entry has `seq, ts, publishedAt, tier, spo2, heartRate, hrv, motion, topic, reason` (`api/db.py:1468-1496,1551-1578`) |
| `latest` | Highest-`seq` persisted reading of the session, same entry shape as a `readings` item (`api/db.py:1592`) |
| `topic` / `reason` | From the matching `alerts` row when present (`session_id` + `seq` + `patient_id`), else `topic = patient/<caller>/sleep/<tier.lower()>` (`background` when `tier` is null) and `reason = ""` (`api/db.py:1492-1495,1556-1560`) |
| Scoping | Every query filters `patient_id = caller`; a newer session carrying only another patient's readings is never selected and cross-patient rows never appear in a body (`api/db.py:1518-1525,1535-1536,1561-1562`) |

Stats aggregate **all** persisted readings of the session, not just the capped
500-row page (`tests/test_api_readings.py:307-357`). The endpoint reads
Postgres only — it does not depend on a live publisher or the in-memory session
stats.

- Test coverage: `tests/test_api_readings.py` (6 DB-backed cases) covers the
  401 bearer gate, 403 for doctor/admin, `{"session": null}`, response
  shape/ordering/stats/alert-topic override, newest-by-`started_at` with
  empty-session skip and cross-patient isolation, and the newest-500 cap with
  full stats. Full sweep (2026-12-31): 718 passed / 0 skipped
  (`tests/ benchmark/tests/ ai/tests/ -q`).

---

## Day summary endpoint (patient only)

`GET /readings/day` returns the calling patient's persisted readings and
aggregates for one bounded window — the source of truth behind the patient
app's "Today" strip and day-scoped **Sleep report**
(`docs/ARCHITECTURE.md`). It requires a valid bearer (**401** when missing or
invalid) and is patient-only: doctor/admin callers get **403** `Only patients
view their day readings` (`api/main.py:619-647`). The query layer is
`patient_day_summary()` (`api/db.py:1601-1719`) with `DAY_READINGS_LIMIT =
2000` and `DAY_WINDOW_MAX_SPAN = timedelta(hours=48)` (`api/db.py:1597-1598`).

```bash
curl -s "http://localhost:8000/readings/day?from=2026-12-31T16:00:00Z&to=2027-01-01T07:30:00Z" \
  -H "Authorization: Bearer $PATIENT_TOKEN"
```

| Aspect | Contract |
|---|---|
| Query params | `from` and `to`, both **required**, timezone-aware ISO-8601 instants (`...Z` or an explicit offset; normalised to UTC) — the app sends device-local midnight → now (`api/main.py:621-642`) |
| Validation | 422 for a naive datetime (`from and to must be timezone-aware ISO-8601`), `from >= to` (`from must be earlier than to`), or a span over 48 h (`window must be 48 hours or less`) (`api/main.py:635-646`; `tests/test_api_readings.py:507-517`). A missing `from`/`to` is 422 from FastAPI because both are required `Query` params (`api/main.py:621-622`; `tests/test_api_readings.py:520-532`); an unparseable datetime fails FastAPI parsing and has no test |
| Window | Half-open `[from, to)` — a reading exactly at `to` belongs to the next day; the echoed `window.from` / `window.to` are UTC ISO-8601 (`api/db.py:1694`) |
| Response | `{window, stats, vitals, sessions, readings, truncated, totalReadings}` (`api/db.py:1693-1719`) |
| `stats` | `{critical, important, normal, background, total}` over **all** measured rows in the window; `total` is their sum. Seq-less periodic statistics are never stored (`ingest/worker.py:209`), so they are outside the totals (`api/db.py:1611-1635`) |
| `vitals` | `{spo2, heartRate, hrv}`, each `{min, avg, max}` — `avg` rounded to 1 decimal, every value `null` when the window has no rows for that metric (`api/db.py:1670-1678,1702-1706`) |
| `sessions` | Sessions that contributed in-window readings, `started_at ASC, session_id ASC`, each `{sessionId, startedAt, endedAt, readings}`; `endedAt` may be `null` (`api/db.py:1637-1651,1707-1715`) |
| `readings` | Measured rows ordered `ts ASC, seq ASC`, capped at `DAY_READINGS_LIMIT` = **2000**; each entry `{seq, sessionId, ts, publishedAt, tier, spo2, heartRate, hrv, motion}` (`ts` UTC ISO, `publishedAt` epoch-ms or `null`; no `topic`/`reason`) (`api/db.py:1653-1691`) |
| `truncated` / `totalReadings` | `totalReadings` is the untruncated window count; `truncated = totalReadings > len(readings)` — `stats`/`vitals` stay complete when the list is cut (`api/db.py:1717-1718`) |
| Scoping | Every query filters `r.patient_id = caller` **and** joins `sessions` on `s.patient_id = caller` — out-of-window and cross-patient rows never count or leak (`api/db.py:1618-1634,1640-1651,1656-1668`) |

- Test coverage: `tests/test_api_readings.py` (7 DB-backed cases,
  `:364-551`) covers the 401/403 gates, the empty window (all-zero stats, null
  vitals, `sessions`/`readings` empty), stats/vitals/sessions ordering and
  cross-patient plus boundary isolation, the truncation cap with full stats,
  the 422 validation cases including omitted bounds (`:520-532`), and the
  same-`ts` `seq ASC` tie-break (`:535-551`). Full sweep (2027-01-01): 725
  passed / 0 skipped (`tests/ benchmark/tests/ ai/tests/ -q`).

---

## Admin role (system operator)

The three roles partition the system by scope:

| Role | Scope | Typical caller |
|---|---|---|
| `patient` | **my sleep** — own devices, sessions, readings, own Garmin key | the watch owner |
| `doctor` | **my patients** — the roster they are linked to | clinician |
| `admin` | **the system itself** — every account, provisioning, pipeline health; read-only live MQTT view (`a-<uuid>`) | operator |

**Provisioning rule: no self-service admin.** `POST /auth/register` and
`POST /auth/google` still validate the role as `doctor|patient` only —
requesting `admin` there is a 422, so an admin account can never be
created from the app or an unauthenticated request. An admin exists only
via the `admin@sleep.com` seed row or via `POST /admin/users` called by an
existing admin. Every `/admin/*` endpoint checks the JWT `role` claim and
answers 403 otherwise (401 without a valid bearer).

### `POST /auth/login` as the seeded admin

```bash
curl -s -X POST http://localhost:8000/auth/login \
  -H 'Content-Type: application/json' \
  -d '{"email":"admin@sleep.com","password":"1234"}'
```

Keep the returned token in an `Authorization: Bearer <token>` header for
every call below.

### `GET /admin/users`

```json
{"users":[{"id":"00000000-…-01","email":"doctor@sleep.com",
           "name":"Dr. Ahmad","role":"doctor",
           "created_at":"2026-11-19T10:00:00+00:00"}]}
```

Exactly `id / email / name / role / created_at`, oldest first — password
hashes are never selected, so they cannot appear in a response.

### `POST /admin/users`

```bash
curl -s -X POST http://localhost:8000/admin/users \
  -H 'Content-Type: application/json' \
  -H "Authorization: Bearer $ADMIN_TOKEN" \
  -d '{"email":"dr.new@sleep.com","name":"Dr. New","password":"s3cret-pass","role":"doctor"}'
```

Body: `email`, `password` (min 8 chars — same strength floor as register),
`role` (`patient|doctor|admin`), optional `name` (falls back to the email
prefix like register). Validation mirrors `/auth/register` exactly:
200 `{"user":{id,email,name,role}}`, 409 `Email already registered`, 422
on a short password or unknown role. The created account logs in via
`/auth/login` like any other; no token is returned at provision time.

### `POST /admin/users/{user_id}/reset-password`

Body: `{"password": "new-password-8+"}` (same 8-char floor → 422). Sets
the stored bcrypt hash; the old password stops verifying on the next
login. 200 `{"user":{id,email,name,role}}`, 404 unknown/malformed
`user_id`, 401/403 as above.

### `DELETE /admin/users/{user_id}`

Hard-deletes the account (`api/main.py:740-761` → `delete_user`,
`api/db.py:1649-1668`): `DELETE FROM users … RETURNING` removes the `users`
row and every dependent row cascades from the schema
(`postgres/init/01_schema.sql`): `doctor_patients`, `devices`, `sessions` and
their `readings`, `alerts` and `session_stats` (the `patient_id` /
`session_id` foreign keys are `ON DELETE CASCADE`), and `garmin_keys`. 200
`{"removed": true, "user": {id, email, name, role}}`.

- **Self-delete refused:** targeting the caller's own UUID answers **400**
  `Admins cannot delete their own account` (the row is kept).
- **Unknown/malformed id:** **404** `Unknown user` — a non-UUID path segment
  is reported as unknown instead of reaching the DB cast.
- **Auth:** 401/403 like every `/admin/*` route; another admin account can be
  deleted.
- **Broker ACLs:** regenerated from `users` + `doctor_patients` by
  `deploy/sync-mqtt-auth.sh` (`docs/MQTT_SETUP.md` §6.3); the endpoint does
  not reload the broker — run the sync afterwards so the deleted account's
  derived credential and ACLs drop.
- Covered by `tests/test_api_admin.py:295-414` (delete + login fails, schema
  cascade, deleting another admin, self-delete 400, unknown/malformed 404);
  the 403/401 matrices at `:97-151` include the DELETE route.

### `GET /admin/health`

```json
{"status":"ok",
 "api":{"status":"ok"},
 "database":{"reachable":true,"last_data_received":"2026-11-19T09:59:58+00:00"},
 "broker":{"host":"broker","port":1883,"reachable":true}}
```

Always answers 200 and reports per component (a health endpoint must
describe failures, not raise them): `status` is `"ok"` only when both the
database and the broker answer, `"degraded"` otherwise. The broker probe
is a plain TCP connect to `MQTT_HOST:MQTT_PORT` — the same
`.env.development` keys the compose stack and ingest worker use. `last_data_received`
is the newest `readings.ts` and doubles as the ingest-liveness proxy
(`null` while the pipeline has never persisted a reading).

### `GET /admin/qos-sessions`

```json
{"sessions":[{"session_id":"…","expected_readings":214,"received_readings":212,
              "missing_readings":2,"delivery_pct":99.1,
              "computed_at":"2026-11-19T09:55:00+00:00"}]}
```

The 20 newest `session_stats` rows (newest `computed_at` first) straight
from the ingest worker's delivery accounting: expected = last publisher
seq + 1, received = rows persisted, missing = QoS 0 packets dropped in
transit; `delivery_pct` is `null` for a session with nothing expected.

---

## JWT Design

| Claim | Meaning |
|---|---|
| `sub` | the user UUID |
| `role` | `doctor`, `patient` or `admin` (mirrors `App.js` routing; admin is operator-only) |
| `iat` | issued-at (UTC) |
| `exp` | issued-at + 12h — re-login required after expiry |

Symmetric **HS256 (HMAC-SHA256)** with the shared `JWT_SECRET`. The payload is
Base64URL — readable by anyone (it contains no secrets) but **tamper-proof**:
`GET /auth/verify` with `Authorization: Bearer <token>` returns 401 for
changed or expired tokens — tokens in URLs would land in proxy and access
logs, so the header form is required. HS256 is
authentication, not confidentiality; see the security section below for what
that means end-to-end.

---

## App Side

| Piece | Detail |
|---|---|
| `app/auth/apiAuth.js` | `login()` POSTs `/auth/login` (plain HTTP refused for non-LAN hosts); resolves with the DB user, `null` on 401, throws on network/server errors so the screen shows a distinct message. It also stores the returned `mqtt` credential block in SecureStore (`mqtt_credentials`) or clears it when `null` (`apiAuth.js:40-54,114-155`). `getStoredUser()` restores a session only when the stored JWT is present **and unexpired** (client-side `exp` check); anything stale is cleared |
| `fetchMqttCredentials()` | `GET /auth/mqtt-credentials` on session restore / after rotation; refreshes the stored credential (`apiAuth.js:388-397`). `App.js` loads the cached credential first, then refreshes best-effort (offline restore keeps cached creds, `app/App.js:101-119`) |
| Device / Garmin calls | `fetchDevices()` (returns `{devices, watches}`; `watches` defaults to `[]` against an older API), `bindDevice()`, `deleteDevice()` (`apiAuth.js:413-445`) and `saveGarminKey(apiKey, expiresOn?)` / `fetchGarminStatus()` / `deleteGarminKey()` (`apiAuth.js:487-510`) via `authedFetch`, used by `app/screens/DeviceScreen.js` (one card per watch with source rows labelled `Garmin Connect — nightly recorded` / `Connect IQ — live relay` / `Demo band — simulated/replay`; a single **Add a connection** card lists only kinds not yet attached — a method disappears once bound and returns after its source Remove; all three attached → card hidden + muted “All connection methods added — remove a source to change it” hint; “Other devices” only for unmapped flat rows) |
| Connect IQ pairing call | `confirmCiqPairing(code, displayName?)` → `POST /ciq/pair/confirm` via `authedFetch` (`apiAuth.js:447-457`); 404/409/410/429 details surface verbatim in the DeviceScreen error banner; success shows “Watch paired — waiting for the watch to claim” and reloads `fetchDevices()` |
| `fetchLatestReadings()` | `GET /readings/latest` via `authedFetch` (`apiAuth.js:419-421`); returns `{session}` (`session` null when the patient has no readings). Called by `SleepContext.refreshLatestReading()` on patient provider mount and `HomeScreen` `useFocusEffect` (`app/context/SleepContext.js:295-320,708-711`; `app/screens/HomeScreen.js:49-53`) to seed the last persisted session (`docs/ARCHITECTURE.md`) |
| `fetchDaySummary(fromIso, toIso)` | `GET /readings/day?from=…&to=…` via `authedFetch` (`apiAuth.js:424-429`); returns the day summary body. Called by `SleepContext.refreshDaySummary()` — patient provider mount, `AppState` active, a 10 s active-gated interval and Home/Report focus (`app/context/SleepContext.js:21,324-345,713-729`; `app/screens/HomeScreen.js:49-53`; `app/screens/ReportScreen.js:21-25`) (`docs/ARCHITECTURE.md`) |
| `app/.env.development` | `EXPO_PUBLIC_API_URL=http://<LAN-IP>:8000` — same Metro inlining rules as `EXPO_PUBLIC_BROKER_IP`, so **restart `npx expo start`** after changing it. No MQTT user/password keys: broker credentials come from the login/refresh path |
| User storage / token storage | User object (`current_user`, AsyncStorage — non-sensitive). JWT (`auth_token`, `expo-secure-store` → iOS Keychain / Android Keystore; AsyncStorage fallback on web, where SecureStore has no build). MQTT credential JSON (`mqtt_credentials`, same SecureStore/AsyncStorage rule; `apiAuth.js:18-30`) |
| `logout()` | Clears the AsyncStorage user, deletes the secure-store token **and** the stored MQTT credential (`apiAuth.js:56-60,153-155`) |

`App.js` passes the credential block and role into `SleepProvider`
(`app/App.js:180-212`); the user shape `{id, email, name, role}` is unchanged,
so role-based navigation and all screens are untouched.

---

## Security: Encryption & Hashing

| Data | Protected by | Algorithm | Where |
|---|---|---|---|
| **Password (at rest)** | One-way **hash** — not encryption; never reversible | **bcrypt** — 60-char `$2b$12$` format: `2b` = algorithm version, `12` = cost factor (2¹² = 4,096 rounds), 16-byte random salt generated per user and embedded in the hash | `users.password_hash` |
| **MQTT broker credential** | Derived, never stored — HMAC-SHA256 of the username with the server secret `MQTT_AUTH_SECRET` (unpadded base64url, 43 chars) | **HMAC-SHA256**; username `p-<uuid>` / `d-<uuid>` / `a-<uuid>` or `svc-ingest` / `svc-echo` / `svc-ai` (`api/mqtt_auth.py:22-57`) | Login/register/Google response `mqtt` block + `GET /auth/mqtt-credentials`; broker sync writes `mosquitto/passwd` |
| **Garmin API key (at rest)** | **Encrypted** (reversible, needed by the nightly job) — never returned after save | **Fernet** (AES-128-CBC + HMAC-SHA256, authenticated) with `GARMIN_KEY_ENC_KEY`; only `key_last4` stored in clear (`api/db.py:1164-1263`) | `garmin_keys.api_key_enc` |
| **Connect IQ pairing code (at rest)** | One-way **hash** only; plaintext shown once on the watch, TTL 10 min, single-use | **SHA-256** hex of the normalized 8-symbol code (`api/db.py:896-954`) | `ciq_pairing_requests.code_hash` |
| **Connect IQ device token (at rest)** | One-way **hash** only; 256-bit random bearer returned once at claim | **SHA-256** hex of `smon_ciq_v1_<43 base64url chars>`; lookup resolves to `devices.patient_id` (`api/db.py:1108-1147`) | `ciq_device_tokens.token_hash` |
| **JWT (transit)** | **Signed** so it cannot be forged (signed, not encrypted — payload is readable, tampering is impossible) | **HS256** = HMAC-SHA256, secret from `JWT_SECRET`, 12h expiry | Auth response header/body |
| **Login exchange (transit)** | bcrypt verify happens server-side; the hash never leaves the server. The app sends the plaintext password once per login and **refuses plain HTTP to non-LAN hosts** (`assertSecureEndpoint` in `apiAuth.js`) — HTTPS hostnames are validated by the RN networking stack's certificate checks | (plain HTTP only to loopback/LAN hosts — dev) | app ↔ `:8000` |

The MQTT credential is a per-account derived value, not a reusable password: a
compromised app credential only grants that account's ACL
(`docs/MQTT_SETUP.md` §6.2), and rotating `MQTT_AUTH_SECRET` invalidates all
of them until re-login + re-sync.

### What is intentionally NOT encrypted

| Data | Why it is plain | Deployment TODO |
|---|---|---|
| HTTP app ↔ API on the LAN | Dev/demo transport; the app already blocks plain HTTP to public hosts | TLS — reverse proxy or `uvicorn --ssl-keyfile/--ssl-certfile` |
| MQTT `patient/+/...` traffic + per-account credentials | Pre-existing project scope; per-account credentials are now sent on the plaintext MQTT CONNECT | Mosquitto TLS listener (`docs/MQTT_SETUP.md` §9) |
| Readings/alerts at rest | Demo scope (single-user FYP) | Disk/volume encryption (managed by RDS in production) |
| JWT on the phone — `expo-secure-store` (Keychain/Keystore); AsyncStorage fallback is web-only (no native secure store in browsers) | User object in AsyncStorage is non-sensitive (`id/email/name/role`); the MQTT credential JSON uses the same secure store | Move the session user into SecureStore too for production parity |

Summary claims: **passwords are bcrypt-hashed (cost 12, per-user salts) in
`users.password_hash`,** **sessions are HS256-signed 12-hour JWTs kept in
device secure storage,** **broker credentials are HMAC-derived per account and
never stored in the database,** **Garmin Personal API keys are Fernet-
encrypted at rest and never returned,** and **Connect IQ pairing codes and
device tokens are stored as SHA-256 hashes only** (each returned once, never
logged). The hash never crosses the network; no
plaintext account password is ever persisted — in the database, the app, or
storage caches. The only plaintext copy of the demo password anywhere in the
repository is the server-side seed literal in `api/db.py`, which exists so the
demo database can bootstrap itself and is converted to a bcrypt hash at
startup.

---

## Troubleshooting

| Symptom | Cause / fix |
|---|---|
| App shows *"Cannot reach the login server (http://…:8000).*" | API not running, or `EXPO_PUBLIC_API_URL` points at the wrong LAN IP; check `curl http://localhost:8000/auth/health` then the phone's view `http://<LAN-IP>:8000/auth/health` |
| API exits at startup: *"password authentication failed for user sleep_user"* | Wrong `DATABASE_URL` in `.env.development`, or Postgres container not up |
| Always 401 despite correct password | Demo hashes not seeded (hash column empty) — restart the API once so `ensure_setup()` fills them; or the volume predates the column (the live DB was migrated with `ALTER TABLE … ADD COLUMN IF NOT EXISTS`) |
| 401 after 12h | JWT expired by design — log in again |
| Login works on Web but not on a physical device | `EXPO_PUBLIC_API_URL` must be the host's LAN IP (`hostname -I`), not `localhost`; phone and host must share the network (same as the broker) |
| Env change not picked up | Expo inlines `EXPO_PUBLIC_*` at bundle time — restart Metro |
| Login succeeds but the broker rejects the phone or a publisher | `MQTT_AUTH_SECRET` missing/stale or `deploy/sync-mqtt-auth.sh` not run after the last account/link change — re-run the sync; the login response must carry a non-null `mqtt` block |
| Login response has `"mqtt": null` on the container stack | `MQTT_AUTH_SECRET` is unset in `.env.development` or the API container was not recreated after the env change (`up -d` / `deploy-update.sh`) |
| `/garmin/key` or `/garmin/status` returns 503 | `GARMIN_KEY_ENC_KEY` missing or not a valid Fernet key in `.env.development` (recreate the API container). Re-running `./deploy/bootstrap.sh` appends a generated key if absent |
| `/garmin/*` returns 403 | Caller is not a `patient` — doctor/admin have no Garmin key access by design |
| Saved Garmin key stops working | HTTP 401/403 from Garmin marked `status='invalid'`; patient re-saves the key in My Device → Garmin Connect (resets to `active`). A lost/changed `GARMIN_KEY_ENC_KEY` also requires re-saving |
| Garmin Connect option not visible on My Device | The **Add a connection** card lists only methods whose source kind is still missing (`missing = METHODS not in attached kinds`, `app/screens/DeviceScreen.js:440-445`); a bound `garmin_connect` source hides the method row — remove that source to bring it back. The card itself is hidden when all three kinds are attached or on an old API with flat devices; if devices fail to load, pull to refresh |
| Demo band still shows under “Other devices” after binding | Old API (`watches` absent/empty) or a row bound before the `demo_band` backfill — restart the API (backfill attaches un-sourced rows as `demo_band`) or use `GET /devices` from the updated API; `POST /devices/bind` now attaches the `demo_band` source (`api/main.py:528`) |
| Watch shows `PAIR ERR` / log `PAIRERR apiBase` | The watch's `apiBase` app property is empty — set it with a pairing-only `.SET` (`deploy/ciq-provision.py --api-base https://<host> --push`, no login/credentials; writes `apiBase` with explicit empty legacy properties) or the Garmin Connect settings page, then relaunch the watch app |
| Watch keeps using the old `venu3-ciq-001`/JWT instead of pairing | Persisted `.SET` properties override the new empty defaults and the collector still has token + deviceId + endpoint — delete `GARMIN/APPS/SETTINGS/SleepCollector.SET` (or clear the old properties) and set `apiBase` so the collector enters pairing mode (`connectiq/collector/README.md` §7) |
| Watch log shows `PAIRREVOKE` and a new code | Its source/device was removed in the app (token deleted) or the token is invalid — expected: the collector clears its stored `ciq_*` credentials and re-pairs; confirm the new code in the app |
| `/ciq/pair/claim` returns 429 | Polled faster than 5 s per code, or 20 failed lookups/min from that source; the watch honors `retryAfterSeconds`. `/ciq/pair/request` 429 = 5/min per source or 200 pending requests |
| Claimed `endpoint` is `http://…` / wrong host | Set `CIQ_PUBLIC_BASE_URL` to the public HTTPS base in `.env.development` (empty = request origin; behind a proxy/tunnel the origin may be internal, and behind cloudflared uvicorn does not trust the forwarded proto so the claim returns `http://…` endpoints until the env is set — staging 2026-12-31 needed `CIQ_PUBLIC_BASE_URL=https://<tunnel-host>`) and recreate the API container |
| Watch sits on the pairing screen (`CODE --`), no `PAIRCLM` | Collector built before `25cd35f` — Monkey C `==` on Strings is reference equality, so pre-fix string state checks were silently false; use the PRG built from `25cd35f` or later (numeric mode enum + `.equals`) |
| `DELETE /devices/{device_id}` returns 404 | The device is absent or bound to another patient (callers cannot distinguish the two). Deleting the caller's `garmin-<patient_uuid>` row also clears their Garmin key and returns `garmin_key_cleared: true` |

---

## Known Limitations / Next Steps

* **Demo password strength.** `1234` stays for the demo. Before real use,
  create a bcrypt hash and write it to `users.password_hash` — the column
  holds only hashes, never plaintext:

  ```bash
  # hash the new password…
  .venv-dev/bin/python -c "import bcrypt; print(bcrypt.hashpw(b'NEW_PASSWORD', bcrypt.gensalt()).decode())"
  # …then update the stored hash (safe while the API runs — seeding only
  # touches empty hashes).
  docker exec sleep-postgres psql -U sleep_user -d sleep_monitor \
    -c "UPDATE users SET password_hash = '<hash-from-above>' WHERE email = 'patient@sleep.com';"
  ```
* **No release endpoint.** App does not embed an API URL for release builds:
  `EXPO_PUBLIC_API_URL` must be pointed at a provisioned **HTTPS** endpoint
  before a store build ships. None exists yet, so none is invented here —
  `app.json` deliberately sets no `usesCleartextTraffic` (cleartext stays
  limited to dev via Expo Go / the LAN-HTTP exception in
  `assertSecureEndpoint`).
* **No login rate limiting.** Per-account and per-source-IP throttling was
  deliberately not added for `/auth/*` — no established throttling mechanism
  exists in this codebase yet, and the audience is one user on a private LAN.
  `slowapi` (or an nginx `limit_req`) is the natural next step. The Connect
  IQ pairing endpoints have in-process buckets only (single API process
  assumption; DB `status`/TTL is the durable guard), so multi-worker
  deployments would weaken the per-source limits.
* **Symmetric secret-only auth.** HS256 keeps the same secret on server(s);
  RS256/ES256 (asymmetric) suits multi-service deployments — plausible
  post-thesis work, not needed for one API.
* **No account endpoints.** Self-service password change and refresh tokens
  are out of scope for the single-doctor FYP demo (the dual-stream demo adds
  patient accounts only by registration/admin creation, not self-service
  management); password reset is admin-driven only via
  `POST /admin/users/{id}/reset-password`.
* **MQTT credentials are derived from one server secret, and broker auth is
  static.** Per-account revocation is coarse (rotate `MQTT_AUTH_SECRET` +
  re-sync + re-login, or delete the user row + re-sync); the app and the
  patient's simulated watch share the same `p-<uuid>` credential (write
  limited to that patient's namespace). Broker passwd/ACL files only change
  when `deploy/sync-mqtt-auth.sh` runs — see the closed-pilot runbook in
  `docs/DEMO_SETUP.md` §6.1. Dynamic per-device credentials are deferred.
* **Garmin key storage depends on `GARMIN_KEY_ENC_KEY`.** Losing the key makes
  stored keys undecryptable (patients re-save); a malformed/unset key disables
  `/garmin/*` with 503 while login stays unaffected. `expires_on` is advisory
  only — the real invalidation signal is HTTP 401/403 from Garmin.
* **Connect IQ pairing accepted on-device (2026-12-31), with app-UI
  checklist items still manual.** API endpoints, app form and collector state
  machine are covered by pytest plus Monkey C compilation; the Venu 3 run
  passed A4 (code legibility, claim polling through Garmin Connect Mobile,
  7 rows accepted under a device token, delete → 401 → `PAIRREVOKE` →
  re-pair; design note §10) after the `25cd35f` Monkey C String-equality fix
  (numeric mode enum + `.equals`). App-UI screenshot items remain in
  `docs/DEVICE_TESTING.md` §K.
* **Device tokens are long-lived with no rotation UI.** A watch token stays
  valid until the patient removes the source/device in the app (or the
  account is deleted); losing the watch relies on that manual removal.
  Re-pairing replaces the token row (`ON CONFLICT (device_id) DO UPDATE`).
* **Legacy patient-JWT-on-watch path is transitional.** `.SET` provisioning
  (`deploy/ciq-provision.py --base-url … --device-id venu3-ciq-001` +
  `/devices/bind`) and the 12 h JWT body/Bearer auth still work for staging
  compatibility, but the paired flow is the production path and
  `venu3-ciq-001` is never minted by it. Standalone
  `deploy/ciq-provision.py --api-base URL` writes a pairing-only `.SET`
  (`apiBase` set, legacy properties explicitly empty) and needs no
  login/credentials; combined with `--base-url`/`--endpoint` it also writes
  the legacy properties. The collector boots to collecting only when token,
  deviceId and endpoint are all non-empty (`sessionEndpoint` optional) —
  otherwise it pairs.
* **Pairing-hijack residual risk.** A displayed code confirmed by another
  patient first would bind the watch to that account; bounded by the 10-min
  TTL, single-use claim, rate limits and wrist-only display (accepted for the
  FYP scope).
* **No MQTT-level audit trail.** The broker enforces per-account ACLs but the
  API does not log which credential published what; attribution relies on the
  topic namespace + ingest DB rows.
