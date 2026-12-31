# Connect IQ collector — Venu 3 live-source watch-app (pairing + Stage 1)

Monkey C foreground watch-app for **Stage 1** of
[`docs/design/ciq-venu3-live-source.md`](../../docs/design/ciq-venu3-live-source.md),
plus the in-app pairing state machine from
[`docs/design/ciq-in-app-onboarding-and-unified-devices.md`](../../docs/design/ciq-in-app-onboarding-and-unified-devices.md)
(§5.5). `connectiq/spike/` is the Stage 0 archive; this package
(`connectiq/collector/`) is the Stage 1 collector.

What it does:

- Samples onboard R-R intervals and accelerometer at 1 s periods in the
  foreground and aggregates **one row per 1-minute epoch**:
  - `hr` = `60000 / mean(RR)` (bpm, 1 decimal)
  - `hrv` = RMSSD = `sqrt(mean((RR[i] - RR[i-1])^2))` over the minute's
    intervals (ms, 1 decimal)
  - `motion` = mean `| |a| - 1.0 |` over the minute's accelerometer samples in
    g (2 decimals; x/y/z arrive in milli-G, divided by 1000)
  - `spo2` = newest `SensorHistory.getOxygenSaturationHistory` sample's `.data`
    (hourly cadence, held across minutes; a row is skipped with `WAITSPO2`
    until any SpO2 sample has been read)
  - `event` = `unlabeled` always
- Skips a minute with fewer than 2 R-R intervals (`NODATA`) instead of emitting
  fabricated `hr=0`/`hrv=0` rows.
- Builds each row and session payload as a Monkey C **Dictionary** (`hr`/`hrv`/
  `spo2` rounded to 1 decimal, `motion` to 2) and queues it in a 120-item
  pending buffer; uploads sequentially (one request in flight) over HTTPS via
  `Communications.makeWebRequest`, proxied through Garmin Connect Mobile on
  the phone. The Dictionary is passed as the `parameters` argument with
  `:headers {"Content-Type" => Communications.REQUEST_CONTENT_TYPE_JSON}`, so
  the SDK serializes it as the JSON request body (Garmin's documented JSON
  REST path). The `:body` option is "supported since CIQ 6.0.3"; the Venu 3 is
  CIQ API 5.2.0, so `:body` is ignored and a `:body` POST arrives with
  `content-length: 0` (observed on device). HTTP 200 removes/counts the item;
  non-200 keeps it and retries with a 30 s → 60 s capped backoff. If the buffer
  is full the oldest item is dropped and logged (`DROP`).
- Session lifecycle events: when `sessionEndpoint` is non-empty, app launch
  enqueues the payload `{"sessionId":"<id>","deviceId":"<id>","event":"start"}`
  to `sessionEndpoint` and `onSessionEnd` enqueues
  `{"sessionId":"<id>","deviceId":"<id>","event":"end","totalReadings":<n>}`
  (rows produced this session). Both ride the same sequential uploader,
  Dictionary parameters / JSON Content-Type header transport and
  retry/backoff queue as rows; `sessionId` is the raw watch id, which the
  bridge maps to the UUID stored in `sessions.session_id`.
- Pairing state machine (in-app onboarding): boots into **COLLECTING** when a
  token, device id **and endpoint** are all present (`Application.Storage`
  `ciq_*` keys first, else the legacy `.SET` app properties; `sessionEndpoint`
  stays optional); any missing piece → **PAIR_REQUEST** → POST
  `<apiBase>/ciq/pair/request` (retry 30 s on failure) → **PAIR_WAIT** shows
  the code `XXXX-XXXX` + countdown and polls `<apiBase>/ciq/pair/claim` every
  5 s (202 pending; 429 honors `retryAfterSeconds`; 404/410 or local expiry
  requests a new code). A claimed response persists `ciq_token`,
  `ciq_device_id`, `ciq_endpoint`, `ciq_session_endpoint` and starts
  collecting. Any upload `401` clears the `ciq_*` Storage keys + pending queue
  and re-enters pairing (`PAIRREVOKE`).
