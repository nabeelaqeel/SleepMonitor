# MQTT Setup Guide

This guide covers everything needed to run the full SleepMonitor data pipeline: Mosquitto broker, the React Native app, and the Python publisher.

> **Quick runbook:** the README's [Run the Full Stack](../README.md#run-the-full-stack) starts everything server-side with one command; the terminal-by-terminal host-venv version lives in [RUN_TERMINAL.md](RUN_TERMINAL.md). This document is the reference detail for each piece.

---

## System Overview

```
Python Publisher  ──TCP:1883──►  Mosquitto  ──WS:9001──►  React Native App
(data/*.csv)                     (broker)                  (app/, Expo / Paho JS)
```

The Python publisher connects to the broker over plain TCP (port 1883). The React Native app connects over WebSocket (port 9001) — required because the Expo/React Native JS runtime has no raw TCP socket API.

Two broker modes exist in this repository:

| Mode | Broker config | Authentication |
|---|---|---|
| Local laptop dev (this guide's install sections) | Native system Mosquitto, anonymous listeners | None — `allow_anonymous true`, no ACLs (`docs/RUN_TERMINAL.md:172-250`) |
| Container stack (`docker-compose.aws.yml`) | `mosquitto/mosquitto.conf` (locked) | Per-account credentials in server-local `mosquitto/passwd` + topic ACLs in `mosquitto/acl` |

Both modes use the same **per-patient topic namespace** (`patient/<patient_uuid>/...`,
§6). ACL isolation is enforced by the container stack only; the laptop's anonymous
broker is the documented dev path with no isolation.

---

## 1. Mosquitto Installation (local dev)

### Ubuntu / Debian

```bash
sudo apt update
sudo apt install mosquitto mosquitto-clients
sudo systemctl enable mosquitto
```

### macOS

```bash
brew install mosquitto
brew services start mosquitto
```

### Windows

Download the installer from [mosquitto.org/download](https://mosquitto.org/download/). Add `C:\Program Files\mosquitto` to your PATH.

---

## 2. Mosquitto Configuration

The default config does not enable WebSockets. You must add a WebSocket listener.

> **Container stack:** the deployment's broker is **locked** (`allow_anonymous false`,
> `password_file /mosquitto/config/passwd`, `acl_file /mosquitto/config/acl` —
> `mosquitto/mosquitto.conf:15-26`) and runs `eclipse-mosquitto:2.1.2-alpine` from
> `docker-compose.aws.yml:52-68`. Both generated files must exist before the broker's
> first start and stay server-local (gitignored, `.gitignore:48-52`); generate them
> with `./deploy/bootstrap.sh` (fresh server) or `./deploy/sync-mqtt-auth.sh --no-reload`
> (§6.4). `mosquitto.conf` is a locked file — the only change for per-account ACLs
> was the approved `acl_file` directive (`mosquitto/mosquitto.conf:25-26`).

### Linux (local anonymous dev)

Create `/etc/mosquitto/conf.d/sleepmonitor.conf`:

```
# TCP listener — for Python publisher
listener 1883
allow_anonymous true

# WebSocket listener — for React Native / Paho JS
listener 9001
protocol websockets
allow_anonymous true
```

Restart:

```bash
sudo systemctl restart mosquitto
sudo systemctl status mosquitto   # confirm it's running
```

### macOS (local anonymous dev)

Find the config file:

```bash
brew info mosquitto   # shows config path, usually /usr/local/etc/mosquitto/mosquitto.conf
```

Append to the config file (or create a new one in the `conf.d` directory if it exists), using the same listener blocks above. Restart:

```bash
brew services restart mosquitto
```

### Windows (local anonymous dev)

Edit `C:\Program Files\mosquitto\mosquitto.conf` (or create a file next to the executable) and add the same listener blocks above. Restart the Mosquitto service from Services or run:

```
net stop mosquitto && net start mosquitto
```

---

## 3. Finding Your IP Address

The app must be told your laptop's LAN IP (not `localhost` — the phone needs to reach your laptop over Wi-Fi).

```bash
# Linux / macOS
ip addr show          # look for inet under your Wi-Fi adapter (e.g. wlan0)
# or
ifconfig | grep "inet "

# Windows
ipconfig              # look for IPv4 Address under your Wi-Fi adapter
```

Example output: `192.168.1.139`

---

## 4. Configuring the App

The app reads the broker host from `EXPO_PUBLIC_BROKER_IP` (or the explicit `EXPO_PUBLIC_MQTT_URL`) in `app/.env.development` (gitignored — start from the `app/.env.example` template):

```bash
# app/.env.development
EXPO_PUBLIC_BROKER_IP=192.168.1.139   # ← your laptop's LAN IP
```

The WebSocket port is fixed at 9001 in `app/services/mqttService.js` — do **not** use 1883 there; that is the raw TCP port the Python publisher uses.

MQTT credentials are **not** baked into the app. On the container stack the Auth API returns the account's derived broker credential in the login/register/Google response (`mqtt: {username, password}`, or `null` when `MQTT_AUTH_SECRET` is unset — `api/main.py:196-211`) and again at `GET /auth/mqtt-credentials` (`api/main.py:442-459`). The app stores them in SecureStore (`app/auth/apiAuth.js:40-54`) and connects with them; the laptop's anonymous broker needs none, so `app/.env.development` carries no MQTT user/password keys at all (`app/.env.example:28-30`, `docs/AUTH_API.md`).

Expo inlines `EXPO_PUBLIC_*` variables at bundle time, so restart `npx expo start` after changing the file.

Your phone and laptop must be on the **same Wi-Fi network** (same subnet).

---

## 5. Verifying the Setup

The topic namespace is `patient/<patient_uuid>/...` (§6). On the local anonymous dev
broker, tap it with the seeded demo patient's UUID:

Open two terminals:

**Terminal 1 — subscribe:**

```bash
mosquitto_sub -h 192.168.1.139 -p 1883 -t "patient/+/sleep/#" -v
```

**Terminal 2 — publish a test message:**

```bash
mosquitto_pub -h 192.168.1.139 -p 1883 \
  -t "patient/00000000-0000-0000-0000-000000000002/sleep/normal" \
  -m '{
    "patientId": "00000000-0000-0000-0000-000000000002",
    "tier": "Normal",
    "spo2": 97,
    "heartRate": 62,
    "hrv": 40,
    "motion": 0,
    "timestamp": "01:00 AM",
    "reason": "",
    "qos": 0,
    "topic": "patient/00000000-0000-0000-0000-000000000002/sleep/normal",
    "stats": {
      "critical": 0, "important": 0,
      "normal": 1, "background": 0, "total": 1
    }
  }'
```

Terminal 1 should print the topic and payload. If it does, the broker is working. The
app's patient mode accepts only topics in its own `patient/<own-uuid>/...` namespace
whose payload `patientId` also matches the logged-in account (`app/context/SleepContext.js:355-357`),
so log in as `patient@sleep.com` (`…0002`) for this test and the HomeScreen updates.

> **Locked stack:** anonymous `mosquitto_sub` is refused. Pass a per-account credential
> (e.g. `svc-ingest`, derived from `MQTT_AUTH_SECRET`) — see §6.3 and `docs/DEMO_SETUP.md`
> §7.3.

### Running the echo responder (latency probes)

The Network screen shows estimated latency measured by
`patient/<own-uuid>/qos/ping` → `patient/<own-uuid>/qos/pong` probes. Run the echo
responder beside the broker so it can answer them:

```bash
# from the repository root
.venv-dev/bin/python publisher/echo.py
```

The responder subscribes `patient/+/qos/ping` at QoS 2 and republishes each probe
verbatim to `patient/<uuid>/qos/pong` at the probe's advertised QoS
(`publisher/echo.py:54-85,101,120`). Without it, pings go unanswered and the
Network screen shows `—` for latency; everything else keeps working. On the locked
stack `echo.py` authenticates as `svc-echo` when `MQTT_AUTH_SECRET` is set
(`publisher/echo.py:71-85`); the anonymous laptop broker needs no credentials.

---

## 6. MQTT Topics and QoS

### Topic namespace (per patient)

Every patient stream lives under the account's UUID namespace — no global topics:

| Purpose | Topic | QoS | Producer → consumer |
|---|---|---|---|
| Tier readings | `patient/<patient_uuid>/sleep/critical\|important\|normal\|background` | `TIER_QOS` (`publisher/tier_rules.py:42`): Critical 2, Important 1, Normal 0, Background 0 | publisher → ingest, patient app, linked doctor app, admin |
| Session lifecycle + LWT | `patient/<patient_uuid>/session/start`, `patient/<patient_uuid>/session/end` | 1 | publisher (LWT on `session/end`) → ingest |
| Latency probe | `patient/<patient_uuid>/qos/ping` → `patient/<patient_uuid>/qos/pong` | probe's advertised QoS (0/1/2); echo subscribes ping at QoS 2 | patient app → echo → patient app |
| AI recommendation | `patient/<patient_uuid>/recommendation` | 1 | AI (`ai/recommend.py` / `ai/demo.py`) → patient app, linked doctor app |

- `<patient_uuid>` is the app account UUID (`PATIENT_ID` in the publisher env must
  equal it). `PATIENT_ID`'s template default `patient-001` (`.env.example:58`) is
  dev-only: it only works against the anonymous dev broker — the locked stack refuses
  a namespace that does not resolve to a provisioned account.
- Payload `topic` carries the **full namespaced path** (e.g.
  `patient/00000000-0000-0000-0000-000000000002/sleep/critical`), not the old
  `sleep/critical` leaf.
- Legacy topics `sleep/#`, `session/#`, `qos/ping`, `qos/pong`,
  `sleep/recommendation` are **retired** across publisher, echo, ingest, AI and app —
  one namespace scheme, no dual publish. They remain only in historical design notes
  and frozen benchmark history.

### QoS guarantees

| QoS | Delivery Guarantee | Use Case |
|---|---|---|
| 2 | Exactly once (4-way handshake) | Critical readings — apnea suspected; latency probe relay |
| 1 | At least once (PUBACK) | Important readings; session lifecycle; recommendations |
| 0 | Best effort (fire and forget) | Normal + Background readings and periodic statistics |

- **QoS 2 — Exactly Once.** The broker stores the message and completes a four-message handshake (PUBLISH → PUBREC → PUBREL → PUBCOMP) before delivery. No message is lost; no message is delivered twice. Used for life-critical apnea events where a missed alert is a patient safety failure.
- **QoS 1 — At Least Once.** The broker retransmits until it receives a PUBACK. The message is guaranteed to arrive but may be duplicated if the PUBACK is lost in transit. Duplicates in the event log are acceptable; missing an important trend is not.
- **QoS 0 — Best Effort.** The publisher sends once and moves on. No acknowledgement, no retransmission. Acceptable for high-frequency routine readings where the next sample arrives in seconds.

### QoS Rationale

| QoS | Guarantee | Est. latency (RTT/2) | Used for |
|---|---|---|---|
| 2 | Exactly once (4-way handshake) | measured live | Critical — apnea events; must not be lost or duplicated |
| 1 | At least once (PUBACK) | measured live | Important — borderline readings; duplicates tolerable |
| 0 | Best effort (fire and forget) | measured live | Normal + Background — high-frequency routine data |

> **Latency** figures in the app are **estimated** from round-trip ping/echo
> (`RTT/2`) via `publisher/echo.py`; they are an on-device indicator, not the
> thesis measurement. The authoritative figures come from the single-clock
> benchmark (producer and consumer timestamps on one host clock) — see
> [`benchmark/README.md`](../benchmark/README.md).

> **Subscribe QoS:** the app subscribes its own namespace wildcard at QoS 2, so the
> broker-to-app leg is never downgraded (effective QoS = min(publish QoS, 2)). It also
> connects with `cleanSession: false`, so QoS 1/2 messages are queued while the app is
> offline and redelivered on reconnect.
>
> Patient (`app/context/SleepContext.js:504-505`):
>
> ```js
> client.subscribe('patient/<own-uuid>/#', { qos: 2 });
> ```
>
> Doctor: one subscription per linked patient (`patient/<patient-id>/#`), fetched from
> the roster (`app/context/SleepContext.js:180-200`). Admin: read grants
> `patient/+/sleep/#`, `patient/+/session/#`, `patient/+/recommendation`
> (`app/context/SleepContext.js:20-24,506-508`).

### Message Payload Schema

Every message published to any `patient/*/sleep/*` topic is a JSON object:

```json
{
  "patientId": "00000000-0000-0000-0000-000000000002",
  "tier":      "Critical",
  "spo2":      88,
  "heartRate": 71,
  "hrv":       18,
  "motion":    0,
  "timestamp": "02:14 AM",
  "reason":    "SpO2 below critical threshold (88%)",
  "qos":       2,
  "topic":     "patient/00000000-0000-0000-0000-000000000002/sleep/critical",
  "stats": {
    "critical":   5,
    "important":  12,
    "normal":     48,
    "background": 3,
    "total":      68
  }
}
```

| Field | Type | Description |
|---|---|---|
| `patientId` | string | Patient identifier — the account UUID (e.g. `00000000-0000-0000-0000-000000000002`). Ingest requires it to match the topic patient; the app uses it for per-patient state |
| `tier` | string | `Critical` / `Important` / `Normal` / `Background` |
| `spo2` | number | Blood oxygen saturation (%) |
| `heartRate` | number | Heart rate (BPM) |
| `hrv` | number | Heart rate variability — RMSSD (ms) |
| `motion` | number | Limb movement index (0 = low) |
| `timestamp` | string | Human-readable time, e.g. `"02:14 AM"` |
| `reason` | string | Classifier explanation (optional) |
| `qos` | number | QoS level used (0, 1, or 2) |
| `topic` | string | Full namespaced MQTT topic echoed in payload |
| `stats` | object | Cumulative session counts per tier + total |

---

### 6.1 Per-account MQTT credentials

Broker authentication is derived from one server-side secret (`MQTT_AUTH_SECRET`,
≥ 32 chars, server-local in `.env.development` — `api/config.py:41-43`); nothing
secret is stored in the database (`api/mqtt_auth.py:48-57`):

```
username = p-<patient_uuid> | d-<doctor_uuid> | a-<admin_uuid>
         | svc-ingest | svc-echo | svc-ai
password = unpadded base64url HMAC-SHA256(MQTT_AUTH_SECRET, username)   (43 chars)
```

- **Auth API:** login, register and Google sign-in return
  `mqtt: {username, password}` for the caller (or `null` when `MQTT_AUTH_SECRET` is
  unset — anonymous local dev; `api/main.py:196-211`). `GET /auth/mqtt-credentials`
  returns the same block on session restore/after rotation (`api/main.py:442-459`).
  The password is that account's credential only; the secret never leaves the server.
- **Python services:** `publisher/publisher.py` derives the patient credential from
  `PATIENT_ID` + `MQTT_AUTH_SECRET` (`publisher/publisher.py:68-81,131`); `echo.py`,
  `ingest/worker.py` and the AI publisher derive `svc-echo` / `svc-ingest` / `svc-ai`
  (`publisher/echo.py:71-85`, `ingest/worker.py:115-126`, `ai/mqtt.py:33-46`). An
  explicit `MQTT_USER`/`MQTT_PASSWORD` pair still wins for ad-hoc runs; when
  `MQTT_AUTH_SECRET` is unset they connect without credentials.
- **Local dev stays anonymous:** with `MQTT_AUTH_SECRET` unset the API returns
  `mqtt: null`, the app connects without credentials and every Python service
  connects anonymously — same namespaced topics, no ACL enforcement
  (`docs/RUN_TERMINAL.md`).
- **Rotation:** rotate `MQTT_AUTH_SECRET` in `.env.development`
  (`./deploy/bootstrap.sh --rotate-mqtt-password`), run `./deploy/sync-mqtt-auth.sh`
  and have clients re-login/`GET /auth/mqtt-credentials`. The old `sm` shared user is
  gone from the generated passwd.

### 6.2 Generated ACLs (per role)

`deploy/sync-mqtt-auth.sh` calls `api.mqtt_auth.acl_for_accounts` to generate
`mosquitto/acl` from `users` + `doctor_patients` (`api/mqtt_auth.py:120-232`). Loading
an `acl_file` flips Mosquitto to default-deny, so every permission is explicit:

| Account | Permissions |
|---|---|
| Patient (`p-<uuid>`) | `read patient/<own-uuid>/#`; `write patient/<own-uuid>/sleep/#`, `write patient/<own-uuid>/session/#`, `write patient/<own-uuid>/qos/ping` |

The patient can read its own namespace and write its own readings/session/ping, but
cannot forge its own `recommendation` or `qos/pong`, and cannot read or write another
patient's namespace.

| Account | Permissions |
|---|---|
| Doctor (`d-<uuid>`) | 3 read lines per `doctor_patients` link: `patient/<linked-uuid>/sleep/#`, `patient/<linked-uuid>/session/#`, `patient/<linked-uuid>/recommendation` |
| Admin (`a-<uuid>`) | read-only live view: `patient/+/sleep/#`, `patient/+/session/#`, `patient/+/recommendation` |
| `svc-ingest` | read `patient/+/sleep/#`, `patient/+/session/#` |
| `svc-echo` | read `patient/+/qos/ping`, write `patient/+/qos/pong` |
| `svc-ai` | write `patient/+/recommendation` |

`+` is Mosquitto's single-level wildcard. Doctor rules are generated per link (no
cross-patient doctor wildcard); the app also subscribes per linked patient. The
admin grant is read-only, so the admin Network screen shows `—` for latency and never
publishes a ping.

