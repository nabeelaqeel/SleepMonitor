# Design: Connect IQ (Monkey C) live watch source on Garmin Venu 3 — approved scope amendment + bounded feasibility spike

Status: **APPROVED — scope amended 2026-12-28 (owner + supervisor); the
Connect IQ live watch source is in scope for FYP 2 as an additive,
non-demo-blocking workstream. Stage 0 GO (2026-12-31 — G1–G5 pass, G6
recorded), Stage 1 completed, Stage 2 completed, Stage 3 live E2E completed
(accepted with caveats), Stage 4 applied — see "Stage 0 results
(2026-12-31) — GO" and "Stage 1–3 results (2026-12-31)" below.** Connect IQ
was rejected as Option 3 in `docs/design/garmin-venu3-integration.md:125`
(the recorded rejection remains the historical 2026-12-23 decision) and that
rejection is amended at `:662`; the garmin status header records the
2026-12-28 amendment at `:3-9`. The precedent for changing scope is the
2026-12-23 amendment mechanism — the Garmin Personal-API pilot was
"explicitly approved as pilot scope expansion by owner + supervisor on
2026-12-23" and recorded at `docs/design/real-use-hardening.md:31-40`; the
approved replay design records its own owner sign-off the same way
(`docs/design/garmin-venu3-integration.md:3-9`). The scope gate is satisfied;
the technical Stage 0 go/no-go was completed 2026-12-31 — GO (G1–G5 pass, G6
recorded; see "Stage 0 results (2026-12-31) — GO" below). Stages 1–4 are now
recorded below against their acceptance criteria; Stage 3's live E2E is
accepted with the caveats listed there, and the deterministic dual-stream
replay remains the demo backbone/fallback.

Why this amendment exists: the Option 3 rejection
(`garmin-venu3-integration.md:125`) rested partly on the claim that no
HRV/R-MSSD data is exposed to third-party apps. That claim was inaccurate;
that row was corrected on 2026-12-28, and this design assumes the corrected
facts below. The owner has decided they want a Connect IQ watch app — this
note records the approved, bounded way to get one without breaking any
locked decision or the evaluation methodology.

## 1. Verified technical facts (official SDK docs, checked 2026-12-28)

Reused from the owner-verified fact base; do not re-research:

- **Beat-to-beat R-R intervals ARE exposed to third-party apps on Venu 3/3S.**
  `Sensor.HeartRateData.heartBeatIntervals` (ms array, API 3.0.0), registered
  via `Sensor.registerSensorDataListener({:heartBeatIntervals => {:enabled => true}})`
  (API 2.3.0), delivered on the `Sensor.SensorData.heartRateData` callback.
  There is no API for Garmin's Firstbeat HRV Status (native-only), but
  **on-device RMSSD is derivable** from the R-R stream.
  (developer.garmin.com/connect-iq/api-docs/Toybox/Sensor/HeartRateData.html,
  …/Toybox/Sensor.html, …/Toybox/Sensor/SensorData.html)
- **No raw sockets / UDP / MQTT on Connect IQ.** Outbound is
  `Communications.makeWebRequest` only — HTTPS, one request at a time,
  proxied through Garmin Connect Mobile on the phone (phone must be
  connected and online).
- **Background execution cannot sample sensors.** A `ServiceDelegate` runs at
  most every 5 min for ≤30 s and has **no Sensor access**; continuous R-R
  sampling requires a **foreground watch-app, manually started**.
  Battery/UX cost of an overnight foreground run is **unmeasured** (Stage 0
  measures it).
- **SpO2 for third-party apps**: spot-check plus
  `SensorHistory.getOxygenSaturationHistory` at a **firmware-controlled
  cadence**; there is no continuous raw pulse-ox API. The approved
  Personal-API capture returned hourly SpO2 averages only
  (`garmin-venu3-integration.md:161`), so any CIQ SpO2 gain is unproven until
  measured.

## 2. What CIQ adds vs the approved Personal-API replay — honest channel table

The approved track is Option 2, recorded-night replay
(`garmin-venu3-integration.md:124`), with granularity verified from the real
2026-12-23 capture (`:150-167`).

| Channel | Personal-API replay (approved, verified) | CIQ live (facts above) | Does the gap actually close? |
|---|---|---|---|
| HRV (RMSSD) | 5-min readings, hold-last ≤ 5 min (`garmin-venu3-integration.md:163`) | Beat-level R-R → per-minute on-watch RMSSD | **Yes — resolution.** True per-minute RMSSD replaces 5-min-held values; `hrv` finally varies minute-to-minute instead of stepping every 5 min. |
| Heart rate | ~2-min samples → 1-min mean / interpolation ≤ 5 min (`garmin-venu3-integration.md:162`) | Beat-level R-R → 1-min mean | **Partially.** Modest resolution gain over ~2-min samples; the tier rules consume a per-minute number either way. |
| SpO2 | Hourly averages only — 16/day, 7 in the sleep window (`garmin-venu3-integration.md:161`) | Spot-check + `SensorHistory` at firmware-controlled cadence; no continuous raw pulse-ox | **Likely no gain.** Cadence is firmware-controlled and unverified; the Personal-API capture already proved the watch only records hourly. Stage 0 measures it; until then no SpO2 improvement may be claimed. |
| Motion | Absent — `motion = 0.0`, documented optional default (`garmin-venu3-integration.md:165`; `docs/DATA_MODEL.md:50`) | Accelerometer-derived per-minute epoch | **Recorded but NOT classified.** `classify(spo2, hr, hrv, motion)` accepts motion (`publisher/tier_rules.py:45`) yet **no rule uses it** (thresholds `:28-38`, rule chain `:55-88`). CIQ would close a *data* gap, not a *classification* gap. |
| Sleep stages | Totals only, no per-epoch levels (`garmin-venu3-integration.md:166`) | Not a claimed gain — no verified third-party stage-epoch API in the fact base above | **No.** Still absent; stages stay out of the minute contract either way. |
| Apnea events / labels | Absent on every channel; `event = unlabeled`, never fabricated (`garmin-venu3-integration.md:167`) | Absent | **No — and never claimed.** |
| Latency | Recorded night replayed the next morning at `PUBLISH_INTERVAL` 1.0 s pacing (`publisher/publisher.py:54`) | Live: rows ~1 min behind real time | **Yes — demo latency.** A live watch feeding the pipeline during the demo instead of a recorded night. |