- Token/auth: the paired flow holds the claimed device-scoped token
  (`smon_ciq_v1_…`, returned once) and device id (`ciq-<uuid4>`); it is added
  to the row and session payload Dictionaries as a `"token"` key (serialized
  in the JSON body). Legacy `.SET` provisioning (`token` = 12 h patient JWT,
  `deviceId` = `venu3-ciq-001`) still works as a per-key fallback when the
  matching `ciq_*` Storage key is empty. **No `"token"` Storage mirror**
  anymore — only the four `ciq_*` Storage keys are written/read.

**Transport honesty:** the watch never speaks MQTT. The only network path is
`makeWebRequest` (HTTPS, one at a time) through the phone; this leg is outside
the MQTT QoS evaluation. Rows are a live vitals relay into the existing
pipeline (Stage 2 bridge). Pairing changes only how the watch obtains
credentials — no transport claim changes.

## Files

| Path | Purpose |
|---|---|
| `manifest.xml` | Watch-app manifest: `venu3`, `minSdkVersion 3.2.0`, permissions `Sensor`, `SensorHistory`, `Communications`, new app id, entry `CollectorApp`. |
| `monkey.jungle` | Build config: manifest, strict typecheck, `source/` + `resources/`. |
| `source/CollectorApp.mc` | `AppBase`: logs `COLLECTOR start`, guard-enables onboard HR (`Sensor.enableSensorType(Sensor.SENSOR_ONBOARD_HEARTRATE)`), registers the sensor-data listener (`:period => 1`, `:heartBeatIntervals => {:enabled => true}`, `:accelerometer => {:enabled => true, :sampleRate => 25}`), forwards callbacks; `onStop` calls the session-end flush and unregisters. |
| `source/CollectorView.mc` | Pairing state machine (COLLECTING / PAIR_REQUEST / PAIR_WAIT, `ciq_*` Storage keys vs legacy property fallback, 401 → re-pair), 1-min aggregation, row/session payload Dictionaries, SpO2 history read, pending queue, sequential uploader (parameters Dictionary + JSON `Content-Type` header) with retry, 30-s collecting timer / 1-s pairing timer, foreground UI (collecting + pairing screens), compact device-log lines. |
| `source/CollectorDelegate.mc` | `BehaviorDelegate`: `onSelect` (upper-right short press / screen tap on Venu 3) triggers an immediate flush attempt; default Back exits. |
| `resources/resources.xml` | App properties `apiBase` (pairing API base URL, default empty), `endpoint` (default `https://postman-echo.com/post`, legacy), `sessionEndpoint` (default empty = session events off), `token` (default empty, legacy), `deviceId` (default now empty — pairing mints `ciq-<uuid4>`), app name, launcher icon, settings entries. |
| `resources/images/launcher_icon.png` | Launcher icon (copy of the spike's icon). |

## 1. Build

From the repository root:

```sh
export CIQ_SDK="$HOME/.Garmin/ConnectIQ/Sdks/connectiq-sdk-lin-9.3.1-2026-12-07-7ab200325"
export CIQ_KEY="$HOME/connectiq-keys/developer_key.der"
mkdir -p connectiq/collector/bin
"$CIQ_SDK/bin/monkeyc" \
  -f connectiq/collector/monkey.jungle \
  -d venu3 \
  -o connectiq/collector/bin/SleepCollector.prg \
  -y "$CIQ_KEY" \
  -w
```

A clean build prints `BUILD SUCCESSFUL` and writes
`connectiq/collector/bin/SleepCollector.prg` (plus `.debug.xml` and generated
intermediates; `collector/bin/` is gitignored). The PRG basename matters: the
device log file is `SleepCollector.txt` / `SleepCollector.BAK`.

The developer key is supplied with `-y` (the CIQ 9.3.1 jungle grammar has no
`developerKey` property). Keep keys outside the repo.

## 2. Sideload to the Venu 3

1. Connect the watch over a data-capable USB cable and mount it (mass storage
   or MTP; on MTP use `mtp-sendfile` / `gio mount`).
2. Copy the PRG into the watch apps folder:
   - MTP: `mtp-sendfile connectiq/collector/bin/SleepCollector.prg GARMIN/Apps/SleepCollector.prg`
   - Mass storage: copy to `GARMIN/APPS/SleepCollector.prg`.
   - On the Venu 3, apps placed in `GARMIN/Apps` can be auto-moved by the
     firmware to `GARMIN/MEDIA`; if `Sleep Collector` does not appear in the
     apps list, check there or recopy.
3. **Create the device log file before launching** (same basename as the PRG):
   `GARMIN/APPS/LOGS/SleepCollector.txt` (empty or a single blank line). The
   log is capped at 5 KiB and rotates to `.BAK`; without this file
   `System.println` output is not written on the device.
4. Eject/unmount safely and disconnect USB.
5. Phone paired over Bluetooth, Garmin Connect running, phone has internet.

### App properties / settings

- `apiBase` (default **empty**) is the pairing API base URL — the collector
  calls `<apiBase>/ciq/pair/request` and `<apiBase>/ciq/pair/claim` (trailing
  slash stripped; plain HTTP is unusable from the watch, it must be the
  HTTPS host reachable through Garmin Connect Mobile). With `apiBase` empty
  the watch shows `PAIR ERR` and logs `PAIRERR apiBase`, retrying every 30 s.
  Set it via `deploy/ciq-provision.py --api-base URL` or the Garmin Connect
  settings page. The claim response also returns `endpoint`/`sessionEndpoint`;
  if those are absent the collector falls back to
  `<apiBase>/ciq/reading` + `<apiBase>/ciq/session`.
- `endpoint` default is `https://postman-echo.com/post` (legacy Stage 1 stub
  testing; paired watches use the claimed endpoint instead). To capture legacy
  rows, point it at an HTTPS echo/bin you control.
- `sessionEndpoint` default is empty (legacy session start/end events
  disabled). Paired watches use the claimed session endpoint. For legacy
  provisioning set it to `https://<host>/ciq/session`.
- `token` default is empty (legacy staging `.SET` provisioning: a 12 h
  patient JWT). When non-empty and no `ciq_token` Storage key exists it is
  included in each row and session JSON as `"token":"..."`. Never commit a
  token. It is no longer mirrored into `Application.Storage`.
- `deviceId` default is now **empty** (was `venu3-ciq-001`). The paired flow
  uses the server-minted `ciq-<uuid4>` returned by the claim; `venu3-ciq-001`
  is only the legacy staging value (`deploy/ciq-provision.py --device-id
  venu3-ciq-001`) and is backfilled as a legacy source (`docs/DATABASE.md`).
- **Boot precedence:** `Application.Storage` keys `ciq_token`,
  `ciq_device_id`, `ciq_endpoint`, `ciq_session_endpoint` (written on a
  successful claim) win over the app properties `token`, `deviceId`,
  `endpoint`, `sessionEndpoint` (per-key fallback). Collecting starts only
  when **token, deviceId and endpoint are all non-empty**; if any of the three
  is missing the app enters pairing mode instead of stalling on rows with no
  endpoint (`sessionEndpoint` remains optional).
- App properties persist across sideload upgrades in
  `GARMIN/APPS/SETTINGS/SleepCollector.SET`; a changed default in
  `resources.xml` only applies after deleting that file (or setting the
  property). **Moving an existing `.SET`-provisioned watch to pairing:**
  delete `GARMIN/APPS/SETTINGS/SleepCollector.SET` (or clear its old
  `venu3-ciq-001`/JWT values) and set `apiBase`, otherwise the persisted
  legacy `token`+`deviceId` override the new empty defaults and the watch
  keeps the legacy path. An upload `401` (expired/revoked legacy JWT) also
  clears the in-memory credentials and enters pairing, but the `.SET` values
  reload on the next launch until paired (paired `ciq_*` Storage keys then
  take precedence).

## 3. Controls

- **Upper-right short press** (or screen tap): `onSelect` → immediate flush
  attempt of the pending queue (screen footer `sel flush`).
- **Lower-right short press**: Back → exits the app (`onStop` attempts a
  session-end flush, logs `SESSIONEND sent=<n> pending=<n>`, unregisters the
  sensor listener).
- Holding buttons is not needed.

## 4. Stage 1 acceptance run (≥30 min foreground + tether-drop test)

The watch must already be collecting before this run: either paired in-app
(§7, shows the pairing screen until the code is confirmed in SleepMonitor and
claimed) or legacy `.SET`-provisioned. The watch must stay foreground (screen
may dim) and on the wrist; do not switch apps or re-wake it manually. Phone must stay online for the upload
leg. The default `postman-echo.com` echo returns 200 but does not keep rows;
use an HTTPS bin/bridge endpoint you control if you need to inspect the
received row JSON (keep raw payloads local-only — they contain biometrics).

1. **Start:** open **Sleep Collector** from the watch apps list; note the
   wall-clock start time. Watch for `COLLECTOR start` / `ENABLE onboard=` in
   the log and the screen showing `SLEEP COLLECTOR`, `t 0.0m bat <x.x>%`,
   `rows 0/0`, `beats 0`.
2. **R-R launch quirk (Stage 0):** `heartBeatIntervals` is intermittently
   empty at launch. Wait ~30 s: if `beats` stays 0 the screen shows
   `NO RR - relaunch`. **Exit (lower-right short press) and relaunch** until
   `beats` advances (`RROK t=<s>s n=<n>` in the log). Do not run the protocol
   on a launch with no beats.
3. **Normal minute cadence:** after the first full minute a row is logged
   (`ROW t=... seq=1 spo2=... hr=... hrv=... mo=...`) and POSTed
   (`POST seq=1 code=200 ms=...`); screen `rows <sent>/<pending>` advances,
   `last <hr>/<hrv>/<spo2>/<mo>` updates, state line shows
   `st READY code 200`. Expect ~1 row per minute. If `spo2` history has no
   sample at all, the state shows `WAITSPO2` and rows are skipped (not
   fabricated) — check that the watch has SpO2 history enabled.
4. **Tether-drop test (mid-run):** after a few successful rows, take the
   phone offline for ~3 minutes (airplane mode or Bluetooth off, with Garmin
   Connect unable to reach the watch). The watch keeps collecting; new rows
   accumulate in `rows <sent>/<pending>` (pending rises) and the log shows
   non-200 POST attempts (`POST seq=<n> code=<c> ms=<ms>`, code 0/negative
   for phone offline). Retries occur on the 30-s tick with backoff capped at
   60 s. Bring the phone back online: pending rows flush sequentially (one
   request at a time), each logged `POST ... code=200`, `rows sent/pending`
   drains, and **no rows are lost** (pending buffer holds up to 120 rows;
   beyond that the oldest is dropped and logged `DROP seq=<n>`).
5. **End (≥30 min):** read the final screen values (`t`, `bat`, `rows`,
   `last`, `beats`, `st ... code ...`) and note the wall-clock end time.
   Exit with lower-right short press; the log ends with
   `SESSIONEND sent=<n> pending=<n>` (best-effort final flush attempted).
6. **Export logs:** remount over USB/MTP and copy
   `GARMIN/APPS/LOGS/SleepCollector.txt` and `SleepCollector.BAK` off the
   watch to a local-only location **outside the repo** (never commit raw logs
   or personal biometrics). Only redacted summaries go into the design note.

### What to look for on screen

```
SLEEP COLLECTOR
t 30.0m bat 94.0%
rows 30/0
last 62.4/48.3/96.0/0.12
beats 1900
st READY code 200
sel flush
```

- `st NO RR - relaunch` → relaunch (Stage 0 empty-interval quirk).
- `st WAITSPO2 code ...` → no SpO2 history sample has been read; rows are
  skipped until one appears.
- `rows <sent>/<pending>` → `pending` > 0 during a tether drop; should drain
  back to 0 after reconnect (or with `sel flush`).
- `code <c>` → last POST response code (`200` ok; `0`/negative error).

### Device-log lines (compact, 5 KiB cap)

- `COLLECTOR start`
- `ENABLE onboard=true|false`
- `RROK t=<s>s n=<n>` — first R-R batch received
- `ACCOK t=<s>s n=<n>` — first accelerometer batch received
- `ROW t=<elapsedSec>s seq=<n> spo2=<x.x> hr=<x.x> hrv=<x.x> mo=<x.xx>`
- `POST seq=<n> code=<c> ms=<ms>`
- `SESSSTART` / `SESSEND sent=<n>` — session event enqueued
- `SESSPOST event=<start|end> code=<c> ms=<ms>` — session event POST result
- `NODATA t=<s>s n=<count>` — skipped minute (<2 R-R intervals)
- `WAITSPO2 t=<s>s` — skipped minute (no SpO2 sample ever read)
- `DROP seq=<n>` — ring buffer full, oldest row dropped
- `SESSIONEND sent=<n> pending=<n>`
- `PAIRREQ exp=<seconds>` — pairing code received (server TTL, `expiresInSeconds`)
- `PAIRCLM code=<c>` — claim poll result (`202` pending, `200` claimed,
  `404`/`410` → new code, `429` rate-limited / polled too fast)
- `PAIRED` — claimed credentials persisted; collecting starts
- `PAIREXP` — code expired locally or claim returned `404`/`410`; new code
- `PAIRREVOKE` — upload `401`: stored `ciq_*` credentials cleared, pending
  rows dropped, pairing restarts
- `PAIRERR apiBase` — `apiBase` property empty (retry 30 s);
  `PAIRERR req=<c>` — pair-request failed (response code, `-1` network, retry
  30 s); `PAIRERR claim=<c>` — claim network/non-200 error with 10 s → 30 s
  backoff

Pairing never logs the code or the token — only status/response codes.
Pairing screen lines (`_drawPairing`, while not collecting):

```
SLEEP COLLECTOR
PAIR WATCH
CODE XXXX-XXXX      (CODE -- before the first code)
expires M:SS        (--:-- before the first code)
enter in app
waiting...          (state line: waiting... | PAIR ERR | CODE EXPIRED)
```

The collecting screen is unchanged from the 7-line list above.

Each row/session payload Dictionary is serialized by `makeWebRequest` to the
JSON bodies below (`Content-Type: application/json`, sent via the `parameters`
argument — see the CIQ 6.0.3 `:body` limitation above).

Row JSON body (wire contract for Stage 2 / the bridge; shown for the paired
flow with a server-minted `ciq-<uuid4>` device id and a device token):

```json
{"sessionId":"ciq-<...>","deviceId":"ciq-<uuid4>","seq":1,"elapsedSec":60,"spo2":96.0,"hr":62.4,"hrv":48.3,"motion":0.12,"event":"unlabeled","token":"smon_ciq_v1_<43 chars>"}
```

with `,"token":"<token>"` appended before the closing brace when the token is
non-empty. The legacy `.SET` staging flow uses `deviceId=venu3-ciq-001` and a
12 h patient JWT as `token` (transitional; the paired flow is the production
path).

Session event JSON bodies (wire contract for `/ciq/session`, paired flow):

```json
{"sessionId":"ciq-<...>","deviceId":"ciq-<uuid4>","event":"start","token":"smon_ciq_v1_<43 chars>"}
{"sessionId":"ciq-<...>","deviceId":"ciq-<uuid4>","event":"end","totalReadings":30,"token":"smon_ciq_v1_<43 chars>"}
```

with `,"token":"<token>"` appended before the closing brace when the token is
non-empty (`totalReadings` is rows produced this session). The bridge maps
`sessionId` to a UUID and attaches `startedAt`/`endedAt`.

## 5. Stage 1 acceptance checklist

- [ ] ≥30-min foreground run on the physical Venu 3, phone online.
- [ ] Stub endpoint receives rows at ~1/min for the run duration (HTTP 200).
- [ ] Each row matches the payload contract (fields above); `event` is always
      `unlabeled`.
- [ ] `hrv` values are plausible resting RMSSD (tens of ms, varying — not
      constants).
- [ ] No crash; app survives in the foreground with the screen dimmed.
- [ ] Tether-drop test: pending rows flush after reconnect and none are lost
      (within the 120-row buffer).
- [ ] Raw logs exported local-only; redacted summary ready for the design
      note (a later doc task appends the Stage 1 evidence).

## 6. SDK assumptions (confirmed on device 2026-12-31)

Verified against the CIQ 9.3.1 SDK docs at build time (compile is clean):

- `Sensor.registerSensorDataListener` option shape:
  `:period => 1`, `:heartBeatIntervals => {:enabled => true}`,
  `:accelerometer => {:enabled => true, :sampleRate => 25}` (the SDK doc
  example uses exactly this shape; max sample rate 25 assumed for Venu 3).
- `Sensor.AccelerometerData.x/y/z` are `Array<Number>` in **milli-G**
  (1000 = 1 g), accessed via `SensorData.accelerometerData`.
- `SensorHistory.getOxygenSaturationHistory({:period => new Time.Duration(86400), :order => SensorHistory.ORDER_NEWEST_FIRST})`
  sample `.data` is the SpO2 percentage value.

Verified on the physical Venu 3 (2026-12-31 A4 run, staging — redacted
results in `docs/design/ciq-in-app-onboarding-and-unified-devices.md` §10;
raw device log kept local-only):

- Simultaneous accelerometer + `heartBeatIntervals` delivery in the same
  `SensorData` callback: log shows `ACCOK t=1s n=25` and rows carry non-zero
  `mo=` values.
- `makeWebRequest` JSON body uploads: Dictionary in `parameters` +
  `:headers {"Content-Type" => Communications.REQUEST_CONTENT_TYPE_JSON}`
  (the SDK's documented JSON REST request pattern). The `:body` option is
  "supported since CIQ 6.0.3" (per SDK 9.3.1 docs) while the Venu 3 is CIQ
  API 5.2.0, so `:body` is ignored on this device and the POST arrives with
  `content-length: 0`; do not reintroduce `:body`. Pair request/claim, session
  and rows all returned `200` through Garmin Connect Mobile.
- SpO2 history `.data` is percent on device (rows at `spo2=93.0`).
- **Pairing transport:** `/ciq/pair/request` → 5 s `/ciq/pair/claim` polling
  (`PAIRCLM code=202` ×3 → `200`) → `PAIRED` → session/rows `200`; after
  source removal the upload `401` → `PAIRREVOKE` → new code → re-pair all
  worked on device.
- **Pairing screen legibility:** the `XXXX-XXXX` code and countdown
  (`PAIR WATCH`, `CODE XXXX-XXXX`, `expires M:SS`, `enter in app`,
  `waiting...`) were readable at wrist distance; the owner read and entered
  the code.

**Monkey C string comparisons (regression guard):** `==` on `String` is
reference equality, not value equality — use `.equals(...)` for every string
state/kind/status check and keep the pairing mode a **numeric enum**
(`MODE_COLLECTING=0`, `MODE_PAIR_REQUEST=1`, `MODE_PAIR_WAIT=2`;
`CollectorView.mc:27-29`). The pre-fix `==` comparisons silently evaluated
false on device (watch stuck at `CODE --`; the old `SESSEND sent=0` after 187
uploads was the same latent bug); fixed in `25cd35f` (9 `.equals(...)`
conversions). The state machine was exercised in the Connect IQ simulator
against staging before the watch retry.

Still not covered by the 2026-12-31 A4 run: the full ≥30-min foreground +
tether-drop acceptance run (§4), long-duration battery/overnight behaviour,
and legacy `.SET` provisioning on the physical watch.

## 7. Provisioning (app properties via SET — no rebuild)

The collector PRG is token-free: `apiBase`, `endpoint`, `sessionEndpoint`,
`deviceId` and `token` are read as app properties at launch
(`Properties.getValue`), so nothing deployment-specific is baked into the
binary and the same `SleepCollector.prg` works for any patient/endpoint. (No
separate E2E PRG with compiled-in URL/token is needed — changing values never
requires a Monkey C rebuild or re-sideload.)

There are two ways a watch gets credentials:

1. **In-app pairing (production flow).** On a fresh watch (no paired `ciq_*`
   Storage keys and no legacy token + deviceId + endpoint properties) the app
   requests a code from `apiBase`, displays it, and the patient enters it in
   SleepMonitor → My Device → Add Connect IQ watch. The watch then claims a
   device token + its server-minted `ciq-<uuid4>` device id + endpoints and
   persists them in `Application.Storage` (`ciq_token`, `ciq_device_id`,
   `ciq_endpoint`, `ciq_session_endpoint`); those keys take precedence over
   `.SET` properties afterwards. `apiBase` must be set (see below) — empty
   shows `PAIR ERR` / logs `PAIRERR apiBase`. On the API side set
   `CIQ_PUBLIC_BASE_URL` to the public HTTPS base when behind a tunnel/proxy
   (behind cloudflared uvicorn does not trust the forwarded proto, so the
   claim returns `http://…` endpoints without it; `docs/DEMO_SETUP.md` §7.5).
2. **Legacy staging `.SET` provisioning (unchanged, transitional).**
   `deploy/ciq-provision.py` logs in via `POST /auth/login` for a fresh
   patient JWT (12 h TTL), writes the string properties into
   `GARMIN/Apps/SETTINGS/SleepCollector.SET`, and with `--push` uploads it
   over MTP via `mtp-sendfile <file> /GARMIN/Apps/SETTINGS`:

   ```sh
   deploy/ciq-provision.py --api-url http://103.40.205.212:8000 --email patient2@sleep.com --password … \
      --base-url https://<tunnel>.trycloudflare.com --device-id venu3-ciq-001 --push
   ```

   - The five properties are `apiBase`, `endpoint`, `sessionEndpoint`,
     `deviceId` and `token`. The default `--device-id` is unchanged
     (`venu3-ciq-001`, legacy staging fallback — do not use it to provision
     production watches; pairing mints a unique `ciq-<uuid4>`).
   - **`--api-base URL`** writes the `apiBase` property (trailing slash
     stripped; printed by `--show`). **Standalone** (`--api-base` without
     `--base-url`/`--endpoint`) writes a **pairing-only `.SET`** —
     `apiBase` set and `endpoint`, `sessionEndpoint`, `deviceId`, `token`
     explicitly empty (overriding defaults) — and needs **no login or
     credentials** (`--token`/`--device-id` are ignored in that mode):

     ```sh
     deploy/ciq-provision.py --api-base https://<host> --push
     ```

     The watch then boots straight into pairing. Combined with
     `--base-url`/`--endpoint`, the script writes both the pairing base and
     the legacy properties (legacy provisioning unchanged); such a watch
     keeps collecting via the legacy properties until an upload `401` (JWT
     expiry or source removal) moves it to pairing.
   - `--base-url U` derives `endpoint=<U>/ciq/reading` and
     `sessionEndpoint=<U>/ciq/session`; use `--endpoint URL
     [--session-endpoint URL]` for explicit URLs.
   - `--token TOKEN` skips login and embeds an existing token; `--out PATH`
     writes the `SleepCollector.SET` to a chosen path (default: a temp dir).
   - `--show FILE` decodes an existing `.SET` and prints `key=value` with the
     token redacted (`apiBase=…` is printed when present).
   - **Relaunch the watch app afterwards** (exit, then reopen) so it reads the
     new properties. The legacy JWT expires after 12 h — re-run the script
     (with `--push`) to refresh it; the device must be bound to the token's
     patient (`POST /devices/bind`).

**Deleting `.SET` moves a watch to pairing.** Removing
`GARMIN/APPS/SETTINGS/SleepCollector.SET` clears the persisted legacy
properties (`token`, `deviceId` and `apiBase` all revert to their
`resources.xml` defaults — `apiBase` empty); set `apiBase` again with a
standalone `--api-base https://<host>` pairing-only `.SET` (above) or the
Garmin Connect settings page, and the collector enters pairing mode.

## 8. Sleep labelling (post-hoc)

CIQ live rows stay unlabelled in transit (`event = unlabeled`; no apnea or
stage claim, and no tier/classification change). After a night,
`garmin/ciq_sleep_label.py` derives an offline `phase` column — `sleep` when
the row's UTC `ts` falls in Garmin's recorded sleep window
`[sleepStart, sleepEnd)`, else `awake` — from the Personal API `dailySleep`
record (`--daily-sleep` accepts either the raw
`data/garmin/raw/<date>/sleep.json` or the normalised
`data/garmin/<date>.json`), then prints row counts and mean HR/HRV/SpO2 per
phase. It changes no schema and never feeds `phase` back into ingest or
`classify`; with only daytime staging sessions so far, a real run labels
every row `awake` (expected). Run it directly against a staging session
(psycopg2 imported lazily; stdlib-only otherwise):

```sh
.venv-dev/bin/python -m garmin.ciq_sleep_label \
  --session-id <session-uuid> --database-url "$DATABASE_URL" \
  --daily-sleep data/garmin/2026-12-23.json --out labelled.csv
```

Or export the session rows from Postgres to CSV and use the stdlib-only path
(`--sleep-start`/`--sleep-end` ISO timestamps can replace `--daily-sleep`;
without `--out` the CSV is on stdout and the summary on stderr):

```sh
psql "$DATABASE_URL" -c "\copy (SELECT seq, ts, published_at, spo2, heart_rate, hrv, motion, tier, qos FROM readings WHERE session_id = '<session-uuid>' ORDER BY seq) TO 'session.csv' CSV HEADER"
.venv-dev/bin/python -m garmin.ciq_sleep_label --rows-csv session.csv \
  --daily-sleep data/garmin/2026-12-23.json --out labelled.csv
```