QA-verified on the pinned `eclipse-mosquitto:2.1.2-alpine` (2026-12-23): an
out-of-scope subscription may receive a SUBACK, but ACLs are enforced at
**delivery** — the unauthorized client received 0 messages (patient A subscribing
`patient/<B>/#` got no messages; cross-publishes were dropped).

### 6.3 Generated passwd + ACL sync (`deploy/sync-mqtt-auth.sh`)

```
DB (users, doctor_patients) + .env.development MQTT_AUTH_SECRET
        │  psql (host) or docker exec sleep-postgres psql (local TEST)
        ▼
derive passwords (stdlib HMAC via api/mqtt_auth.py) → mosquitto_passwd (pinned
eclipse-mosquitto:2.1.2-alpine) writes mosquitto/passwd; same rows write
mosquitto/acl; both owner 1883:1883, mode 600, atomic mv into place
        ▼
reload broker: docker kill -s HUP sleep-broker (compose restart broker fallback)
```

```bash
./deploy/sync-mqtt-auth.sh              # sync + SIGHUP reload
./deploy/sync-mqtt-auth.sh --dry-run    # counts + usernames only, no writes
./deploy/sync-mqtt-auth.sh --no-reload  # write files, skip broker reload
```

- **When to run:** fresh bootstrap; after `/auth/register`, `/auth/google` first
  sign-in, `/admin/users`, or account deletion; after `/auth/link-doctor` changes;
  after rotating `MQTT_AUTH_SECRET`. Dormant until then: a new account or link is
  rejected/unauthorised by the broker until the files are re-synced and reloaded.