Stated plainly: the only gains that reach the tier rules are **(a) HRV
resolution** and **(b) live latency**. Motion would be recorded but is
ignored by every current rule; SpO2 is likely unchanged; sleep stages and
apnea labels remain absent on both channels. This is a resolution + latency
upgrade for the live pipeline, **not** a clinical-signal upgrade, and the
wording in every artefact must say exactly that.

## 3. Architecture (with transport honesty)

```
Venu 3 (foreground Monkey C app, manually started)
  R-R listener → 1-min rows: mean HR from R-R, RMSSD, SpO2 spot, motion epoch
        │  Communications.makeWebRequest — HTTPS POST, one at a time,
        │  proxied via Garmin Connect Mobile (phone online)
        ▼
NEW bridge endpoint in api/  (auth + device-bind + rate limit)
  classify(spo2, hr, hrv, motion)  — publisher/tier_rules.py, server-side
        │  MQTT publish patient/<id>/sleep/<tier> at TIER_QOS
        ▼
existing broker (mosquitto/mosquitto.conf — locked) → ingest → postgres → app
```

1. **Foreground watch-app (Monkey C, new top-level `connectiq/` package —
   staffing §6).** Registers the R-R listener; aggregates 1-min rows matching
   the data contract (`minute, spo2, hr, hrv, motion, event` —
   `docs/DATA_MODEL.md:284,355`; `hrv` is RMSSD ms, `docs/DATA_MODEL.md:49`);
   `event = unlabeled` always. Minimal foreground UI (elapsed, last flush,
   battery, connection state). Token stored on-watch only.
2. **Transport — `Communications.makeWebRequest`, HTTPS only.** There are no
   raw sockets/UDP/MQTT on CIQ; the watch **never speaks MQTT**. The request
   is proxied through Garmin Connect Mobile on the phone, so the phone must
   be connected and online. One request at a time; a small on-watch ring
   buffer flushes on reconnect.
3. **NEW bridge endpoint in `api/`** (e.g. `POST /ciq/reading`, plus a
   session start/end pair). Requires the patient bearer token (existing
   `require_bearer` model); the device must be **bound to the calling
   patient** in the existing registry — same semantics as
   `POST /devices/bind` (`api/main.py:504-518`; `devices` table
   `postgres/init/01_schema.sql:56-61`); rate-limited (~1 request/min/device,
   matching the 1-min row cadence). The bridge validates the row, classifies
   **server-side with `publisher/tier_rules.py`** — the single source of
   truth stays Python; there is **NO Monkey C port of `classify`** — stamps
   `publishedAt`/`timestamp` at publish time exactly as the publisher does
   (`publisher/publisher.py:259,265`), and publishes
   `patient/<id>/sleep/<tier>` at `TIER_QOS` (`publisher/tier_rules.py:42`)
   to the broker, emitting session start/end so the ingest lifecycle is
   unchanged (`publisher/publisher.py:211-232` is the shape to mirror).
4. **Existing ingest / postgres / app: unchanged.** The bridge emits the
   same payload contract as `publish_reading`
   (`publisher/publisher.py:254-270`), so the worker's registry attribution
   with its unbound-device warn-and-keep fallback
   (`ingest/worker.py:287-320`) and the readings/sessions/alerts tables work
   as-is; **no schema change** (same invariant class as the dual-stream
   design, `garmin-venu3-integration.md:590-592`).

**Transport honesty (wording guardrail, repeated in Stage 4):** the
watch→phone→HTTPS leg is **outside the MQTT QoS evaluation**. QoS 2 delivery
claims remain proven only on the synthetic corpus under the benchmark
methodology. Never write or say that the watch speaks MQTT, never claim live
apnea detection, or anything implying the CIQ leg carries QoS guarantees. The
honest phrasing is a **live vitals relay** into the existing MQTT pipeline.
Because a `ServiceDelegate` has no Sensor access, the app **must run in the
foreground all night** — manually started, battery cost unmeasured. No
Garmin store publication is needed: sideload to the owner's own watch via
the CIQ SDK.

## 4. Invariants (what this design must NOT change)

- `publisher/tier_rules.py` thresholds and `TIER_QOS`
  (`:28-42`) — locked; the bridge **calls** `classify`, never reimplements
  or recalibrates it.
