# Connect IQ Stage 0 go/no-go spike — Venu 3 live-source watch-app

Throwaway Monkey C watch-app and owner protocol for **Stage 0** of
[`docs/design/ciq-venu3-live-source.md`](../../docs/design/ciq-venu3-live-source.md).
It exists only to measure the G1–G6 criteria; it is not the Stage 1 collector
and is not part of the shipped app.

Scope/behaviour guardrails baked into this spike:

- **Foreground watch-app only.** No `ServiceDelegate`, no background service.
- **No `Application.Storage`, no `ActivityRecording`.** Nothing is persisted on
  the watch; no FIT session is created.
- **No MQTT / sockets on the watch.** The only network path is
  `Communications.makeWebRequest` (HTTPS, one request at a time, proxied
  through Garmin Connect Mobile on the phone).
- **No plain-HTTP target.** A plain-HTTP LAN host is unusable from the device;
  the endpoint must be HTTPS. The default app property is the public HTTPS echo
  `https://postman-echo.com/post` (see [Endpoint and HTTPS](#endpoint-and-https)).
- **No raw biometric logs or keys in git.** Keep keys outside the repo and
  raw logs local only (see [After the run](#after-the-run)).

## Files

| Path | Purpose |
|---|---|
| `manifest.xml` | Watch-app manifest, target `venu3`, `minSdkVersion 3.2.0`, permissions `Sensor`, `SensorHistory`, `Communications`. (`SensorHistory` is required by the compiler for `SensorHistory.getOxygenSaturationHistory`; `Sensor` + `Communications` alone fail the build.) |
| `monkey.jungle` | Build config: manifest, strict typecheck, `source/` + `resources/`, `venu3` target; developer-key placeholder note (see below). |
| `source/SpikeApp.mc` | `AppBase`; enables the onboard OHR sensor, registers the `:heartBeatIntervals` sensor-data listener on start, forwards callbacks to the view, unregisters on stop. |
| `source/SpikeView.mc` | Aggregation + UI + POST burst + v5 probe sequence + SpO2 history read + compact device-log lines. |
| `source/SpikeDelegate.mc` | Menu (held lower-right) / swipe up/down → v5 diagnostic probe sequence; Select (including screen tap on Venu 3) → 10 sequential HTTPS POSTs. |
| `resources/resources.xml` | App property `endpoint` (default `https://postman-echo.com/post`), app name, launcher icon, settings entry. |
| `resources/images/launcher_icon.png` | 70×70 launcher icon (matches the Venu 3 launcherIcon hint). |

The app has three actions:

- **Select button (upper-right short-press)** — fires **10 sequential**
  `Communications.makeWebRequest` HTTPS POSTs of a small JSON aggregate body to
  the configured endpoint; logs each request's latency/code and shows running
  `tx n/10 ok k` and `lat <ms> max <ms> code <c>`.
- **Hold lower-right (Menu)** — runs the **v5 diagnostic probe sequence** (six
  one-at-a-time requests, see below); logs one `PROBE <n> <tag> code=<c> ms=<ms>
  dtype=...` line per probe and shows `prb <n>/6 c=<code>` appended to the `tx`
  line. Swipe up/down (`onNextPage`/`onPreviousPage`) also triggers the probe
  sequence if delivered.
- **SpO2 history read** — not bound in this diagnostic build (the SpO2 cadence
  measurement was already recorded in an earlier run).

The v5 probe sequence (Menu hold or swipe) fires each probe only after the
previous callback (or synchronous exception), all against postman-echo except
the last:

1. `GETJSON` — `GET https://postman-echo.com/get`, JSON response.
2. `GETTEXT` — `GET https://postman-echo.com/get`, plain-text response.
3. `POSTPARAMS` — `POST https://postman-echo.com/post` with params
   `{"probe" => "1"}`, JSON response, no `:body`, no custom headers.
4. `POSTBODYNH` — `POST https://postman-echo.com/post` with the burst-style JSON
   `:body`, JSON response, no `:headers`.
5. `POSTBODYH` — identical to the burst POST (JSON `:body` +
   `Content-Type: application/json` header).
6. `GETHTTPBIN` — `GET https://httpbin.org/get`, JSON response (second host).

Overlapping actions are ignored: the probe trigger does nothing while the POST
burst runs, and Select does nothing while probes run.

On-screen readout (updates once per second; `prb …` suffix appears after probes
have run):

```
SLEEP SPIKE
t 10.0m bat 85.0%
beats 620 cb 600
gap max 1200ms now 900ms
HR 62 RMSSD 48.3
tx 10/10 ok 10 prb 6/6 c=200
lat 412 max 900 code 200
spo2 n 24 age 12m
spo2 gap 60m
hold-menu PROBE sel POST
```

Notes on the implementation:

- R-R intervals arrive via
  `Sensor.registerSensorDataListener(method(:onSensorData), {:period => 1, :heartBeatIntervals => {:enabled => true}})`
  and are read from `SensorData.heartRateData.heartBeatIntervals` (ms).
- `max gap` is the largest completed gap between sensor callbacks; `now` is the
  current silence since the last callback (so a stalled stream is visible).
- `RMSSD` and `HR` are computed from the rolling 60 s window of received R-R
  intervals; `HR = 60000 / mean(RR)`.
- The device log gets a compact `RRLOG` line every 30 s
  (`RRLOG t=30s cb=31 bat=82.0 hdn=0 hie=0 rr=1012 998 ...`) plus one `POST ...` line per
  request and one `SPO2 ...` line per Menu press. The 30 s batching is
  deliberate: the app log cap on Venu 3 (API 5.2) is 5 KiB, so a 10-min run must
  stay compact.
- **v2 (after the first on-device run):** calls
  `Sensor.enableSensorType(Sensor.SENSOR_ONBOARD_HEARTRATE)` before registering
  the listener (firmware remedy for empty `heartBeatIntervals`), adds cumulative
  `hdn`/`hie` diagnostics to `RRLOG` (callbacks with `heartRateData` null vs
  `heartBeatIntervals` null/empty) and a one-shot `RROK t=<s> n=<n> first=<rr>`
  line when intervals first arrive; default endpoint moved to
  `https://postman-echo.com/post`.
- **v3:** `RRLOG` includes `bat=<x.x>` (`System.getSystemStats().battery`) every
  30 s so the G4 battery delta is captured in the device log, and the start line
  is `SPIKE start v3`.
- **v4 (diagnostic):** screen tap runs the six-probe sequence above and logs
  `PROBE <n> <tag> code=<c> ms=<ms> dtype=<dict|string|null|other>` per probe
  (plus `PROBE start`/`PROBE done`) to isolate whether any `makeWebRequest`
  succeeds from the watch/phone versus the POST request shape; Select keeps the
  10-POST burst.
- **v5:** the probe sequence moved off screen tap (the Venu 3 delivers a tap as
  `onSelect`, so the probes never ran) onto Menu (hold lower-right, proven on
  this watch by the earlier SpO2 read) and swipe up/down; `SPIKE start v5`. The
  SpO2 history read is no longer bound in this diagnostic build.
- **v6:** the burst POST omits the custom `Content-Type` header (`POSTBODYNH`
  returned `code=200` vs `POSTBODYH` `code=0` on the watch/phone, so header +
  `:body` is what broke `makeWebRequest`); `SPIKE start v6`, footer now reads
  `hold-menu PROBE sel POST`.
- `event`-style classification / `publisher` logic is **not** in this app —
  classification stays server-side in `publisher/tier_rules.py` (Stage 2).

## Endpoint and HTTPS

The watch cannot reach a local plain-HTTP stub: `makeWebRequest` requires HTTPS
and is proxied through Garmin Connect Mobile on the phone. Therefore the default
endpoint is a public HTTPS echo, `https://postman-echo.com/post`, defined as the app
property `endpoint` in `resources/resources.xml`. To point the spike at a
different **HTTPS** echo you control, either:

- edit the default in `resources/resources.xml` and rebuild, or
- change the `Echo endpoint URL` app setting in Garmin Connect (a settings entry
  is declared for the property) and sync the watch, or
- simplest if you do not want to touch settings: edit the property default and
  rebuild before sideloading.

The POST body contains only aggregate counters/estimates (sequence, elapsed ms,
beats, callbacks, max gap ms, HR bpm, RMSSD ms, SpO2 sample count) — no raw R-R
stream, no patient identifier, no token. If you do not want aggregates going to
a third-party echo, configure your own HTTPS endpoint instead of the public echo.

## 1. Prerequisites

- SDK (already installed): `$HOME/.Garmin/ConnectIQ/Sdks/connectiq-sdk-lin-9.3.1-2026-12-07-7ab200325`
- Device profile: `venu3` installed (`~/.Garmin/ConnectIQ/Devices/venu3/`).
  (`venu3s` is not installed on this machine; build only `venu3`.)
- Venu 3 (physical watch + USB cable) and an Android/iOS phone with Garmin
  Connect paired via Bluetooth for the POST measurement.
- No developer key exists yet — generate one next (owner step, outside the repo).

## 2. Generate the developer key

The compiler requires an RSA 4096-bit private key in PKCS#8 DER format. The key
path convention used by this spike is:

```
$HOME/connectiq-keys/developer_key.der
```

Generate it (exact SDK-documented commands):

```sh
mkdir -p "$HOME/connectiq-keys"
openssl genrsa -out "$HOME/connectiq-keys/developer_key.pem" 4096
openssl pkcs8 -topk8 -inform PEM -outform DER \
  -in "$HOME/connectiq-keys/developer_key.pem" \
  -out "$HOME/connectiq-keys/developer_key.der" \
  -nocrypt
```

Keep both files outside the repo; never commit them (the key is what signs your
watch app; losing it only affects updating this sideloaded spike, but keep it
anyway).

**About the "developer-key placeholder path" in `monkey.jungle`:** the Connect
IQ 9.3.1 jungle grammar has no `developerKey` property (the compiler rejects
unknown qualifier properties), so the key is supplied to `monkeyc` with `-y`.
`monkey.jungle` records a placeholder key path in a comment, and the build
command below passes the owner's key with `-y`.

## 3. Build for the venu3 target

From the repository root:

```sh
export CIQ_SDK="$HOME/.Garmin/ConnectIQ/Sdks/connectiq-sdk-lin-9.3.1-2026-12-07-7ab200325"
export CIQ_KEY="$HOME/connectiq-keys/developer_key.der"
mkdir -p connectiq/spike/bin
"$CIQ_SDK/bin/monkeyc" \
  -f connectiq/spike/monkey.jungle \
  -d venu3 \
  -o connectiq/spike/bin/SleepSpike.prg \
  -y "$CIQ_KEY" \
  -w
```

A clean build prints `BUILD SUCCESSFUL` and writes
`connectiq/spike/bin/SleepSpike.prg` (plus `.debug.xml`; `bin/` is gitignored).
The PRG basename matters: `SleepSpike.prg` expects the device log file
`SleepSpike.txt` (see §5).

**VS Code Monkey C extension path (optional):** open the `connectiq/spike`
folder in VS Code with Garmin's Monkey C extension installed, set
`Monkey C: Developer Key Path` to `$HOME/connectiq-keys/developer_key.der`,
select product `venu3`, and run *Monkey C: Build for Device*. Whatever PRG
basename the extension produces, the device log file must use that same
basename. The CLI command above is the reproducible path for the measured run.

**Compile check without the owner key:** `monkeyc` refuses to compile without
`-y` (`ERROR: The private key was not specified. Use command line option: -y.`),
so there is no keyless compile mode. Compiling against a throwaway key in a
temp directory is fine for syntax/typecheck verification; the owner still
generates the persistent key above for the signed PRG that is sideloaded.

## 4. Simulator-first smoke run

Start the simulator in one terminal:

```sh
"$CIQ_SDK/bin/connectiq" &
# (or run "$CIQ_SDK/bin/simulator" &)
```

Wait for the simulator window, then load the build:

```sh
"$CIQ_SDK/bin/monkeydo" connectiq/spike/bin/SleepSpike.prg venu3
```

In the simulator, turn on simulated sensor data: **Simulation menu → Activity
Data → Data Source → Data Simulation** (generates valid random values,
including HR/R-R data). Within a few seconds `beats`/`cb`/`HR`/`RMSSD` should
move. Keyboard mappings in the simulator include Enter for Select, `M` for
Menu, and Esc for Back; the probe sequence (Menu hold or swipe), POST burst,
and SpO2 actions can also be triggered from the simulator's virtual buttons.
`System.println` lines (`SPIKE start v6`, `ENABLE onboard=`, `RROK`, `RRLOG`,
`POST`, `PROBE`, `SPO2`) appear in the simulator console; the simulator has no
device log file requirement.

Use the simulator only for a smoke test: simulator web requests and battery do
**not** represent the phone-proxy latency or watch battery, so G3/G4 and the
Stage 0 acceptance run must be on the physical watch.

## 5. Sideload to the Venu 3 and run the 10-minute protocol

### Sideload (USB)

1. Connect the watch to the computer with a data-capable USB cable. Mount it
   (the watch exposes its file system over USB; depending on host/watch
   firmware it may enumerate as mass storage or MTP — use your file manager /
   `gio mount` if MTP).
2. Copy `connectiq/spike/bin/SleepSpike.prg` into the watch's apps folder:

   ```
   GARMIN/APPS/SleepSpike.prg
   ```

   (i.e. the `GARMIN/APPS/` folder on the watch file system).
3. **Create the device log file before launching** (the SDK requires the log
   file to exist and be named after the PRG):

   ```
   GARMIN/APPS/LOGS/SleepSpike.txt
   ```

   Create it empty (or with a single blank line). Without it,
   `System.println` output is not written on the device.
4. Eject/unmount safely and disconnect USB.
5. Make sure the phone is paired over Bluetooth, Garmin Connect is running, and
   the phone has internet access. The watch must stay within Bluetooth range.

### Controls

- **Hold the lower-right button (Menu)**: run the v5 diagnostic probe sequence
  (6 probes, one at a time: `GETJSON`, `GETTEXT`, `POSTPARAMS`, `POSTBODYNH`,
  `POSTBODYH`, `GETHTTPBIN`). Swiping up/down also triggers it if delivered by
  the firmware. The `tx` line shows `prb n/6 c=<code>`; wait for `prb 6/6`
  before triggering again.
- **Short-press upper-right button**: fire the 10 sequential HTTPS POSTs.
  `tx n/10` advances as each response returns; do not press again until it
  finishes (`tx 10/10`).
- **SpO2 history read**: not bound in this diagnostic build (SpO2 measurement
  already recorded); the screen `spo2` fields remain from the last read and the
  earlier `SPO2` log lines stay in the log.
- **Back/lower-right**: exits the app (do this only after recording the end
  readout and letting the log flush).

A screen tap is delivered as `onSelect` on the Venu 3, so it fires the 10-POST
burst rather than probes. A short press of lower-right is Back (exits the app)
— only hold it for the v5 probe sequence; holding upper-right opens the watch's
system Controls menu and does not reach the app (the Venu 3 maps `onMenu` to
the held lower-right; see `~/.Garmin/ConnectIQ/Devices/venu3/simulator.json`).

### 10-minute foreground protocol (worn on the wrist)

Do this with the watch on your wrist and the app in the foreground; screen
dimming is allowed and expected, but do not switch apps or let the app leave the
screen. Avoid interacting with notifications during the run (Do Not Disturb
recommended if notifications would cover the app).

1. **Prepare:** battery comfortably above ~50% (not charging) so the 10-min
   delta is visible; phone paired, Garmin Connect running, phone locked and in
   pocket for the POST test; watch on wrist.
2. **Start:** open **Sleep Spike** from the watch's apps list. Note wall-clock
   start time. Wait until `cb` is advancing (a few seconds). Write down the
   on-screen `bat <x>%` and `t 0.0m` (the app starts its own elapsed timer on
   launch).
3. **Leave it alone** and let the screen dim on its own. Do not press buttons or
   tap the screen; do not re-wake it manually. This is the G5 observation.
4. **At about t = 1–2 min** (once callbacks/beats are accumulating): with the
   **phone locked in pocket**, short-press the upper-right button once to fire
   the 10-POST burst. Confirm `tx` advances to `10/10` and note `ok` and the
   last latency/code; the per-request lines are in the log. Record whether the
   phone was locked/in pocket.
5. **SpO2 reads:** not bound in this diagnostic build (the SpO2 measurement was
   already recorded in an earlier run). Holding lower-right now runs the v5
   probe sequence instead, so do not trigger it for SpO2; record `spo2 n`, `age`,
   and `gap` from any earlier run's log if not already filled in.
6. **At t ≥ 10.0 min:** without touching buttons beyond what is needed, read
   the final screen values: `t`, `bat`, `beats`, `cb`, `gap max`, `HR`, `RMSSD`,
   `tx`/`ok`/`lat`/`max`/`code`, `spo2 n/age/gap`. Note the wall-clock end time and
   confirm the app was still foreground and the screen had dimmed without manual
   re-wake.
7. **Exit:** press Back to exit the app (this triggers `onStop` and unregisters
   the sensor listener).

### After the run

1. Remount the watch over USB and copy
   `GARMIN/APPS/LOGS/SleepSpike.txt` off the watch to a **local-only** place
   (e.g. `connectiq/spike/logs/`, which is gitignored, or outside the repo).
   **Never commit raw logs, keys, or personal biometric data.** The design
   invariant says raw captures and spike logs with personal biometrics are
   never committed; only redacted summaries go into the design note.
2. Verify the log covers ≥10 min: first and last `RRLOG t=…s` lines (30 s
   cadence) plus the `POST` and `SPO2` lines. Compute G1–G6 from the log and
   screen notes and fill in `MEASUREMENTS.md`.
3. A later task records the redacted, dated numbers into the design note's
   Stage 0 appendix.

If the watch app log file is missing or appears truncated: confirm the file was
created as `GARMIN/APPS/LOGS/SleepSpike.txt` (same basename as the PRG) and
that the run stayed within the 5 KiB log cap; the app's 30 s batching keeps a
10-min run inside it.

## Measurement template and G1–G6 mapping

The blank template the owner fills in during the run is
[`MEASUREMENTS.md`](MEASUREMENTS.md). Each row maps to one design-note
criterion; pass thresholds below are copied verbatim from
`docs/design/ciq-venu3-live-source.md` §5 (Stage 0).

| Criterion | Threshold / wording (verbatim from the design note) | Spike artifact/feature that measures it | Where to read it |
|---|---|---|---|
| **G1** | R-R callbacks arrive continuously across the 10-min foreground run with no silent gap >60 s. | `Sensor.registerSensorDataListener` + `SensorData.heartRateData.heartBeatIntervals`; `_callbacks`, `_maxGapMs`, `_lastCallbackMs`; screen `cb`, `gap max`, `gap now`; `RRLOG ... cb=...` every 30 s. | Screen + `RRLOG` lines in device log. Record first/last `RRLOG t`, total `cb`, `gap max`, any gaps >60 s. |
| **G2** | the captured interval log is exportable (device log or stub POSTs) and covers ≥10 min. | Batched `RRLOG t=<s>s cb=<n> rr=<ms list>` lines in `GARMIN/APPS/LOGS/SleepSpike.txt` (exported via USB); aggregate `POST` JSON also reaches the stub. | Device log file: first/last `t=`, count of `RRLOG` lines and RR values, coverage minutes, file size; plus at least one `POST ... code=2xx` / screen `tx 10/10 ok≥1`. |
| **G3** | `makeWebRequest` round-trip p95 ≤5 s through the phone proxy, succeeding with the phone locked in pocket state, ≥9/10 attempts. | Select (upper-right short-press) burst of 10 sequential `Communications.makeWebRequest` HTTPS POSTs (`_txSent`, `_txOk`, `_txLastLatencyMs`, `_txMaxLatencyMs`, `_txLastCode`); screen `tx n/10 ok k`, `lat ms max ms code c`; log `POST t=.. n=.. code=.. ms=..` per attempt. Menu hold/swipe runs the v5 diagnostic probe sequence (`PROBE` log lines). | Device log `POST` lines + screen; record all 10 latency ms/response codes, success count (2xx), p95 (for 10 samples nearest-rank p95 = max of the 10), phone locked state. |
| **G4** | battery delta over 10 min extrapolates to ≤30% over an 8-h night. Above that, overnight viability is **unproven**: either stop (no-go), or the owner explicitly descopes to a bounded daytime live demo — no overnight claim is made either way. | `System.getSystemStats().battery` shown on screen as `bat <x>%`; elapsed shown as `t <x>m` (starts at app launch). | Screen start/end `bat` and `t`; record battery delta %, elapsed min, extrapolated 8 h % = delta × 480 / elapsed_min. |
| **G5** | the foreground app survives 10 min with the screen dimmed without manual re-wake. | Foreground watch-app with 1 Hz UI refresh timer; no background service, no backlight/wake calls; `RRLOG` lines continuing proves the app is alive in foreground. | Observation during the run + last `RRLOG t=` ≥ 600 s; record screen dimmed yes/no, manual re-wake needed yes/no, app still foreground yes/no. |
| **G6** | SpO2 history cadence is measured and recorded (no threshold — it feeds the honesty statement, not the gate). | Earlier build's Menu action called `SensorHistory.getOxygenSaturationHistory` (24 h, newest first and logged `SPO2 t=.. n=.. age=.. gap=..`); not bound in the v5 diagnostic build (SpO2 measurement already recorded). | Earlier run's `SPO2` log lines + screen `spo2 n/age/gap`; record n, age, gap at both reads; conclude cadence (e.g. ≈ hourly or finer). No pass/fail threshold. |

Decision rule (from §5): any of **G1–G5 failing = no-go** — stop, record the
numbers, and the approved replay track continues unaffected. **G6 coarse**
(≈ hourly) does not stop the spike; it shrinks the claimed gain to HRV
resolution + live latency, and the owner must then confirm the design note's §7
"is it still worth it" question explicitly before Stage 1.

Stage 0 acceptance (also from §5): ≥10 min of logged beat intervals captured
**on-device** (not simulator-only) and a POST reaching the stub endpoint; all
measured numbers recorded back into the design note (redacted, dated appendix).