- **Safe output:** passwords are piped to `mosquitto_passwd` over stdin — never
  printed, never in argv/logs (`deploy/sync-mqtt-auth.sh:270-290`).
- **Reload:** SIGHUP reloads both files on the pinned image (verified — comment at
  `deploy/sync-mqtt-auth.sh:311-312`); compose restart is the fallback. Reload may
  briefly disrupt live traffic — do onboarding outside demo minutes.
- **Local dev:** the native anonymous broker ignores passwd/ACL; the script is for the
  container stack (and `--dry-run` can be exercised locally without writing).

For an operator tap, derive a service credential locally without printing the secret
(the derivation reads `MQTT_AUTH_SECRET` from `.env.development` via `api.mqtt_auth`):

```bash
SECRET="$(grep '^MQTT_AUTH_SECRET=' .env.development | cut -d= -f2-)"
PW="$(MQTT_AUTH_SECRET="$SECRET" .venv-dev/bin/python -c \
  'import os; from api.mqtt_auth import credentials_for_service; print(credentials_for_service("ingest", os.environ["MQTT_AUTH_SECRET"])["password"])')"
mosquitto_sub -h <SERVER_IP> -p 1883 -t 'patient/+/sleep/#' -u svc-ingest -P "$PW" -v
```

`svc-ingest` can read `patient/+/sleep/#` and `patient/+/session/#` only. Use
`credentials_for_user("admin", "00000000-0000-0000-0000-000000000003", secret)` for
the admin read grant if recommendations are also needed.