- `benchmark/README.md` methodology and the synthetic evaluation corpus
  (guardrail A: `garmin-venu3-integration.md:40-48`, `:587-597`) —
  `data/sleep_data_realistic.csv` stays the labelled ground truth; no tier
  recalibration on Garmin distributions.
- No fabricated apnea labels: `event = unlabeled` for every CIQ row
  (`garmin-venu3-integration.md:596-597`; the same rule the replay obeys,
  `docs/DATA_MODEL.md:367`).
- `mosquitto/mosquitto.conf` — locked broker config, untouched.
- `ingest/` and `postgres/` schema: the bridge reuses the existing
  `devices`/`sessions`/`readings` tables; no migration.
- Raw captures, spike logs with personal biometrics, and the watch token are
  **never committed** (same policy as the replay's local-only fixtures,
  `garmin-venu3-integration.md:598-603`); measured Stage 0 numbers recorded
  into this doc are redacted summaries only.

## 5. Staged plan (spike-first) — acceptance criteria and verification

Total effort: **~3.5–5.5 dev days + at least 1–2 real calendar nights worn.**
Every stage is gated on the previous one's acceptance criteria; the scope
gate is satisfied (2026-12-28, § Status), Stage 0 completed 2026-12-31 — GO
(G1–G5 pass, G6 recorded; see "Stage 0 results (2026-12-31) — GO"), and
Stages 1–4 are recorded in "Stage 1–3 results (2026-12-31)" below (Stage 3
accepted with caveats; Stage 4 applied). CIQ work is additive and
**non-blocking for the FYP demo**: the approved dual-stream plan's pending
Stage 5 replay E2E/QA and Stage 6 verification (`garmin-venu3-integration.md:30-33`,
`:488-499`) land first; no CIQ stage may displace them.

### Stage 0 — go/no-go spike (~0.5–1 day)

Minimal watch-app on the Venu 3: simulator first, then the physical watch
(USB sideload). Register the R-R listener; run **10 minutes in the
foreground**; log callback cadence/continuity, `SensorHistory` SpO2 cadence,
battery delta, foreground survival, and `makeWebRequest` round-trip latency
through the phone proxy (to a stub endpoint — e.g. a local
`https://…/stub` or any reachable echo; no repo code changes).

**Acceptance:** ≥10 min of logged beat intervals captured **on-device**
(not simulator-only) and a POST reaching the stub endpoint; all measured
numbers recorded back into this file (redacted, dated appendix below).

**Stage 0 go/no-go criteria (explicit):**
- **G1** — R-R callbacks arrive continuously across the 10-min foreground
  run with no silent gap >60 s.
- **G2** — the captured interval log is exportable (device log or stub
  POSTs) and covers ≥10 min.
- **G3** — `makeWebRequest` round-trip p95 ≤5 s through the phone proxy,
  succeeding with the phone locked in pocket state, ≥9/10 attempts.
- **G4** — battery delta over 10 min extrapolates to ≤30% over an 8-h
  night. Above that, overnight viability is **unproven**: either stop
  (no-go), or the owner explicitly descopes to a bounded daytime live demo —
  no overnight claim is made either way.
- **G5** — the foreground app survives 10 min with the screen dimmed
  without manual re-wake.
- **G6** — SpO2 history cadence is measured and recorded (no threshold —
  it feeds the honesty statement, not the gate).

Any of **G1–G5 failing = no-go**: stop, record the numbers, and the approved
replay track continues unaffected. **G6 coarse** (≈ hourly) does not stop the
spike — it shrinks the claimed gain to HRV resolution + live latency, and
the owner must then confirm §7's "is it still worth it" question explicitly
before Stage 1.

### Stage 1 — collector app (~1–2 days)

Full foreground collector: 1-min aggregation (mean HR from R-R, RMSSD over
the minute's intervals, SpO2 spot value, accelerometer-derived motion
epoch), timer flush, minimal foreground UI, on-watch token storage, small
reconnect ring buffer.

**Acceptance:** ≥30-min local run produces 1-min rows matching the payload
contract of §3; RMSSD values in a plausible resting range (tens of ms, not
constants); no crash; flush continues after a simulated tether drop and
reconnect.

**Verification:** stub endpoint receives rows at ~1/min for the run
duration; run log (redacted) appended to this doc. No repo test surface yet
— Monkey C has no pytest-style harness in this repo's CI; the gate is the
acceptance criteria above, reviewed per §6.

### Stage 2 — `api/` bridge endpoint (~1 day)

`POST /ciq/reading` (+ session start/end): bearer auth (401/403), device
bound to the caller (mirroring `api/main.py:504-518` semantics — device
bound to another patient is refused), rate limit (429 beyond ~1/min/device),
server-side `classify` via `publisher/tier_rules.py`, publish
`patient/<id>/sleep/<tier>` at `TIER_QOS` with the publisher's payload
shape (`publisher/publisher.py:254-270`).

**Acceptance:** offline pytest in the existing `tests/` style covering
auth, bind-refusal, rate limit, tier mapping for Critical/Important/Normal
rows, and QoS-per-tier; ingest and schema untouched.

