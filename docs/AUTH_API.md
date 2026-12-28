# Auth API (Login) Setup Guide

How the Expo app's login screen talks to PostgreSQL. This replaces the
client-side `mockAuth.js` (hardcoded credentials) with a real HTTP service
that bcrypt-verifies passwords and issues short-lived JWTs.

> **Quick runbook:** the README's [Run the Full Stack](../README.md#run-the-full-stack)
> section has the terminal-by-terminal version (the API is Terminal 3).
> Database schema details live in [`DATABASE.md`](DATABASE.md#users--login).

**Last updated:** 2026-12-24
**Branch:** `feature/patient-latest-load` (persisted latest-session load: `GET /readings/latest` + app seed on patient mount / Home focus; base `feature/watch-connect-ux`)

---

## System Overview

```
Expo app (app/auth/apiAuth.js)
      │  POST /auth/login {email, password}
      ▼
FastAPI  (api/main.py, host venv, :8000)
      │  bcrypt.checkpw(password, users.password_hash)
      ▼
PostgreSQL :5432  (sleep_monitor.users, doctor_patients, garmin_keys)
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
| `api/db.py` | `users`, devices, roster, `garmin_keys` access layer; idempotent migrations + demo-user seeding |
| `api/security.py` | bcrypt hash/verify, JWT create/decode |
| `api/mqtt_auth.py` | Per-account MQTT credential derivation + broker ACL generation (stdlib only; imported by the sync script and Python services) |
| `api/config.py` | Loads `.env.development` first; exposes `DATABASE_URL`, `JWT_SECRET` (enforced: ≥ 32 chars, no placeholders), `MQTT_AUTH_SECRET`, `GARMIN_KEY_ENC_KEY`, `SEED_DEMO_USERS`, `GOOGLE_CLIENT_ID` |

---

## Quick Start

```bash
# 1. Python deps in the existing host venv (.venv-dev is already gitignored)
.venv-dev/bin/pip install -r api/requirements.txt

# 2. JWT secret — inspects ONLY the JWT_SECRET assignment value: replaces it
#    in place when empty or a known placeholder, appends when missing, and
#    leaves every other value (and line) untouched. Safe to re-run.
#    (MQTT_AUTH_SECRET + GARMIN_KEY_ENC_KEY are optional for local dev; on the
#     container stack ./deploy/bootstrap.sh generates both and syncs the broker.)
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
`devices` and `garmin_keys` when missing (`api/db.py:90-143`), and seeds
bcrypt hashes for the demo users — **only when the stored hash is still
empty**. Demo seeding is controlled by `SEED_DEMO_USERS` in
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
| GET | `/devices` (patient) | Caller's bound devices, oldest first — `{devices: [{device_id, patient_id, display_name, created_at}]}` or 401/403 |
| POST | `/devices/bind` (patient) | Bind (or rename) a device to the caller — `{device}` or 401/403/409/422 |
| DELETE | `/devices/{device_id}` (patient) | Remove one of the caller's own devices — `{removed: true, garmin_key_cleared}` or 401/403/404; deleting `garmin-<patient_uuid>` also clears the caller's Garmin key |
| GET | `/readings/latest` (patient) | Caller's newest reading-bearing session snapshot from Postgres — `{session: {...} \| null}` or 401/403 |
| PUT | `/garmin/key` (patient) | Save the caller's Garmin Personal API key encrypted at rest and auto-bind their `garmin-<patient_uuid>` device row — `{configured, key_last4, expires_on, updated_at}` or 401/403/422/503 |
| GET | `/garmin/status` (patient) | Garmin key/fetch status without the key — `{configured, key_last4, expires_on, updated_at, last_fetch_at, last_fetch_night, last_fetch_status}` (`last_fetch_status` is `queued` right after a key save) or 401/403/503 |
| DELETE | `/garmin/key` (patient) | Remove the stored Garmin key (idempotent) — `{configured: false}` or 401/403/503 |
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
(`api/main.py:198-215`, `api/mqtt_auth.py:48-67`): username is
`p-<patient_uuid>` / `d-<doctor_uuid>` / `a-<admin_uuid>` and the password is
unpadded base64url HMAC-SHA256(`MQTT_AUTH_SECRET`, username). When
`MQTT_AUTH_SECRET` is unset (anonymous local dev) the block is **`null`** and
the response shape stays stable. The same body is returned by
`POST /auth/register` and `POST /auth/google` (`api/main.py:319,337,393`).

Bad password (401): `{"detail":"Invalid email or password"}` — the same
message is returned for an unknown email, so the endpoint does not leak
which accounts exist.

### `GET /auth/mqtt-credentials`

Bearer, any role (`api/main.py:444-461`). Derives the credential from the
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
`postgres/init/01_schema.sql:160-164`. `patient2@sleep.com` (`Patient Two`)
is the second patient for the dual-stream Garmin Venu 3 replay
(`docs/DEMO_SETUP.md` §7.4): no physical profile (the doctor detail screen
shows `—`) and seeded unlinked, so it appears in `GET /patients` only after
`POST /auth/link-doctor`. Broker credentials for all four accounts are
derived at login / sync time (`docs/MQTT_SETUP.md` §6.1) — no MQTT password
is stored in `users`.

### `DELETE /auth/my-doctor`

Patient-only (`api/main.py:448-464`): doctor/admin callers get **403**
`Only patients unlink from a doctor`, and a missing/expired bearer or a valid
token whose `users` row was deleted gets **401** `Invalid or expired token`.
Deletes **every** `doctor_patients` row for the caller (`api/db.py:420-432`) —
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
`POST /auth/link-doctor` (`api/main.py:453-455`). Run the sync afterwards for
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
malformed (`api/main.py:259-276`).

| Method | Path | Request | Response |
|---|---|---|---|
| `PUT` | `/garmin/key` | `{api_key: str (min 1, max 512), expires_on?: "YYYY-MM-DD"\|null}` | `200 {configured: true, key_last4, expires_on, updated_at}` — encrypts + upserts, sets `status='active'` and `last_fetch_status='queued'` (a re-save re-queues; `updated_at` bumped, `last_fetch_night` preserved; `api/db.py:512-547`), then auto-binds the caller's `garmin-<patient_uuid>` device (`Garmin Connect`) |
| `GET` | `/garmin/status` | — | `200 {configured, key_last4, expires_on, updated_at, last_fetch_at, last_fetch_night, last_fetch_status}`; `last_fetch_status` may be `"queued"` after a key save; `configured: false` with nulls when no row exists |
| `DELETE` | `/garmin/key` | — | `200 {configured: false}` (idempotent, deletes only the caller's row) |

- The API key is encrypted with `cryptography.fernet.Fernet` using
  `GARMIN_KEY_ENC_KEY` (urlsafe-base64 32 bytes; `api/config.py:45-47`) and
  stored in `garmin_keys.api_key_enc` (`api/db.py:512-546`). Only `key_last4`
  is kept for display; **the key is never returned, never logged, and never
  put in a URL** (`GET` deliberately never selects `api_key_enc`,
  `api/db.py:549-590`). Validation failures (empty/oversized key, bad
  `expires_on` date) are 422 (`api/main.py:183-185`, `tests/test_api_garmin.py`).
- Each patient can touch only their own row (`claims["sub"]`); admin/doctor
  have no endpoint to read any key (`api/main.py:560-608`).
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
(`api/main.py:479-528`).

| Method | Path | Request | Response |
|---|---|---|---|
| `GET` | `/devices` | — | `200 {devices: [{device_id, patient_id, display_name, created_at}]}` — only the caller's devices, oldest first (`api/db.py:469-482`) |
| `POST` | `/devices/bind` | `{device_id: str (1–100), display_name?: str (≤100)}` | `200 {device: {…}}`; same-patient re-bind only refreshes `display_name`; **409** when the device belongs to another patient (`api/db.py:423-466`) |
| `DELETE` | `/devices/{device_id}` | — | `200 {removed: true, garmin_key_cleared: bool}`; **404** when the device is absent or owned by another patient — callers cannot distinguish the two |

- **Garmin auto-device:** `PUT /garmin/key` also binds the caller's derived
  `garmin-<patient_uuid>` row with display name `Garmin Connect`
  (`api/main.py:505-511,560-587`), so `GET /devices` lists the watch
  immediately after a key save. If that `device_id` is already bound to
  another patient the conflict is ignored — the other owner's row is left
  untouched and the caller's key still saves
  (`tests/test_api_garmin.py:191-243`).
- **Removal side effect:** `DELETE /devices/{device_id}` deletes only the
  caller's own row. When `device_id` is the caller's derived
  `garmin-<patient_uuid>`, the caller's `garmin_keys` row is deleted in the
  same transaction (`api/db.py:485-509`), so the nightly job stops and
  `GET /garmin/status` answers `configured: false` (`api/main.py:514-528`);
  deleting any other device leaves the key untouched. If the derived Garmin
  row belongs to another patient, the request answers **404** and the caller's
  key is kept.
- Test coverage: `tests/test_api_devices.py` (8 cases) covers own-device
  removal, Garmin key side-effect isolation, 404 for foreign/missing devices
  and repeated deletion, 401 bearer gates, and 403 for doctor/admin.

---

## Latest session snapshot endpoint (patient only)

`GET /readings/latest` returns the calling patient's newest persisted
reading-bearing session — the app uses it to show the last batch night after
reopening without the replay publisher running (`docs/ARCHITECTURE.md`). It
requires a valid bearer (**401** when missing or invalid) and is patient-only:
doctor/admin callers get **403** `Only patients view their latest readings`
(`api/main.py:562-576`). The query layer is `latest_patient_session()`
(`api/db.py:821-916`).

```bash
curl -s http://localhost:8000/readings/latest \
  -H "Authorization: Bearer $PATIENT_TOKEN"
```

| Aspect | Contract |
|---|---|
| Selection | Newest `sessions` row by `started_at DESC, session_id DESC` where `sessions.patient_id = caller` **and** at least one matching `readings` row has `readings.patient_id = caller` — zero-reading sessions are skipped (`api/db.py:838-852`) |
| No data | `200 {"session": null}` (`api/db.py:853-855`) |
| Session fields | `sessionId`, `deviceId`, `startedAt`, `endedAt`, `totalReadings`, `stats`, `latest`, `readings` (`api/db.py:901-916`) |
| Timestamps | `startedAt` / `endedAt` / `ts` are UTC ISO-8601 strings (`endedAt` may be `null`); `publishedAt` is epoch milliseconds (`int`) or `null` (`api/db.py:772-782`) |
| `stats` | `{critical, important, normal, background, total}` counted from persisted `readings` only; `total` is their sum and equals `totalReadings`. Background-stats messages are never stored in `readings`, so this intentionally differs from the publisher's live `stats` (`api/db.py:828-830,858-871`) |
| `readings` | Newest **500** `seq` rows in `seq ASC` order; each entry has `seq, ts, publishedAt, tier, spo2, heartRate, hrv, motion, topic, reason` (`api/db.py:790-818,873-900`) |
| `latest` | Highest-`seq` persisted reading of the session, same entry shape as a `readings` item (`api/db.py:914`) |
| `topic` / `reason` | From the matching `alerts` row when present (`session_id` + `seq` + `patient_id`), else `topic = patient/<caller>/sleep/<tier.lower()>` (`background` when `tier` is null) and `reason = ""` (`api/db.py:804-817,879-882`) |
| Scoping | Every query filters `patient_id = caller`; a newer session carrying only another patient's readings is never selected and cross-patient rows never appear in a body (`api/db.py:840-847,865-866,883-884`) |

Stats aggregate **all** persisted readings of the session, not just the capped
500-row page (`tests/test_api_readings.py:307-357`). The endpoint reads
Postgres only — it does not depend on a live publisher or the in-memory session
stats.

- Test coverage: `tests/test_api_readings.py` (6 DB-backed cases) covers the
  401 bearer gate, 403 for doctor/admin, `{"session": null}`, response
  shape/ordering/stats/alert-topic override, newest-by-`started_at` with
  empty-session skip and cross-patient isolation, and the newest-500 cap with
  full stats. Full sweep: 489 passed (`tests/ benchmark/tests/ ai/tests/ -q`).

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

Hard-deletes the account (`api/main.py:723-744` → `delete_user`,
`api/db.py:986-1005`): `DELETE FROM users … RETURNING` removes the `users`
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
| Device / Garmin calls | `fetchDevices()` / `bindDevice()` / `deleteDevice()` (`apiAuth.js:411-437`) and `saveGarminKey(apiKey, expiresOn?)` / `fetchGarminStatus()` / `deleteGarminKey()` (`apiAuth.js:459-483`) via `authedFetch`, used by `app/screens/DeviceScreen.js:67-311,425-608` |
| `fetchLatestReadings()` | `GET /readings/latest` via `authedFetch` (`apiAuth.js:417-420`); returns `{session}` (`session` null when the patient has no readings). Called by `SleepContext.refreshLatestReading()` on patient provider mount and `HomeScreen` `useFocusEffect` (`app/context/SleepContext.js:286-313,673-676`; `app/screens/HomeScreen.js:41-45`) to seed the last persisted session (`docs/ARCHITECTURE.md`) |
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
| **Garmin API key (at rest)** | **Encrypted** (reversible, needed by the nightly job) — never returned after save | **Fernet** (AES-128-CBC + HMAC-SHA256, authenticated) with `GARMIN_KEY_ENC_KEY`; only `key_last4` stored in clear (`api/db.py:512-600`) | `garmin_keys.api_key_enc` |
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
never stored in the database,** and **Garmin Personal API keys are Fernet-
encrypted at rest and never returned.** The hash never crosses the network; no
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
| Garmin Connect card not visible on My Device | Both connect-option cards render only when `GET /devices` returns an empty list (`app/screens/DeviceScreen.js:310-311,423-608`) — remove the listed device(s) first; removing the Garmin device also clears the saved key |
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
  deliberately not added — no established throttling mechanism exists in
  this codebase yet, and the audience is one user on a private LAN.
  `slowapi` (or an nginx `limit_req`) is the natural next step.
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
* **Garmin card visibility depends on an empty device list.** The Garmin
  Connect card (save/replace/remove key) renders only when `GET /devices`
  returns no rows (`app/screens/DeviceScreen.js:316-317,431`); once the
  auto-created `garmin-<patient_uuid>` row is listed, the patient removes that
  device row (which also clears the key in the same transaction) and re-saves.
  `PUT`/`DELETE /garmin/key` remain available independently via the API.
* **No MQTT-level audit trail.** The broker enforces per-account ACLs but the
  API does not log which credential published what; attribution relies on the
  topic namespace + ingest DB rows.