---

## 7. Python Publisher — Example

Below is a minimal publisher that replays a dataset such as `data/sleep_data.csv` and classifies each row. It publishes to the namespaced topic; the real publisher (`publisher/publisher.py`) additionally derives credentials from `PATIENT_ID` + `MQTT_AUTH_SECRET` (`resolve_credentials`, `:68-81`) and falls back to an anonymous connection when the secret is unset:

```python
import csv, time, json
import paho.mqtt.client as mqtt

BROKER     = '192.168.1.139'
PORT       = 1883
PATIENT_ID = '00000000-0000-0000-0000-000000000002'   # app account UUID

client = mqtt.Client()
client.connect(BROKER, PORT)

stats = {'critical': 0, 'important': 0, 'normal': 0, 'background': 0, 'total': 0}

with open('data/sleep_data.csv') as f:
    reader = csv.DictReader(f)
    for row in reader:
        spo2       = float(row['bo'])      # processed SpO2 column
        heart_rate = float(row['hr'])
        # hrv and motion can be derived from other columns as needed

        # Tier classification
        if spo2 < 90:
            tier, tier_key, qos = 'Critical',   'critical',   2
            reason = f'SpO2 below critical threshold ({spo2:.0f}%)'
        elif spo2 < 95:
            tier, tier_key, qos = 'Important',  'important',  1
            reason = f'SpO2 in borderline range ({spo2:.0f}%)'
        else:
            tier, tier_key, qos = 'Normal',     'normal',     0
            reason = ''

        topic = f'patient/{PATIENT_ID}/sleep/{tier_key}'
        stats[tier_key] += 1
        stats['total']  += 1

        payload = json.dumps({
            'patientId': PATIENT_ID,
            'tier':      tier,
            'spo2':      round(spo2, 1),
            'heartRate': round(heart_rate, 1),
            'hrv':       35,          # derive from data if available
            'motion':    0,
            'timestamp': time.strftime('%I:%M %p'),
            'reason':    reason,
            'qos':       qos,
            'topic':     topic,
            'stats':     stats.copy(),
        })

        client.publish(topic, payload, qos=qos)
        print(f'[{tier}] spo2={spo2:.1f}% → {topic} (QoS {qos})')
        time.sleep(2)   # simulate 2-second reading interval
```