**Verification:** `.venv-dev/bin/python -m pytest tests/test_ciq_bridge.py -q`
(file name matches the repo's `tests/test_<module>.py` convention, e.g.
`tests/test_api_devices.py`), plus the full sweep unchanged:
`.venv-dev/bin/python -m pytest tests/ benchmark/tests/ ai/tests/ -q`
(the repo's standing QA command, `docs/design/real-use-hardening.md:19`).

### Stage 3 — E2E live wiring + QA (~0.5–1 day)

Watch → phone → bridge → broker → ingest → app, live, on the local stack,
with the device bound via the existing registry flow. Extend the two-account
on-device checklist (the manual checklist referenced at
`garmin-venu3-integration.md:30-32` and `docs/design/real-use-hardening.md:26`)
with a CIQ live-source pass; qa-tester verification pass.

**Acceptance:** a live 10-min-plus run moves rows end-to-end into the app
with correct patient attribution via the devices registry; demo evidence
(screenshots / log excerpts, redacted) recorded in this doc; the
deterministic dual-stream replay remains rehearsed as the **demo fallback**.

**Verification:** the extended checklist pass, marked done in the checklist
doc by the qa-tester run — no claims recorded in this file until that pass.

### Stage 4 — doc amendments (~0.5 day)

Honesty statements in `docs/DEMO_SETUP.md`, `docs/PROJECT_OVERVIEW.md`,
`docs/DATA_MODEL.md`, `docs/NFR_EVIDENCE.md` (which already carries a
"Limitations (stated plainly)" section): CIQ is a live vitals relay; the
watch→phone→HTTPS leg is outside the QoS evaluation; SpO2/stages/apnea
unchanged per §2; `event = unlabeled`.

**Acceptance:** no artefact states that the watch speaks MQTT or claims live
apnea detection; every CIQ mention pairs with the transport-honesty
sentence; demo run-book keeps the replay as primary or explicit fallback.

**Status: applied 2026-12-31** — the four docs carry the honesty notes; the
wording check is recorded under Stage 1–3 results below.

### Calendar risks

Any **overnight** claim (battery, comfort, data continuity) needs **real
nights worn** — a simulator or 10-min run cannot substitute, so budget
1–2 calendar nights after Stage 1 and treat the first as a shakeout. CIQ
SDK/toolchain setup and Venu 3 sideloading add unpinned calendar time on
first contact. Total: **3.5–5.5 dev days** (0.5–1 + 1–2 + 1 + 0.5–1 + 0.5)
**plus the nights** — comparable to the approved Option 2 core estimate
(~5–7.5 dev days, `garmin-venu3-integration.md:124`), but with strictly
smaller upside (§2) and larger demo fragility (§7).

## 6. Staffing gap

The delegation roster has **no Monkey C specialist**: qos-sim-dev owns
Python publisher/data; app-dev owns the Expo `app/` only; backend-dev owns
`api/`/`ingest/`/`postgres`. A new language + toolchain (Monkey C, CIQ SDK,
device sideload) is net-new capability for every current agent. Options:

- **Option A (recommended): owner-authored Monkey C** for Stages 0–1,
  reviewed by backend-dev **against the acceptance criteria** — the criteria
  are the review gate, since no specialist reviewer exists. The owner runs
  the spike anyway (it needs their watch, phone and wrist).
- **Option B: extend backend-dev's remit** to a new top-level `connectiq/`
  package — one agent then owns the watch↔bridge contract end-to-end and the
  payload compatibility in Stage 2 is first-party.
- **Option C: extend app-dev's remit** (mobile affinity) — weakest: Expo ≠
  Monkey C, and app-dev already owns the app surface that Stage 3 touches.

Decided **after** the Stage 0 spike: the spike prices the language/toolchain
cost that separates A from B. Stage 0 itself is small enough (half a day)
that owner-execution is the default regardless.

## 7. Risk register

| Risk | Impact | Mitigation / decision point |
|---|---|---|
| Foreground-overnight battery & UX | High — the whole design needs an all-night foreground run | Stage 0 G4 measures the extrapolation; if >30%/8 h → no-go or explicit descope to a daytime live demo; any overnight claim needs ≥1 real night worn |
| Phone-tether drops (`makeWebRequest` proxied via Garmin Connect Mobile; phone offline/locked/BT) | Medium — rows delayed or lost | Small on-watch ring buffer + flush-on-reconnect; **honesty: delivery gaps possible on this leg, and it sits outside the QoS evaluation** — never counted in delivery claims |
| SpO2 cadence remains coarse (firmware-controlled) | Medium — shrinks the gain | Stage 0 G6 measures it; if ~hourly, the classifiable gain is only HRV resolution + live latency (motion is recorded-but-unused, `publisher/tier_rules.py:45` rule chain ignores it) — the owner must then state that this still justifies ~3.5–5.5 dev days; otherwise stop after the spike with the numbers banked |
| Demo-day fragility vs the deterministic replay | High — live watch + phone + tether + foreground app is many failure points on stage | The dual-stream recorded replay stays the demo backbone/fallback (approved track, `garmin-venu3-integration.md:30-33`); CIQ is a rehearsed garnish with a rehearsed cutover, never a blocker |
| Schedule contention with approved-track Stage 5/6 | Medium — pending E2E/QA + verification could slip | Hard rule: approved-track Stage 5/6 land **first**; CIQ is additive and timeboxed by the Stage 0 gate |
| Garmin SDK/toolchain churn, Venu 3 firmware specifics | Low–Medium | Pin the SDK version; simulator-first then device; record versions in the Stage 0 appendix |
| Token on a wearable | Medium — credential handling on a watch | Patient bearer stored on-watch only, revocable via existing API; never committed (invariant §4) |

## Stage 0 results (2026-12-31) — GO

Stage 0 (G1–G6, criteria §5) was executed on the physical watch on 2026-12-30
(G1/G2/G4/G5 clean run) and 2026-12-31 (G3 burst + diagnostic probes).
**Verdict: GO — all G1–G5 pass; G6 recorded (no threshold).** Raw device logs
are archived local-only under `connectiq/spike/logs/` (gitignored, never
committed — §4); the numbers below are redacted summaries. The owner
measurement table is `connectiq/spike/MEASUREMENTS.md`.

Device / toolchain: Garmin Venu 3, part `006-B4260-00`, firmware 17.58
(`GarminDevice.xml` SoftwareVersion 1758), CIQ API 5.2.0; SDK 9.3.1 (build
2026-12-07); app `SleepSpike.prg`; spike iterations v1–v6 (v2 added
`Sensor.enableSensorType(Sensor.SENSOR_ONBOARD_HEARTRATE)`; v3 added `bat=` to
`RRLOG`; v4 added the probe sequence; v5 moved the probe trigger to
onMenu/swipe; v6 removed the burst `Content-Type` header). Phone model / OS /
Garmin Connect version: **not recorded**.

### Gate results

| Gate | Threshold (verbatim, §5) | Result | Evidence (redacted) |
|---|---|---|---|
| **G1** | R-R callbacks arrive continuously across the 10-min foreground run with no silent gap >60 s. | **PASS** | v3 clean run (3rd launch; first two launches produced empty intervals): `RROK t=46s n=1 first=656`; 26 `RRLOG` lines t=30…783 s; 25/26 carried R-R lists; `cb` 29–31 per 30 s; photo: `beats 757 cb 795`, `gap max 1113 ms`; `hdn=0` throughout; `hie` 29→245 (≈31% of ~790 callbacks had empty interval arrays — partial beat delivery, no silent gap >60 s). |
| **G2** | the captured interval log is exportable (device log or stub POSTs) and covers ≥10 min. | **PASS** | Device log exported over MTP (`SleepSpike.TXT`/`.BAK`); 26 `RRLOG` lines covering t=30–783 s (13.05 min). Log rotates TXT→BAK at the 5 KiB cap (observed). |
| **G3** | `makeWebRequest` round-trip p95 ≤5 s through the phone proxy, succeeding with the phone locked in pocket state, ≥9/10 attempts. | **PASS** | v6 burst, phone locked in pocket: 10/10 HTTP 200; latencies [434, 446, 463, 744, 536, 716, 401, 627, 534, 448] ms → nearest-rank p95 = 744 ms (≤5 s), 10/10 success (≥9/10). Second burst in the same session: all 200, [505, 421, 606, 491, 716, 533, 494, 492, 716, 401] ms. |
| **G4** | battery delta over 10 min extrapolates to ≤30% over an 8-h night. | **PASS** | `bat=94.0` in all 26 v3 `RRLOG` lines (t=30→783 s): Δ0.0% over 12.55 min → 0%/8 h (≤30% threshold). Battery API resolution 0.1% (one 0.1% step over 12.55 min would extrapolate to ≈3.8%/8 h — still passing). |
| **G5** | the foreground app survives 10 min with the screen dimmed without manual re-wake. | **PASS** | v3 run foreground 13.3 min (photo `t 13.3m`), screen dimmed, no manual re-wake; callbacks + `RRLOG` continuous to t=783 s. |
| **G6** | SpO2 history cadence is measured and recorded (no threshold). | **Recorded** | `SPO2 t=248/782/787 n=15 age≈21660–21922 s gap=3600 s` → hourly cadence, 15 samples in the 24 h window, newest sample ~6 h old; repeated reads showed `n` 14→15 across runs (new samples arriving). |

### G3 root cause (v5 probes)

The pre-v6 burst POST returned `code 0` (`UNKNOWN_ERROR`) on this watch/phone.
Root cause (v5 probes): the request option
`:headers => {"Content-Type" => Communications.REQUEST_CONTENT_TYPE_JSON}`
**with** `:body` makes `makeWebRequest` return `code 0`; the identical body
**without** `:headers` returns 200. v6 therefore omits `:headers` from the
burst POST; what the server receives as `Content-Type` in that case was not
recorded.

v5 probe table (phone unlocked, Garmin Connect open, Wi-Fi on):

| Probe | Request | Code | Latency (ms) | Response type |
|---|---|---|---|---|
| 1 `GETJSON` | GET `postman-echo.com/get` (JSON) | 200 | 842 | dict |
| 2 `GETTEXT` | GET `postman-echo.com/get` (asked text; server sent JSON — expected) | -400 | 363 | null |
| 3 `POSTPARAMS` | POST `postman-echo.com/post`, params only | 200 | 410 | dict |
| 4 `POSTBODYNH` | POST `postman-echo.com/post`, JSON `:body`, **no** `:headers` | 200 | 376 | dict |
| 5 `POSTBODYH` | POST `postman-echo.com/post`, JSON `:body` + `Content-Type` header | 0 | 176 | null |
| 6 `GETHTTPBIN` | GET `httpbin.org/get` (second host) | 200 | 1464 | dict |

Ruled out before the probe: endpoint-specific failure (httpbin vs
postman-echo both 0); background/doze (unlocked + Garmin Connect foreground
still 0); phone no-internet (Wi-Fi on still 0); stored-settings override (an
initial app property in `GARMIN/APPS/SETTINGS/SleepSpike.SET` pinned the old
httpbin URL until deleted).

### Spike findings / quirks

1. **Empty `heartBeatIntervals` at launch is intermittent.** v1: run 1 flowed,
   later runs empty; v2 run worked; v3: launches 1–2 empty (`rr=-`, `hie`
   climbing; `RROK` absent), launch 3 got `RROK t=46 s`; v6 launch got
   `RROK t=7 s`. Mitigation in the spike: relaunch until `beats` moves.
   `ENABLE onboard=true` logged on every launch after v2 added the
   `Sensor.enableSensorType(Sensor.SENSOR_ONBOARD_HEARTRATE)` call.
2. **Venu 3 path/inputs:** a screen tap is delivered as
   `BehaviorDelegate.onSelect` (not `onTap`); the app's Menu event (`onMenu`)
   is a **hold of the lower-right button**; upper-right short = Select.
   Holding upper-right opens the watch's system Controls menu.
3. **App properties persist across sideload upgrades** in
   `GARMIN/APPS/SETTINGS/SleepSpike.SET` — a new default in `resources.xml`
   only applies after deleting that file (or setting the property).
4. **`makeWebRequest` with a custom `Content-Type` header + `:body` returns
   code 0** on this watch/phone (probe evidence above) — the burst must omit
   `:headers` (v6 fix). Omitting `:headers` worked (`POSTBODYNH` 200; the v6
   burst 200s); the resulting `Content-Type` on the wire was not recorded.
5. **`hie`** (~⅓ of 1-s callbacks with empty interval arrays) — partial beat
   delivery while intervals flow overall.
6. **The device app-log file is capped at 5 KiB** (rotates to `.BAK`); `RRLOG`
   is batched every 30 s to fit.

### What this means for Stage 1

- **Transport:** the collector/bridge POST must omit the custom
  `Content-Type` header on `makeWebRequest` with `:body` (G3 root cause); the
  v6 burst shape is the proven-working request shape. *(Stage 1 superseded
  this with a Dictionary sent via `parameters` + `Content-Type:
  application/json` — no `:body`; see Stage 1 results below.)*
- **Operational prerequisite:** relaunch-until-`beats` moves — the
  intermittent empty `heartBeatIntervals` at launch means Stage 1 must either
  detect empty delivery and prompt a relaunch or document it in the run
  protocol.
- **SpO2:** history is hourly (G6), so no SpO2 improvement may be claimed;
  the classifiable gain stays HRV resolution + live latency (§2), which the
  Stage 0 GO verdict accepts.
- **Battery:** measured Δ0.0% over 12.55 min at 0.1% API resolution
  (0%/8 h extrapolation, G4 pass); overnight battery/comfort still requires a
  real night worn (§5 calendar risks).

### Limitations of this evidence

- One clean 10-min-class run (13.3 min foreground) on one watch/phone pair;
  no overnight run was performed (Stage 0 does not claim overnight viability
  beyond the G4 extrapolation).
- Battery resolution is 0.1%, so the 0.0% delta is an upper-bounded
  measurement (≤0.1% over 12.55 min).
- G3 p95 over 10 samples is the nearest-rank maximum; the second burst was
  not the primary G3 sample.
- Phone model / OS / Garmin Connect version and wall-clock start/end times
  were not recorded; raw logs are local-only (`connectiq/spike/logs/`,
  gitignored) and earlier lines were overwritten by the 5 KiB log rotation.

## Stage 1–3 results (2026-12-31)

Stages 1–3 were executed on 2026-12-31 with the same Venu 3 / phone pair as
Stage 0 (Stage 1 foreground run, Stage 2 offline bridge tests, Stage 3 live
E2E). Raw device logs are local-only under `connectiq/collector/logs/`
(gitignored — never committed, §4); the numbers below are redacted summaries.
The collector's wire contract and build/sideload steps are
`connectiq/collector/README.md`; the bridge is `api/ciq.py` (tests
`tests/test_ciq_bridge.py`).

### Stage 1 — collector app: PASS

Acceptance (§5 Stage 1): ≥30-min local run produces 1-min rows matching the
payload contract; RMSSD plausible and varying; no crash; flush continues
after a simulated tether drop and reconnect.

| Check | Result | Evidence (redacted) |
|---|---|---|
| ≥30-min foreground run | **PASS** | Android phone + Venu 3 foreground run ~36 min, 36 one-minute rows (`seq` 1→36, `t`=60→2160 s); `ACCOK t=1s n=25` (accelerometer works), `RROK t=25s n=2`. |
| Row contract | **PASS** | `hr` 69.9–86.8 (median 78.6); **`hrv` 9.8–142.7 ms (median 46.0, varies)**; `motion` 0.00–0.09; `spo2` 97.0 held (hourly history per G6); `event = unlabeled`. |
| Uploads / retries | **PASS** | 36× HTTP 200; `-2` BLE host timeout (30 s) retried OK; 3× `-104` retried OK; 9 slow 200s (~18–20 s) during the tether-drop window; `SESSIONEND sent=36 pending=0` — no rows lost. |
| No crash | **PASS** | Single continuous log (`COLLECTOR start` → `SESSIONEND`), no restart. |

Raw log local-only: `connectiq/collector/logs/` (gitignored).

**Bugs found and fixed during Stage 1→3:**

- **`:body` silently empty.** The SDK's `:body` option requires CIQ 6.0.3 and
  the Venu 3 is API 5.2.0, so a `:body` POST arrived with an empty body. The
  collector now sends a Monkey C **Dictionary via the `parameters` argument +
  `Content-Type: application/json` header** (Garmin JSON-REST pattern) —
  verified live (`POST … 200`, bodies parsed).
- **Strict content-type on the bridge.** FastAPI's strict content-type
  handling was bypassed for `/ciq/*`: JSON is parsed from the raw body
  regardless of content-type; regression tests added.
- **Watch `sessionId` → UUID.** The watch `sessionId` (`ciq-…`) is mapped
  deterministically to a UUID (`uuid5(NAMESPACE_URL,
  "sleepmonitor-ciq:"+raw)`) so `sessions.session_id` accepts it.
- **Rate limiting.** The bridge rate-limits ~1/min/device (55 s window,
  `429`).

### Stage 2 — `api/` bridge: PASS

Acceptance (§5 Stage 2): offline pytest in the existing `tests/` style
covering auth, bind-refusal, rate limit, tier mapping for
Critical/Important/Normal rows, and QoS-per-tier; ingest and schema
untouched.

`api/ciq.py` endpoints:

- `POST /ciq/reading` and `POST /ciq/session` — bearer token via the JSON
  body `token` (watch) or an `Authorization` header; device-bind check
  (device must be bound to the caller patient, `403` otherwise); `classify`
  from `publisher/tier_rules.py`; MQTT publish
  `patient/<patientId>/sleep/<tier>` at `TIER_QOS` (publisher payload shape);
  session events `patient/<id>/session/{start,end}` QoS 1; broker-down →
  `503`; `stats` omitted (ingest derives).
- `paho-mqtt` added to `api/requirements.txt`; router wired in
  `api/main.py`.

Verification:

```bash
.venv-dev/bin/python -m pytest tests/test_ciq_bridge.py -q
.venv-dev/bin/python -m pytest tests/ benchmark/tests/ ai/tests/ -q
```

`tests/test_ciq_bridge.py` grew 57 → 63 (UUID mapping) → **83 tests**; full
sweep **619 passed**; ruff clean.

### Stage 3 — live E2E: accepted with caveats

Path: watch → phone (Wi-Fi) → cloudflared quick-tunnel HTTPS → bridge → MQTT
→ ingest → Postgres; device `venu3-ciq-001` bound to `patient2@sleep.com`
(`00000000-0000-0000-0000-000000000004`).

Live session `548c90e0-99e6-5611-af25-f06a4eb72841`: **8 readings (seq 1–8)
+ 8 alerts**, all classified **Important / qos 1** (`spo2` 94.0 → borderline
per tier rules). Reading timestamps span 07:34:00 → 07:43:00 UTC (one row at
07:38:59).

| seq | spo2 | heartRate | hrv | motion | tier | qos | published_at (UTC) |
|---|---|---|---|---|---|---|---|
| 1 | 94.0 | 84.6 | 29.7 | 0.07 | Important | 1 | 07:34:00 |
| 2 | 94.0 | 78.5 | 36.0 | 0.05 | Important | 1 | 07:35:00 |
| 3 | 94.0 | 77.0 | 33.5 | 0.02 | Important | 1 | 07:36:00 |
| 4 | 94.0 | 85.1 | 29.0 | 0.02 | Important | 1 | 07:38:59 |
| 5 | 94.0 | 76.5 | 36.4 | 0.01 | Important | 1 | 07:40:00 |
| 6 | 94.0 | 75.1 | 37.4 | 0.03 | Important | 1 | 07:41:00 |
| 7 | 94.0 | 80.4 | 42.3 | 0.04 | Important | 1 | 07:41:59 |
| 8 | 94.0 | 80.0 | 59.0 | 0.02 | Important | 1 | 07:43:00 |

Selftest sessions from the same pipeline (curl through the tunnel) had rows
verified earlier.

**Caveats / known limitations of this evidence:**

- Two `-2` BLE host timeouts (30 s) created a 3-min gap (`seq` 3→4); after
  recovery the catch-up retries hit `429` (55 s rate limit) several times
  before succeeding.
- Exiting at ~10 min left `pending=3` (`seq` 9–10 + `session/end`) →
  `sessions.ended_at` stays NULL and `session_stats` is not computed.
- **The phone must have internet** — Wi-Fi and mobile data were both observed
  working; earlier `-300` timeouts coincided with a tunnel outage (laptop
  reboot) and were not attributable to mobile data. The phone should stay
  near the watch (BLE timeouts).
- `relaunch-until-beats-moves` still applies (Stage 0 quirk 1).
- The tunnel is an ephemeral `trycloudflare` URL (placeholder for the demo,
  not a deliverable).
- One short session on one watch/phone pair; not an overnight run.

**Transport honesty:** the watch→phone→HTTPS leg is **outside the MQTT QoS
evaluation**; CIQ is a **live vitals relay** into the existing MQTT pipeline
(§3 wording guardrail). SpO2 stays hourly, motion is recorded but not
classified, `event = unlabeled`. The deterministic dual-stream replay remains
the demo backbone/fallback.

### Stage 4 — doc amendments: applied

Honesty statements landed in `docs/DEMO_SETUP.md`,
`docs/PROJECT_OVERVIEW.md`, `docs/DATA_MODEL.md`, `docs/NFR_EVIDENCE.md`
(each references this design note). Acceptance check: a repo-wide grep finds
no overclaim wording (watch-speaks-MQTT or live-apnea phrasing); every CIQ
mention pairs with the transport-honesty sentence; the demo run-book keeps
the recorded-night replay as the primary/fallback path.

### Staging verification (2026-12-31)

**Deploy:** `feature/ciq-live-source` was fast-forwarded into `staging`
(`235b6f1`); the GitHub Actions run on `staging` succeeded
(test → build-push → deploy-staging); staging `/opt/SleepMonitor` was at the
commit; `POST http://<staging>:8000/ciq/reading {}` → `422` (route live).

**HTTPS prerequisite:** the staging host exposes only plain
`http://…:8000`, but the watch needs HTTPS — a **cloudflared quick tunnel**
on the staging host (`cloudflared tunnel --url http://localhost:8000`,
binary `~/cloudflared`, log `~/cloudflared.log`) provides an ephemeral
`https://<random>.trycloudflare.com` URL. The URL changes if cloudflared
restarts, so the collector PRG is rebuilt with the new URL; this is the
demo/staging prerequisite — a named tunnel/domain would be the permanent
option.

**Staging data:** patient2 `…0004` logged in on staging, device
`venu3-ciq-001` bound on staging (`/devices/bind`); a temporary collector PRG
was built with the staging tunnel URL + token (kept local-only, not
committed).

**Live run:** staging session `94ef7cb8-7f14-57b1-a8e6-85e8d6610df0` (patient
`…0004`, device `venu3-ciq-001`), started 08:05:32Z → **ended 08:09:19Z**:
**3 readings** (seq 1–3), **2 alerts**, run over **mobile data** (`code 200`).

| seq | spo2 | heartRate | hrv | motion | tier | qos |
|---|---|---|---|---|---|---|
| 1 | 95.0 | 82.0 | 37.1 | 0.03 | Normal | 0 |
| 2 | 95.0 | 90.3 | 71.9 | 0.02 | Important | 1 |
| 3 | 95.0 | 90.6 | 27.6 | 0.04 | Important | 1 |

**Selftest through the staging tunnel (curl):** session
`fccc7cd7-959c-5f7f-acb3-7d2b537ce194` (uuid5 of `ciq-staging-selftest`),
1 reading → Normal / qos 0.

**Caveat:** after the first run, subsequent app launches in that sitting
returned empty `heartBeatIntervals` (`NODATA`, beats 0) even after several
relaunches — the Stage 0 quirk again; power-cycle/retry left as optional. The
3-row staging session is accepted as staging verification.

## Open questions (post-amendment; #1 resolved 2026-12-28, #3 resolved 2026-12-31; #2/#5 answered by the Stage 1–3 records, #4 open)

1. **Resolved 2026-12-28:** scope amendment approved (owner + supervisor);
   the scope gate is satisfied — see Status. The remaining gate was the
   technical Stage 0 go/no-go (G1–G6), now completed 2026-12-31 — GO (see
   "Stage 0 results (2026-12-31) — GO"); the recorded Option 3 rejection
   (`garmin-venu3-integration.md:125`, `:662`) stays the historical
   2026-12-23 decision.
2. **Answered by execution:** Stages 1–3 were run on the physical Venu 3
   (owner-side hardware); the Stage 1 collector is `connectiq/collector/`
   and was reviewed against the Stage 1 acceptance criteria.
3. **Resolved 2026-12-31 by the Stage 0 GO verdict:** G6 recorded coarse
   (≈ hourly), so the claimed gain stays HRV resolution + live latency; the
   owner recorded GO with that scope (see "Stage 0 results").
4. Watch-token provisioning UX — manual paste into the app's settings page is
   the minimal proposal; still open as a UX decision (the collector stores the
   `token` app property in `Application.Storage`, `connectiq/collector/README.md`).
   Anything fancier (QR etc.) is out of scope.
5. **Answered in Stage 1:** the collector uses a 120-item pending buffer
   (`connectiq/collector/README.md`); the Stage 1 run ended `pending=0`.

## Handoff

Scope amendment recorded 2026-12-28 (owner + supervisor; no descope). Stage 0
completed 2026-12-31 — GO (G1–G5 pass, G6 recorded; see "Stage 0 results
(2026-12-31) — GO"); Stages 1–3 executed 2026-12-31 (Stage 1 PASS, Stage 2
PASS, Stage 3 live E2E accepted with caveats; see "Stage 1–3 results
(2026-12-31)") and Stage 4 honesty amendments applied. Raw logs are
local-only under `connectiq/spike/logs/` and `connectiq/collector/logs/`
(gitignored). Remaining: real-night validation if an overnight CIQ claim is
ever wanted (§5 calendar risks); the recorded-night dual-stream replay
remains the demo backbone/fallback.