---

## 8. Reconnection (Implemented)

The app reconnects automatically. `onConnectionLost` marks the connection as down and schedules a retry with exponential backoff — `reconnectDelay` starts at 1 s and doubles up to `MAX_RECONNECT_DELAY` (10 s) — then re-subscribes to its desired topic set: the patient's own `patient/<own-uuid>/#`, the doctor's per-linked-patient topics, or the admin read grants, all at QoS 2 (`app/services/mqttService.js:50-83`).

Because the client connects with `cleanSession: false` (stable per-install client ID persisted in `AsyncStorage`) and Mosquitto runs with `persistence true`, QoS 1/2 messages published while the app was offline are queued and redelivered on reconnect. QoS 0 messages are not queued by design.

The backoff constants live at the top of `app/services/mqttService.js`.

> **Broker side:** queued messages are held for a client only as long as its session exists. Mosquitto's default `persistent_client_expiration` is unset (never expire); set it in `mosquitto.conf` if you want stale sessions reaped. The container broker sets `persistent_client_expiration 2h` (`mosquitto/mosquitto.conf:29`).

---

## 9. TLS / SSL (Not Configured)

The current setup uses unencrypted WebSocket (`useSSL: false`). This is acceptable on a local development LAN. For any real deployment, configure TLS:

1. Generate a certificate for your broker (self-signed for dev, CA-signed for prod).
2. Configure Mosquitto to use it on port 8883 (MQTTS) or 443 (WSS).
3. In `app/services/mqttService.js`: point `EXPO_PUBLIC_MQTT_URL` at `wss://<host>:<port>` (or set `useSSL: true` via the endpoint config).

The per-account credentials (§6.1) are sent on the MQTT CONNECT and the login response
over the API's transport — both plaintext until TLS termination is added. The password
is an HMAC of the server secret, not the secret itself, but TLS remains a pre-launch
item (`docs/design/real-use-hardening.md`, deferral D).
