# Design: Garmin Venu 3 data-source integration (recorded-night replay, dual-stream demo)

Status: agreed with owner, 2026-12-23 (scope gate amended — supervisor approval confirmed; Garmin Venu 3
data-source integration is in scope for FYP 2). Amended 2026-12-23: **dual-stream two-patient demo** —
synthetic CSV and recorded Garmin Venu 3 night publish concurrently as two separate patients. Stage 7b
(2026-12-23): real night captured via the Personal API and held **local only** (privacy; not committed).
Ready for `fyp-manager` scope check and task breakdown. Amended 2026-12-28: Connect IQ (Monkey C) live
watch source approved via scope amendment (owner + supervisor); see `docs/design/ciq-venu3-live-source.md`;
the recorded Option 3 rejection below remains the historical 2026-12-23 decision.

**Implementation status (branch `feature/garmin-source`):** Stages 1–4
implemented — **Stage 1 capture done**: a real Garmin Venu 3 night
(sleep date `2026-12-23`; sleep window 2026-12-22T15:42:14Z → 22:04:14Z,
local 23:42 → 06:04 UTC+8) was captured via the Personal API and adapted
locally to a 41-row replay CSV. Per owner decision 2026-12-23 the real
fixture stays **local only** — `data/garmin/2026-12-23.json` / `.csv` are
gitignored and not committed; raw API responses live under the gitignored
`data/garmin/raw/2026-12-23/`. The committed fixture remains the 12-minute
hand-written sample `data/garmin/sample_night.json` (tests). Stages 2–4
implemented — adapter (`garmin/adapter.py`, `tests/test_garmin_adapter.py`),
dual-session/registry tests (`tests/test_dual_stream.py`), app multi-stream
correctness (6 files under `app/`, see "Minimal downstream changes").
**Stage 8 fetcher implemented** (`garmin/fetch_personal_api.py`,
`tests/test_fetch_personal_api.py`; 26 tests, 66 with the adapter tests);
optional provenance fields not implemented. **Stage 3 seeded account:**
the Garmin replay's second patient is the seeded `patient2@sleep.com`
(`00000000-0000-0000-0000-000000000004`, no physical profile; `api/db.py`
`SEED_USERS`, `postgres/init/01_schema.sql:143-147`), so no demo-time
provisioning is needed — only bind `venu3-001` and link it to the doctor.
**Stage 5 replay E2E/QA pending** — dual-session smoke tests are in place
and the local real fixture is ready, but the two-account on-device checklist
has not been run; Stage 6 verification pending; Stage 7 doc amendments
landed.

## Decisions (owner, this discussion)

1. **Scope: Garmin Venu 3 is an approved FYP 2 data source.** The §5 /
   §8 methodology statements that currently exclude it become required
   follow-up doc amendments (see "Required doc amendments"), not blockers.
2. **Methodology guardrail (Option A): the synthetic dataset stays the
   evaluation corpus.** `data/generate_data.py → data/sleep_data_realistic.csv`
   (526 rows, `event = normal|apnea` ground truth, tier distribution
   278 Normal / 191 Important / 57 Critical) remains the labelled
   evaluation/ground-truth dataset. A Garmin Venu 3 night is a **real-data
   replay source for the live MQTT QoS pipeline only**.
3. **No claims beyond the guardrail.** No claim that apnea detection is
   validated on Garmin data; no recalibration of `publisher/tier_rules.py`
   for the Garmin replay (locked decision, untouched).
4. **Option 2 chosen: Garmin Connect data (Personal API or manual export)
   → small adapter → existing publisher/MQTT pipeline**, staged. The live
   routes (Health API, Connect IQ) are deferred or rejected.
5. **The adapter is the input boundary.** A later live source (Personal API
   pull, or Health API if ever approved) swaps only the adapter's input;
   publisher, ingest, DB, AI and benchmark stay unchanged. The app did need
   Stage 4 multi-stream correctness changes (6 `app/` files — per-session
   delivery accounting, per-patient state, patient-scoped doctor screens and
   alert dedupe), and tests gained `tests/test_garmin_adapter.py` and
   `tests/test_dual_stream.py`; these are single-stream → dual-stream fixes,
   not Garmin-specific logic.
6. **Honest limitation, stated in every artefact:** Garmin Connect finalises
   overnight sleep data in batch after the night. The Garmin demo is a
   **recorded Garmin Venu 3 overnight session replayed through the live
   MQTT QoS pipeline** — never "live wearable monitoring" or "live from
   the watch".
7. **Dual-stream two-patient demo (new).** The demo runs both sources at
   the same time: the synthetic CSV (`data/sleep_data_realistic.csv`, keeps
   its `event` labels for evaluation under guardrail A) and the recorded
   Garmin Venu 3 night (`data/garmin/<night>.csv`) publish **concurrently as
   two separate patients**. Patient logins stay isolated (each patient sees
   only their own stream); the doctor roster shows both patients live.
   Guardrail A is unchanged: evaluation stays on the synthetic dataset, and
   no apnea/live claims are made for Garmin.
8. **Dual-stream identity setup.**
   - **Synthetic instance** keeps the seeded patient: `patient@sleep.com`,
     user_id `00000000-0000-0000-0000-000000000002`; env
     `PATIENT_ID=00000000-0000-0000-0000-000000000002` (must be the account
     UUID — the app's patient gate compares `data.patientId === account`,
     `app/context/SleepContext.js:206-207`; the template default
     `patient-001` would leave the patient screen empty —
     `docs/DEMO_SETUP.md:156`), `DEVICE_ID=sleepband-001`, `LOOP_CSV=true`.
   - **Garmin instance** uses the **seeded second patient account**
     `patient2@sleep.com` (`00000000-0000-0000-0000-000000000004`, name
     `Patient Two`, role `patient`, no physical profile — the doctor
     detail screen shows `—`; `api/db.py` `SEED_USERS`,
     `postgres/init/01_schema.sql:143-147`), with
     `PATIENT_ID=00000000-0000-0000-0000-000000000004`,
     `DEVICE_ID=venu3-001` (e.g.), `CSV_PATH=data/garmin/<night>.csv`,
     `LOOP_CSV=false` (publish the night once, no loop). It is seeded
     **unlinked**, so demo setup is only device bind + link-doctor
     (register/admin provisioning is the fallback when
     `SEED_DEMO_USERS=false`).
   - **Device binding:** each patient binds their own device via
     `POST /devices/bind` (patient-owned endpoint, `api/main.py:417-431`;
     `devices` table keyed by `device_id` with FK `patient_id`,
     `postgres/init/01_schema.sql:56-61`; multiple devices per patient are
     allowed, cross-patient binds refused 409).
   - **Doctor roster linkage:** the second patient links to the doctor with
     the doctor's pairing code (`POST /auth/link-doctor`,
     `api/main.py:367-383`); `GET /patients` joins `doctor_patients`
     (`api/db.py:485-537`), so an unlinked account never appears in the
     roster.
   - **Launch:** both publishers via `publisher/start_sim_device.sh` with
     distinct `DEVICE_ID`/`PATIENT_ID` (required by the script,
     `publisher/start_sim_device.sh:11-20`; distinct `PATIENT_ID` also keeps
     the MQTT client ids distinct — `sleep-publisher-<PATIENT_ID>`,
     `publisher/publisher.py:8-9`).
   - **Bind before publishing:** the ingest worker resolves the patient
     once per session via the device registry and falls back to the seeded
     demo patient (`PATIENT_UUID`, `ingest/worker.py:221-239`,
     `ingest/db.py:62-70`) with a warning for unbound devices — an unbound
     `venu3-001` would mis-attribute the Garmin session to Ali Hassan.
9. **Replay CSV is not baked into the public Docker image by default.**
   The image is public on Docker Hub (`docs/design/ci-cd-docker-hub.md`);
   a real night of vitals is personal health data. Default: replay locally
   via `CSV_PATH`, copy onto a server at demo time if needed. Baking it in
   requires the owner's explicit go-ahead (open question 3 — resolved
   2026-12-23: local only, not committed, not baked into the image).

## Options considered

| # | Option | Effort | Why chosen / rejected |
|---|---|---|---|
| 1 | **Garmin Health API** (Connect Developer Program, OAuth 2.0 cloud-to-cloud, push or ping/pull) — the original plan | Weeks; approval-gated | Rejected as the primary route: requires partner/business approval (application needs company details; Garmin FAQ: "typical integration takes 1 and 4 weeks"), Business Starter access is push-only with no historical data, Enterprise adds commercial terms; also needs an HTTPS webhook endpoint not present in the FYP 2 stack. Health API channels include Sleep, Heart Rate, Pulse Ox, Respiration and (Enterprise-only) Enhanced Beat-to-Beat Interval — see sources. Revisit only if a partner account is actually granted. |
| 2 | **Garmin Connect export / Personal API + adapter** (chosen) | ~5–7.5 dev days core + 1 calendar night (incl. dual-stream app work) | Works with the owner's own Venu 3 account today, no partner approval. The official **Garmin Connect Personal API** (self-service API key, pull-only, 24 h token, key expiry 30/90/180/365 days, personal/non-commercial use, rate-limited) is the preferred cloud fetcher; manual GDPR/wellness export (ZIP, typically 24–48 h) is the zero-dependency first capture; the community `garminconnect` Python library (`cyberjunky/python-garminconnect`, unofficial, dev-only) is a fallback. All three feed the same normalised fixture, so the choice does not leak past the adapter. |
| 3 | **Connect IQ (Monkey C) on-device app** | Highest | Rejected: new language/toolchain (Monkey C, CIQ SDK, device deploy/approval), and it still cannot feed the tier rules fully — `Toybox.Activity.Info.currentOxygenSaturation` and `SensorHistory.getOxygenSaturationHistory` exist (API 3.2.0, Venu 3 listed) and `getHeartRateHistory` exists, and raw beat-to-beat intervals ARE exposed to third-party apps on Venu 3 (`Sensor.HeartRateData.heartBeatIntervals`, API 3.0.0; via `Sensor.registerSensorDataListener` `:heartBeatIntervals`, API 2.3.0 — verified 2026-12-28 against the official SDK docs), so on-device RMSSD is derivable; Garmin's Firstbeat HRV Status metric remains native-only with no API, and there is no apnea labelling. Hardware-side work for no gain over the adapter. |
| 4 | **Fixture capture only** | ~1 day | Not a separate end state — it is Stage 1 of Option 2. Capture one real night now, produce a normalised fixture (owner decision 2026-12-23: held **local only**, not committed), defer any fetcher. Chosen as the first step, not the destination. |

Sources consulted (2026-12-23):

- Health API: <https://developer.garmin.com/gc-developer-program/enterprise/health-api/>,
  <https://developer.garmin.com/gc-developer-program/enterprise/program-faq/>,
  <https://developer.garmin.com/gc-developer-program>
- Personal API: <https://developer.garmin.com/gc-developer-program/personal/>,
  <https://developer.garmin.com/gc-developer-program/personal/personal-api/>,
  <https://developer.garmin.com/gc-developer-program/personal/personal-faq>,
  <https://developer.garmin.com/gc-developer-program/personal/swagger-docs/>,
  <https://github.com/garmin/connect-personal-api-python>
- Connect IQ: <https://developer.garmin.com/connect-iq/api-docs/Toybox/Activity/Info.html>, <https://developer.garmin.com/connect-iq/api-docs/Toybox/SensorHistory.html>, <https://forums.garmin.com/developer/connect-iq/f/discussion/244787/health-sdk-vs-connect-iq-sdk>;
  beat-to-beat interval APIs (verified 2026-12-28): <https://developer.garmin.com/connect-iq/api-docs/Toybox/Sensor/HeartRateData.html>, <https://developer.garmin.com/connect-iq/api-docs/Toybox/Sensor.html>,
  <https://developer.garmin.com/connect-iq/api-docs/Toybox/Sensor/SensorData.html>
- Venu 3 features: <https://www.garmin.com/en-GB/garmin-technology/health-science/pulse-ox/>,
  Garmin Venu 3 manual (sleep stages, sleep score, sleep movement, overnight
  respiration, HRV status)
- Manual export layout (community-documented, unverified — not used; the
  Personal API path was chosen):
  <https://support.garmin.com/en-US/?faq=W1TvTPW8JZ6LfJSfK512Q8>,
  <https://blog.runalyze.com/allgemein-en/import-your-garmin-history/>
- `garminconnect` library: <https://github.com/cyberjunky/python-garminconnect/>

## Data availability and granularity

Verified 2026-12-23 against one real Venu 3 night captured through the
Personal API (sleep date `2026-12-23`; sleep window 2026-12-22T15:42:14Z →
22:04:14Z, local 23:42 → 06:04 UTC+8; `sleepTimeSeconds` 21180). Matrix cells
are **verified** from that response, **absent** (not returned), or **unverified** (never
inspected; not used). Manual-export paths remain unverified (Personal API path used);
Connect IQ beat-to-beat interval access verified 2026-12-28 against the official SDK docs.

| Signal | Venu 3 feature | Personal API path | Manual export (community-documented) | Verified granularity (2026-12-23 capture) | Adapter handling / result |
|---|---|---|---|---|---|
| SpO2 | Pulse Ox spot-check; optional all-day and during sleep | `/wellness-service/wellness/daily/spo2acclimation/{date}` | Wellness/Monitoring files (unverified) | **Hourly averages only** — 16 hourly values for the day, 7 inside the sleep window; `spO2SingleValues: null`; summary averages 95, sleep average 96, lowest 86 | samples (hourly) → 1-min hold ≤ 5 min → `spo2`; **7 of 41 output rows** carry values, gaps > 5 min omitted; a summary-only response still refuses the night |
| Heart rate | Continuous wrist HR | `/wellness-service/wellness/dailyHeartRate?date=` | Monitoring file (unverified) | **~2-min samples** — 471 for the day, 183 inside the sleep window | 1-min mean / linear interpolation ≤ 5 min → `hr` |
| HRV (RMSSD) | HRV status (7-day average overnight HRV) + overnight readings | `/hrv-service/hrv/{date}` | `healthStatusData` HRV (unverified) | **5-min readings** — 75 returned, plus `lastNightAvg` 46 | readings (`hrvSource: "readings"`); 1-min hold ≤ 5 min → `hrv`; a night with readings does not hit the summary-hold caveat; absent still fails unless `--allow-fallback` |
| Respiration | Overnight respiratory variation / respiration rate | not fetched as a separate endpoint; `dailySleep` carries summary fields (`averageRespirationValue` 13, min/max) | sleep JSON may include respiration (unverified) | **Summary only** | not in the minute-CSV contract; not carried into the fixture — not published |
| Motion | Sleep movement / actigraphy | **Absent** in `dailySleep` (no movement/epoch fields) | `sleepMovement` in `*_sleepData.json` (unverified) | **Absent** (`motionSource: "absent"`) | `motion` = `0.0` (documented optional default, `docs/DATA_MODEL.md:46`); tier rules ignore motion |
| Sleep stages | Light / deep / REM / awake, sleep score | `/sleep-service/sleep/dailySleep?date=` (plus `/sleep-service/sleep/dailySleepSummariesByDate` listed in Swagger) | `sleepLevels` in `*_sleepData.json` (unverified) | **Totals only, no per-epoch `sleepLevels`** — deep 3180 s, light 14220 s, REM 3780 s, awake 1740 s; sleep score 69 | `sleepStart`/`sleepEnd` define the 1-min grid; `stages: []`; totals kept out of the minute CSV |
| Apnea events / labels | None | None | None | **Absent** | `event` = `unlabeled`; `apnea` is never fabricated; evaluation stays on the synthetic labels |

Capture outcome (local-only): `data/garmin/2026-12-23.json` (fixture;
`spo2Source: "samples"`, `hrvSource: "readings"`, `motionSource: "absent"`;
channels spo2 7 / hr 183 / hrv 75 / motion 0 / stages 0) → adapter CSV
**41 rows**, `event = unlabeled`, gaps > 5 min omitted. Tier distribution
via the unchanged rules: **Important 24 / Normal 17 / Critical 0 /
Background 0**; the 24 Important rows are borderline SpO2 93–94 (hourly
averages held up to 5 minutes). Hourly SpO2 makes the replay sparse — see
"Limitations".

## Adapter design

Dual-stream does not change the adapter: its output CSV is the Garmin
publisher instance's input (`CSV_PATH`) and nothing in the adapter is aware
of the synthetic stream.

### Placement and modules

New top-level `garmin/` package (sibling of `publisher/`, `ai/`), **not**
`data/` — `data/` holds datasets and the generator, while this is runnable
code with tests and a CLI; `garmin/` also stays out of the shared Docker
image, which copies only `api ingest publisher ai` + `data/sleep_data_realistic.csv`.

- `garmin/__init__.py`
- `garmin/adapter.py` — raw fixture → minute-level CSV; the resampling, fill
  and refusal policy lives here and only here.
- `garmin/fetch_personal_api.py` (Stage 8, implemented) — pulls one night
  per `--date` via the Personal API and writes raw responses under
  `data/garmin/raw/<date>/` plus the normalised fixture and adapter CSV.
  Stdlib-only (`urllib`), so no extra requirements file or dependencies;
  never added to `publisher/requirements.txt` or the shared image.
- `tests/test_garmin_adapter.py`, `tests/test_fetch_personal_api.py`
  — offline, no broker/network (the fetcher uses a stubbed transport).
- `data/garmin/sample_night.json` — committed 12-minute hand-written sample
  used by the tests (`"sample": true`).
- `data/garmin/2026-12-23.json` / `.csv` — the real captured Venu 3 night,
  **local only** (gitignored, not committed; owner decision 2026-12-23).
  Normalised fixture, **redacted** (no Garmin account identifiers, user IDs,
  emails or tokens); the CSV has the same column contract as
  `data/sleep_data_realistic.csv`: `minute, spo2, hr, hrv, motion, event`.
- Raw Garmin exports (GDPR ZIPs, API responses) stay outside the repo or in
  a gitignored `data/garmin/raw/` (`data/garmin/raw/2026-12-23/` locally).

### CLI

```
python -m garmin.adapter --input data/garmin/<night>.json --output data/garmin/<night>.csv
```

Deterministic: same input → byte-identical output (pinned by a test hash).
Exit non-zero with a named error when a required channel is absent or
summary-only; `--allow-fallback` accepts the publisher's documented 35 ms
HRV fallback (`publisher/publisher.py:138-139,204`) and records
`hrvSource: "fallback-35"` in the run output.

### Personal API fetcher (Stage 8, implemented)

`garmin/fetch_personal_api.py` (`tests/test_fetch_personal_api.py`, offline;
26 tests). Verified auth flow and endpoints (2026-12-23):

1. **Token exchange:** `POST https://personal.connectapi.garmin.com/personalapitoken-service/personal-api/personal-api-key/token`
   with header `Authorization: ApiKey <GARMIN_API_KEY>`; returns a bearer
   token valid 24 h (the Personal API key itself expires after 365 days).
2. **Data GETs** on the same host with `Authorization: Bearer <token>`:
   - `/sleep-service/sleep/dailySleep?date=<YYYY-MM-DD>`
   - `/wellness-service/wellness/dailyHeartRate?date=<YYYY-MM-DD>`
   - `/wellness-service/wellness/daily/spo2acclimation/<YYYY-MM-DD>`
   - `/hrv-service/hrv/<YYYY-MM-DD>`
   - `/usersummary-service/v2/dailysummaries?startDate=<date>&endDate=<date>`
     (fetched and stored raw; not used by the adapter)
3. **Outputs:** raw responses to `data/garmin/raw/<date>/` (gitignored), a
   redacted normalised fixture `data/garmin/<date>.json` (whitelisted
   measurements only — no account identifiers, device IDs, names, emails or
   tokens) and the adapter CSV `data/garmin/<date>.csv`.

Manual CLI run (one night per invocation):

```
python -m garmin.fetch_personal_api --date 2026-12-23
```

`--date` is the Garmin sleep calendar date (the morning date; e.g.
`2026-12-23` covers the night that ended 2026-12-23 local). `--out-dir` /
`--raw-dir` default to `data/garmin` / `data/garmin/raw`; `--allow-fallback`
passes the adapter's 35 ms HRV fallback. `GARMIN_API_KEY` is read from the
environment or the repo-root `.env.development` (gitignored; placeholder in
`.env.example:70-73`) — never committed, never in the image. Errors exit 2
with a named `FetchError`/adapter error and never print the key.

**Scheduling:** the fetcher is run manually per night after the morning
watch sync. Automatic nightly capture needs a scheduler — a cron entry or
systemd timer invoking the same command each morning (key supplied from the
environment/service file). Because the Personal API token lasts 24 h and
the Personal API key expires (up to 365 days), the timer must refresh the
key per its expiry; raw responses and the resulting fixture/CSV stay local
in the gitignored tree.

### Fixture input shape (normalised, redacted)

```json
{
  "night": "2026-12-23",
  "source": {
    "device": "Garmin Venu 3",
    "method": "gdpr-export | personal-api | garminconnect",
    "sleepStart": "2026-12-23T23:41:00Z",
    "sleepEnd": "2026-12-24T07:12:00Z",
    "spo2Source": "samples | summary | absent",
    "hrvSource": "readings | nightly-summary | absent",
    "motionSource": "epochs | absent"
  },
  "channels": {
    "spo2":   [{"t": "2026-12-23T23:45:00Z", "v": 96.0}],
    "hr":     [{"t": "2026-12-23T23:45:00Z", "v": 58.0}],
    "hrv":    [{"t": "2026-12-23T23:45:00Z", "v": 42.0}],
    "motion": [{"t": "2026-12-23T23:45:00Z", "v": 0.1}],
    "stages": [{"start": "2026-12-23T23:41:00Z", "end": "2026-12-24T00:10:00Z", "stage": "light"}]
  }
}
```

### Resampling, interpolation, hold and default policy

Target grid: 1-minute rows across the Garmin sleep window (`sleepStart` →
`sleepEnd`), matching the `docs/DATA_MODEL.md` minute-level CSV contract and
the nightly AI gate (`ai/config/phase2.yaml`: `epoch_seconds: 30`,
`min_valid_reading_coverage: 0.5`, `max_gap_seconds: 60`,
`hrv_min_nightly_epochs: 30`, `min_tst_h: 2.0`).

1. **Per-minute aggregation.** Samples falling in a minute are averaged (HR,
   SpO2, motion max). No extrapolation past the sleep window edges.
2. **Interpolate short gaps.** Linear interpolation for HR, hold-last for
   SpO2/HRV, bounded at **5 minutes** — a documented, tested constant in
   `garmin/adapter.py`.
3. **Long gaps are left as gaps.** Beyond 5 minutes the adapter emits no row
   for the gap (it does not invent values). A resulting >60 s timestamp gap
   makes the nightly AI gate return "session does not meet coverage/gap
   criteria" (`ai/nightly_adapter.py:188-202`) — the honest failure mode.
4. **No fabricated defaults for required channels.** SpO2 and HR must have
   real samples; a summary-only SpO2 refuses the night. HRV absent fails the
   run unless `--allow-fallback` (constant 35 ms, flagged in metadata). A
   single nightly HRV summary value is held across the night (optionally
   bounded by policy constant) and flagged `hrvSource: "nightly-summary"`.
5. **Motion default 0** when absent — the payload contract's documented
   optional default (`docs/DATA_MODEL.md:46`); tier rules ignore motion.
6. **`event` = `unlabeled`.** The publisher never reads `event`; no ground
   truth is claimed.
7. **No NaN/blank vitals.** The publisher would serialise NaN into the JSON
   payload; the adapter always emits numeric vitals for every row it emits,
   or omits the row.

### Limitations (stated plainly, under guardrail A)

- **Replayed, not live.** Garmin Connect finalises overnight sleep data in
  batch after the night; there is no live stream from the watch. All
  documentation must say "recorded Garmin Venu 3 overnight session replayed
  through the live MQTT QoS pipeline".
- **No apnea labels.** Garmin provides none; `event = unlabeled`. Apnea
  detection and tier-rule evaluation claims remain on
  `data/sleep_data_realistic.csv`.
- **Dual-stream honesty.** In the dual-stream demo both sources are equal
  patients in the live MQTT pipeline, but only the synthetic stream carries
  ground-truth apnea labels; evaluation claims come from the synthetic
  dataset only.
- **HRV caveat.** If Garmin returns only a nightly HRV summary, holding one
  value makes the `HRV < 20 ms` Important rule a uniform night-wide decision
  (`publisher/tier_rules.py`). This is a documented caveat only — the rules
  are **not** recalibrated for the replay. The 2026-12-23 capture returned
  75 readings (`hrvSource: "readings"`), so this caveat did not trigger for
  that night.
- **No motion; stages totals only.** `dailySleep` returned no movement
  epochs and stage durations only (no per-epoch `sleepLevels`), so the real
  fixture has `motionSource: "absent"`, `motion = 0`, `stages = []`;
  respiration is a nightly summary only and is not carried into the fixture.
- **Sparse SpO2 replay.** The 2026-12-23 night returned hourly SpO2 averages
  only (7 values in the sleep window), so the adapter emits 41 rows instead
  of one per minute (gaps > 5 min omitted per policy). A summary-only
  response would still refuse the night (never spread one value over the
  night). Hourly-averaged SpO2 held up to 5 minutes makes tier attribution
  coarse — all 24 Important rows are borderline SpO2 93–94%. The nightly AI
  gate will legitimately return "unavailable" when coverage/gap criteria
  fail; never paper over the gaps, and keep AI/demo evidence on the
  synthetic corpus.
- **Replay clock vs original night.** The publisher stamps `timestamp` at
  publish time (`publisher/publisher.py:163-165`) and `readings.ts` is DB
  `NOW()` (`postgres/init/01_schema.sql:84`), so the app's "Garmin recording
  window" (`app/services/exportPatternReport.js:179`) shows replay time, not
  the original sleep clock — unless Stage 8 provenance lands.

## Minimal downstream changes (dual-stream)

The dual-stream decision removes the earlier "no app changes" claim.
`ingest/`, `postgres/`, `benchmark/` and `ai/` need **no code change**
(verified below); `publisher/` is config-only; the app needed multi-stream
correctness work in Stage 4 (landed).

**Implementation status (Stages 1–4 + Stage 8 fetcher, branch
`feature/garmin-source`).** Real-night capture is done (2026-12-23, held
local-only) and the fetcher landed (`garmin/fetch_personal_api.py`,
`tests/test_fetch_personal_api.py`); the adapter (`garmin/adapter.py`,
`tests/test_garmin_adapter.py`, sample fixture `data/garmin/sample_night.json`)
and the dual-session/registry tests (`tests/test_dual_stream.py`) are in
place. The Stage 3 second patient is seeded — `patient2@sleep.com`
(`00000000-0000-0000-0000-000000000004`, no physical profile) in
`api/db.py` `SEED_USERS` and `postgres/init/01_schema.sql:143-147` — and
the roster-link test is `tests/test_api_patients.py:342`
(`test_seeded_patient2_appears_only_after_link_doctor`). Stage 8 optional
provenance fields remain unimplemented. The Stage 4 app changes landed in
`app/context/SleepContext.js` (`patientStates`, `networkStatsBySession`,
per-session `deliveryRef`), `app/screens/doctor/PatientDetailScreen.js`,
`app/screens/doctor/DoctorAlertsScreen.js`, `app/screens/doctor/alertHistory.js`,
`app/screens/admin/NetworkScreen.js` and `app/components/EventLog.js`. The
pre-change findings in the Stage 4 subsections below are kept as the rationale
for those changes.

| Component | Required for dual-stream demo (Stages 3–5) | Stage 8 optional provenance |
|---|---|---|
| `publisher/` | **Config only.** Two instances via `publisher/start_sim_device.sh` with distinct `DEVICE_ID`/`PATIENT_ID`; Garmin instance adds `CSV_PATH=data/garmin/<night>.csv` and `LOOP_CSV=false` (synthetic keeps `LOOP_CSV=true`). No code change. | Optional `DEVICE_MODEL` env (default unchanged) → optional `deviceModel` field on `session/start`; optional `recordingStartedAt`/`recordingEndedAt`. Additive only. |
| `ingest/` | **None — verified.** Sessions are keyed by `session_id` (`postgres/init/01_schema.sql:64-71`), readings/alerts dedupe on `(session_id, seq)` (`:92,115`), `session_stats` is per `session_id` (`:124-138`), and `resolve_session_patient` caches attribution per session via the `devices` registry (`ingest/worker.py:221-239`, `ingest/db.py:62-85`). Two concurrent sessions produce two independent session rows and delivery calculations. Add a dual-session smoke check (Stage 5). | Persist optional `deviceModel` / recording window on `sessions` via the existing `ADD COLUMN IF NOT EXISTS` pattern. |
| `postgres/` | **Seed row landed; no schema change.** `devices` PK is `device_id` with FK `patient_id` (`01_schema.sql:56-61`) — multiple devices per patient already allowed; no schema change for a second patient/device/session. The fresh-boot seed now includes the patient2 identity row (`01_schema.sql:143-147`). | Same additive columns as `ingest/`. |
| `api/` | **Seed-list change landed; no endpoint change.** `api/db.py` `SEED_USERS` adds `patient2@sleep.com` (`…0004`, no profile → `—`). Runbook steps only: `POST /devices/bind` per patient (patient-owned); `POST /auth/link-doctor` with the doctor pairing code so the roster includes patient2 (seeded unlinked). Register/admin provisioning remains the path when `SEED_DEMO_USERS=false`. | `recommendation_payload` (`ai/recommend.py:75-96`) carries `deviceModel` and prefers the original recording window over `_readings_window` when present. |
| `app/context/SleepContext.js` | **Change — per-session/per-patient delivery accounting and state scoping** (details below). | — |
| Doctor screens (`PatientListScreen.js`, `PatientDetailScreen.js`, `DoctorAlertsScreen.js`, `rosterLive.js`, `alertHistory.js`) | **Partly change.** Roster LIVE join already supports multiple devices/patients via `deviceSnapshots` + `pickLiveDevice` (`rosterLive.js:35-44`, `PatientListScreen.js:35-47,126`). `PatientDetailScreen` report scoping, pattern-report key and `DoctorAlertsScreen` per-patient labels/dedupe need changes (details below). | `exportPatternReport.js:177-180` shows `payload.deviceModel` ("Garmin Venu 3") and the original window instead of `'device model not recorded'`. |
| `ai/` | **None.** Run `ai/recommend.py --session-id`/`--patient-id` per patient; the Garmin night may legitimately return "unavailable" when the gate fails (`ai/nightly_adapter.py:188-202`). `aiRecommendations` is already keyed by payload `patientId` (`SleepContext.js:186-193,378-379`). | Carry `deviceModel`/window in `recommendation_payload` when available. |
| `benchmark/` | **None.** Benchmark harness unchanged; claims remain single-stream/synthetic (doc amendment only). | — |
| `Dockerfile` / CI | **None** by default (replay CSV not in the image — decision 9). The AWS compose stack has a single `publisher` service (`docker-compose.aws.yml:118-121`); a containerised dual-stream demo would need a second publisher service/override or two host-launched publishers (open question). If the owner opts in to shipping the replay CSV: `COPY data/garmin/ data/garmin/`; add `garmin` to the ruff scope in `.github/workflows/ci.yml:97` (`python -m pytest` already collects `tests/`). | — |

### `app/context/SleepContext.js` (Stage 4 — pre-change findings; fixes landed)

- **Delivery accounting is single-session and not patient-gated.**
  `deliveryRef` holds one `{sessionId, base, seqs, count}` accumulator
  (`:106-111`), `recordDelivery` resets `base`/`seqs`/`count` whenever
  `sessionId` changes (`:124-141`), and both `recordDelivery` and
  `setNetworkStats` run for every `sleep/*` payload regardless of
  `isOwnPatient` (`:270-275`). With two publishers alternating, each switch
  to the other session resets the accumulator (delivery % collapses/flaps)
  and `networkStats` (keyed by tier only, `:69-75`) mixes both streams —
  even in a patient's own app (the patient gate at `:206-207` only guards
  the display blocks, not delivery accounting). `seq` is per-session, so the
  fix is a map of accumulators keyed by `sessionId` (with patient identity),
  surfacing per-session/per-patient delivery figures; patient mode shows own
  only, doctor/admin views can break down per device/session.
  `latencyStats` (QoS ping RTT) stays broker-global by design.
- **Global single-stream state (pre-change).** `currentData`, `sessionStats`,
  `sleepTimeline`, `spo2History`, `eventLog` (`:42-67`, `:209-258`) are
  single-stream. Patient mode is isolated by `isOwnPatient`
  (`:206-207`) — provided each publisher's `PATIENT_ID` equals its app
  account UUID (decision 8). Doctor/admin mode (`account` null) sees every
  stream: `sessionStats` is overwritten by whichever publisher sent the last
  payload (`:260-268`), `currentData`/`sleepTimeline` interleave both
  patients, and live `eventLog` entries carry no patient/device identity
  (`:241-254`). Fix: per-patient state (or per-patient views keyed by
  `patientId`/`deviceId`) plus `patientId`/`deviceId` on live event entries.
- **Already dual-stream-safe:** `patientSnapshots` / `deviceSnapshots`
  (`:279-321`) are keyed per patient/device; `aiRecommendations` is keyed by
  payload `patientId` (`:186-193`, `:378-379`).

### Doctor screens (Stage 4 — pre-change findings; fixes landed)

- `PatientDetailScreen.js` — the live header already joins per device
  (`pickLiveDevice`, `:81`), but `sessionStats.critical` (`:87`) and the
  session-report arguments (`:149-155`: `sessionStats`, `currentData`,
  `sleepTimeline`) are global and would print another patient's numbers
  into this patient's exported session report; the report must be scoped to
  that patient's device/session snapshot. `aiRecommendations[patient.patientId]`
  (`:111`) resolves `null` for real roster rows today because
  `list_doctor_patients` returns `id` (user UUID) but no `patientId` field
  (`api/db.py:543-566`; `mapRosterPatient` copies `row.patientId`,
  `rosterLive.js:18`). Under the UUID convention (decision 8) the
  recommendation key is `patient.id`; alternatively add `patientId` to the
  roster payload.
- `DoctorAlertsScreen.js` — merges the global `eventLog` with persisted
  history (`:55`), shows global `sessionStats` counts (`:62`), and captions
  the list with a single freshest device (`:35-53`). `alertHistory.js`
  dedupes live vs persisted copies on a **patient-independent** key
  `(tier, publish-second, spo2, hr)` (`:19-23`) and live entries have no
  patient identity — two patients can collide on the key (one alert
  suppressed) and the mixed list cannot name each row's patient (persisted
  rows do carry `patient_name`/`patient_id`, `api/db.py:570-584`,
  `alertHistory.js:42-44`). Fix: tag live events with
  `patientId`/`deviceId`, include patient in the dedupe key (or use `seq`
  — existing future-work note, `docs/DEMO_SETUP.md:222-225`), and label
  rows/captions per patient, per-stream counts.
- `PatientListScreen.js` / `rosterLive.js` — no change expected: LIVE joins
  run through `deviceSnapshots` and `pickLiveDevice` (`:35-44`,
  `PatientListScreen.js:35-47,126`), which already support multiple devices
  and therefore two patients streaming at once.
- **No JS test runner exists** in `app/` (`app/package.json:5-10` has no
  test script); app changes are verified by the manual two-account checklist
  in Verification.

## Risks (dual-stream)

| Risk | Grounded cause | Mitigation / acceptance |
|---|---|---|
| Multi-session delivery accounting | `recordDelivery`/`deliveryRef` keyed by one `sessionId`, reset on change, runs for all payloads (`SleepContext.js:106-169,270-275`); `seq`/`stats` are per-session | Per-session (patient-aware) accumulators; patient mode own stream only; doctor/admin per-session breakdown; checklist asserts no flapping while both publishers run |
| App report scoping | `PatientDetailScreen` pulls global `sessionStats`/`currentData`/`sleepTimeline` into the session report (`:87,149-155`); patient AI key mismatch (`:111`, `api/db.py:543-566`) | Scope report/live inputs to the patient's device/session; key recommendations by `patient.id`; each exported report contains only its own patient's rows |
| Doctor alerts dedupe across two patients | Patient-independent dedupe key (`alertHistory.js:19-23`); live `eventLog` entries lack patient identity (`SleepContext.js:241-254`) | Add `patientId`/`deviceId` to live events and dedupe key; rows labelled per patient; no alert from one stream suppresses the other's |
| Garmin CSV gaps | Adapter leaves gaps > 5 min unfilled; AI gate fails on coverage < 0.5 / gap > 60 s (`ai/nightly_adapter.py:188-202`, `ai/config/phase2.yaml:26,37-39`) | Honest "unavailable" result on the Garmin patient; never paper over gaps; demo keeps the synthetic night for AI-band evidence if needed |
| Unbound device mis-attribution | Ingest falls back to seeded `PATIENT_UUID` for unbound devices (`ingest/worker.py:221-239`) | Bind `venu3-001` (and `sleepband-001`) before starting publishers; verify `devices` rows before replay |
| Identity mismatch / client-id collision | App patient gate compares `data.patientId === account` (`SleepContext.js:206-207`, `docs/DEMO_SETUP.md:156`); client id is `sleep-publisher-<PATIENT_ID>` (`publisher/publisher.py:8-9`) | `PATIENT_ID` = each account UUID, distinct `DEVICE_ID` per instance; `start_sim_device.sh` refuses missing pair (`start_sim_device.sh:11-20`) |
| Second patient invisible to doctor | Roster joins `doctor_patients` (`api/db.py:485-537`) | Seeded `patient2@sleep.com` starts unlinked — call `POST /auth/link-doctor` with the doctor pairing code before demo; verify `GET /patients` returns two rows (`tests/test_api_patients.py:342`) |
| Containerised server demo | `docker-compose.aws.yml` defines one `publisher` service (`:118-121`) and one `AI_DEMO_PATIENT_ID` (`:143-153`) | Default demo path: host-launched publishers against the broker; second compose service / second AI target is an open question, not assumed |

## Staged plan (Option 2, dual-stream)

| Stage | Deliverable | Effort | Risks → mitigation | Acceptance criteria |
|---|---|---|---|---|
| 1 | **Capture a real night** (owner wears Venu 3 overnight; next-day sync/finalise) → normalised, redacted fixture; fill the granularity matrix with what actually came back | 0.5–1 day + **one calendar night** (calendar gate: cannot be produced before the night after the watch is worn) | Channel absent/sparse; export latency (GDPR ZIP 24–48 h typical) → Personal API if immediate, or wait one more night; synthetic fallback | **Done 2026-12-23 (local only):** fixture produced with source metadata and no account identifiers; owner decision — real fixture gitignored, **not committed** (sample fixture remains committed for tests); every matrix row marked verified or absent; exact capture path recorded |
| 2 | **Adapter** `garmin/adapter.py` + `tests/test_garmin_adapter.py` (can start immediately on a hand-written sample fixture, parallel to Stage 1) | 1–1.5 days | Gap/interpolation policy bugs, nondeterminism → deterministic hash test, refusal-path tests | `python -m garmin.adapter --input data/garmin/<night>.json --output data/garmin/<night>.csv` byte-reproducible; `tests/test_garmin_adapter.py` green; output CSV accepted by `publisher.load_csv` in a test; no NaN emitted |
| 3 | **Dual-stream identity setup** — second patient `patient2@sleep.com` (`…0004`) is **seeded** (`api/db.py` `SEED_USERS`; `postgres/init/01_schema.sql:143-147`; register/admin remains the fallback if `SEED_DEMO_USERS=false`), link to doctor with pairing code, bind `venu3-001` to patient2 and `sleepband-001` to the seeded patient (`POST /devices/bind`), runbook with both `start_sim_device.sh` invocations | 0.5 day | Unbound device falls back to seeded patient; unlinked patient missing from roster → bind + link before first publish | `GET /patients` (doctor) lists both patients with their own devices; each patient login sees only their own stream; both publishers run concurrently without client-id collision |
| 4 | **App multi-stream correctness** — `SleepContext` per-session/per-patient delivery accounting + doctor-mode state scoping + live event identity; `PatientDetailScreen` report/live scoping and recommendation key; `DoctorAlertsScreen`/`alertHistory.js` per-patient labels and dedupe key | 1.5–2.5 days | Subtle delivery math (`seq` per session), cross-patient report leakage, alert dedupe collision → per-session keying, patient-scoped dedupe, two-account manual checklist | Checklist in Verification passes: each patient account sees only its own stream/stats/events/report; doctor roster shows both LIVE; each patient detail/export contains only that patient's data; alerts are per-patient labelled and none dropped by cross-patient dedupe |
| 5 | **Dual-stream replay wiring + ingest smoke** — run synthetic (`LOOP_CSV=true`) and Garmin (`CSV_PATH=data/garmin/<night>.csv`, `LOOP_CSV=false`) publishers together; add a dual-session smoke test in the `tests/test_ingest_worker.py` / `tests/test_device_registry.py` style (DB-backed tests self-skip without Postgres) | 0.5–1 day | Cross-session attribution or delivery math errors; Garmin AI gate failure → honest unavailable | Two `sessions` rows with distinct `patient_id`/`device_id`; readings/alerts per session and per patient; `session_stats` delivery per session; both patients live in roster; Garmin AI result either valid or honest "unavailable" |
| 6 | **Verification pass** — full unit sweep, dual-stream E2E, optional netem / AWS-broker pass (demo-path observation, not a benchmark claim) | 0.5 day | Environment drift → locked configs, no methodology changes | Sweep green; dual-stream observed end-to-end; optional EC2 broker replay recorded as demo evidence |
| 7 | **Doc amendments** (table below) | 0.5 day | Contradictory statements left in docs → grep after edits | All listed docs amended consistently; evaluation/benchmark claims still stated single-stream/synthetic; no "live wearable" claim anywhere |
| 8 | **Optional / fetcher done**: Personal API fetcher (`garmin/fetch_personal_api.py` + `tests/test_fetch_personal_api.py`, 26 tests, stdlib-only) **implemented**; provenance fields (`deviceModel`, original recording window) still open | 0.5–1 day each | Public-image privacy; credential hygiene → fetcher dev-only, key in env, never in repo/image | Fetcher produces a fixture the adapter consumes unchanged (**done**); report prints "Garmin Venu 3" + original window (pending) |

Total: **~5–7.5 dev days core** (Stages 1–7), Stage 8 adds ~0.5–1 day per
item, plus one calendar night.

On `feature/garmin-source`: Stages 1–4 implemented (Stage 1 real night
2026-12-23 held local-only; Stage 3 seeded `patient2@sleep.com` `…0004`;
Stage 8 fetcher implemented); Stage 5 dual-stream replay E2E/QA pending
(dual-session smoke tests landed in `tests/test_dual_stream.py`; doc
amendments applied); Stage 6 verification pending; Stage 8 optional
provenance not implemented.

Calendar gate: satisfied — the real night (2026-12-23) is captured locally,
so Stage 5 is no longer calendar-blocked; it still needs the device bind +
link-doctor steps for the seeded patient2 and the two-account on-device
checklist. (Stages 2 and 4 proceeded against the hand-written sample
fixture; Stage 3's second account is already seeded.)

## Verification

- **Fetcher unit tests** (`tests/test_fetch_personal_api.py`, offline,
  26 tests; 66 with the adapter tests): `.venv-dev/bin/python -m pytest tests/test_fetch_personal_api.py tests/test_garmin_adapter.py -q`
  — stubbed transport, token exchange, endpoint paths, redaction, CLI exit
  codes; no live network.
- **Adapter unit tests** (`tests/test_garmin_adapter.py`, offline): fixture
  parsing, grid construction, interpolation/hold bounds, gap omission
  (long gaps → no rows), summary-only SpO2 refusal, absent HRV refusal and
  `--allow-fallback`, `event = unlabeled`, deterministic sha256 of output,
  `publisher.load_csv` compatibility, no NaN emitted.
- **Ingest / registry tests**: `.venv-dev/bin/python -m pytest tests/test_garmin_adapter.py tests/test_ingest_worker.py tests/test_device_registry.py tests/test_publisher_contract.py -q`
  — the dual-session smoke case landed as `tests/test_dual_stream.py`
  (two sessions, two deviceIds bound to two patients → independent
  `sessions`/`readings`/`alerts` attribution and `session_stats`; DB-backed
  tests self-skip without Postgres, so run with a local Postgres for the
  dual-session assertion).
- **Repository commands**:
  - `.venv-dev/bin/python -m pytest tests/test_garmin_adapter.py -q`
  - full sweep: `.venv-dev/bin/python -m pytest tests/ benchmark/tests/ ai/tests/ -q`
  - CI parity (`.github/workflows/ci.yml`): `python -m pytest -q`,
    `ruff check api ingest publisher tests` (extend to `garmin` if the
    package lands), `docker compose … config --quiet`.
- **Dual-stream E2E (laptop flow, `docs/RUN_TERMINAL.md`)**:
  - Bind devices and link the seeded second patient (`patient2@sleep.com`,
    `…0004` — Stage 3 runbook): `POST /devices/bind` then
    `POST /auth/link-doctor`; confirm `GET /patients` returns both and
    `GET /devices` returns each patient's own device.
  - Start both publishers via `publisher/start_sim_device.sh` against the
    native anonymous broker on 127.0.0.1:1883 — synthetic:
    `PATIENT_ID=00000000-0000-0000-0000-000000000002 DEVICE_ID=sleepband-001`;
    Garmin: `PATIENT_ID=00000000-0000-0000-0000-000000000004 DEVICE_ID=venu3-001 CSV_PATH=data/garmin/<night>.csv LOOP_CSV=false`.
  - DB checks (psql): two recent `sessions` rows with distinct
    `patient_id`/`device_id`; `readings`/`alerts` split per session;
    `session_stats` per session (delivery = expected − received).
  - App checklist (no JS test runner — `app/package.json:5-10`): (a) patient
    login 1 (`patient@sleep.com`) sees only the synthetic stream; (b)
    patient login 2 (`patient2@sleep.com`) sees only the Garmin replay; (c) no
    cross-patient data in either patient's current vitals, stats, timeline,
    events or report; (d) doctor roster shows both patients LIVE with their
    own device snapshots; (e) each `PatientDetailScreen` shows and exports
    only that patient's data; (f) `DoctorAlertsScreen` labels each alert's
    patient, shows no cross-patient dedupe loss, and captions/counts make
    sense per patient; (g) network/admin delivery figures don't flap
    between streams and are readable per session/patient.
- **Optional netem / AWS-broker pass**: replay the night through the
  containerized broker (`docker-compose.aws.yml` / EC2) — a demo-path
  observation, not a benchmark claim; the benchmark corpus and statements
  in `benchmark/README.md` §6/§8 stay on the synthetic single-stream
  dataset.

## Required doc amendments (follow-up, not blockers)

| Doc | Current text | Amendment |
|---|---|---|
| `docs/NFR_EVIDENCE.md` §5 (lines 154–157, 158–161) | "Single-stream operation only … Multi-device operation is out of scope." / "The sensor is simulated … No physical hardware or vendor API (e.g. Garmin) is involved anywhere in this pipeline." | Keep the evaluation/benchmark claims single-stream on the synthetic dataset; add that the demo now runs two patients/streams concurrently (seeded synthetic + a second Garmin Venu 3 replay patient, each device bound in the registry), and a recorded Garmin Venu 3 night may be replayed for the live MQTT QoS demo (batch/replay, not live; no apnea-validation claim). |
| `benchmark/README.md` §8 (lines 388–393; also §6) | "They do not include … the Garmin API …" | Clarify that benchmark claims remain on the synthetic single-stream corpus; a Garmin night is a replay source for the demo pipeline only, not benchmark input or corpus. Methodology contract unchanged. |
| `docs/DEMO_SETUP.md` (§8 lines 216–225, 235–236; §6 line 156) | "Single-stream demo. One publisher container, one `DEVICE_ID` …" / alert dedupe caveat / "The sensor is simulated … no physical hardware is involved …" / `PATIENT_ID` = UUID note | State that evaluation/benchmark claims remain single-stream, while the demo now runs two patients/streams concurrently: seeded synthetic patient (`sleepband-001`) + second Garmin replay patient (`venu3-001`), devices bound separately, ingest unchanged (one worker, sessions keyed by `sessionId`); keep the alert-dedupe caveat and update it for per-patient dedupe if Stage 4 changes the key; qualify the simulated-sensor sentence with the recorded Venu 3 replay source. |
| `docs/PROJECT_OVERVIEW.md` (lines 11–15, 32–54) | "A Python publisher reads a dataset (`data/sleep_data_realistic.csv` for demos)…" | Note the optional real-data replay source (`data/garmin/<night>.csv`) and the dual-stream two-patient demo; link this design; ensure nothing implies live wearable monitoring. |
| `docs/DATA_MODEL.md` (`data/sleep_data_realistic.csv` section, lines 172–215; payload/tier notes if Stage 8) | Documents only the synthetic CSV / current payload fields | Document the `data/garmin/<night>.csv` replay contract (`minute, spo2, hr, hrv, motion, event=unlabeled`); note the dual-stream identity convention (`PATIENT_ID` = app account UUID for patient isolation; two concurrent sessions keyed by `sessionId`); and, if Stage 8 lands, the additive optional payload/session fields (`deviceModel`, recording window). |

**Status (Stage 7):** applied on `feature/garmin-source`. The "Current text"
column above quotes the pre-amendment docs (retained as the rationale, not
current wording).

**Status (Stage 7b, 2026-12-23):** real-night capture and its local-only
fixture documented; the NFR/overview/data-model/demo-setup/README stale
pre-capture statements and single-patient/hardcoded-broker claims corrected;
dual-stream runbook added to `docs/DEMO_SETUP.md` §7.4; seeded second
patient `patient2@sleep.com` (`…0004`) reflected across docs.

## Branch / CI note

Work sits on `feature/garmin-source` (branched off `staging`). In
`.github/workflows/ci.yml`, any push to `staging` runs `test` →
`build-push` → **auto-deploy to staging** (`deploy-staging`, lines 253–271;
no `paths-ignore`, so even docs-only diffs trigger it). Do not merge or push
to `staging` until the replay, app changes and docs are verified.
Integration goes via `staging → master` PR with the required `test` status
check; production is tag-only.

## Invariants (what this design must NOT change)

- Locked decisions untouched: `publisher/tier_rules.py` thresholds and
  `TIER_QOS`; `benchmark/README.md` methodology (only the §8/§6 wording
  amendment above); `mosquitto/mosquitto.conf`.
- Evaluation corpus stays `data/sleep_data_realistic.csv`
  (sha256 `b247f4b8953e46e4899d70ae94b22389b86e292ecd85e9c55143d78dfa555390`);
  evaluation/benchmark claims remain **single-stream** on that corpus.
- The dual-stream demo must not need an `ingest/` or `postgres/` schema
  change (verified: sessions keyed by `session_id`, `(session_id, seq)`
  dedupe, per-session `session_stats`, device-registry attribution).
- Each publisher instance has distinct `PATIENT_ID`/`DEVICE_ID`, and
  `PATIENT_ID` equals its app account UUID for patient isolation; both
  devices are bound before publishing (`devices` registry).
- No apnea labels fabricated from Garmin data; no "live wearable" claims;
  the synthetic `event` labels stay the evaluation ground truth.
- Raw Garmin exports and API keys never committed; the real-night fixture
  and CSV (`data/garmin/2026-12-23.json` / `.csv`) stay local-only
  (gitignored — owner decision 2026-12-23), raw responses live under
  gitignored `data/garmin/raw/`, and only `data/garmin/sample_night.json`
  is committed; `garmin/` and fetch dependencies never added to the shared
  image or `publisher/requirements.txt`.
- No changes to the payload contract required for the replay or
  dual-stream (Stage 8 fields are additive and optional).

## Open questions (Stage 1 / Stage 3; #1–#4 and #6 resolved 2026-12-23, rest open)

1. **~~Personal API terms.~~ Resolved 2026-12-23.** The Personal API key is
   accepted and used (personal, non-commercial use only, pull-only, 24 h
   token, key expiry up to 365 days, rate-limited).
2. **~~Stage 1 capture path.~~ Resolved 2026-12-23.** Personal API used
   (`garmin/fetch_personal_api.py`); the manual GDPR/wellness export was not
   needed and its layout remains unverified; `garminconnect` is not required.
3. **~~Privacy of the fixture.~~ Resolved 2026-12-23: local only, not
   committed.** The real fixture/CSV (`data/garmin/2026-12-23.json` / `.csv`)
   stay gitignored and are **not** committed to the public repo or baked
   into the public Docker image; raw API responses stay in gitignored
   `data/garmin/raw/`. The hand-written `data/garmin/sample_night.json`
   remains committed for tests.
4. **~~Watch setup / data availability.~~ Resolved 2026-12-23.** Pulse Ox /
   HRV setup verified and a real night captured; channels returned are
   recorded in "Data availability and granularity" (hourly SpO2 averages,
   ~2-min HR, 5-min HRV readings + nightly average, no motion, stage totals
   only, respiration summary only). No channel was absent except motion,
   stages epochs and apnea labels.
5. **Replayability (partly informed).** The real night returned hourly SpO2
   averages, not a nightly summary, so it adapted to a sparse 41-row replay
   (7 SpO2 values; tiers 24 Important / 17 Normal). Still open: whether the
   sparse Garmin replay or the synthetic CSV carries the demo — the AI gate
   may legitimately answer "unavailable" on the sparse night.
6. **~~Second patient account.~~ Resolved 2026-12-23.** The Garmin replay
   patient is seeded: `patient2@sleep.com` / `1234`, name `Patient Two`,
   user_id `00000000-0000-0000-0000-000000000004`, role `patient`, no
   physical profile (the detail screen shows `—`) — `api/db.py` `SEED_USERS`
   and `postgres/init/01_schema.sql:143-147`. It is seeded unlinked: bind
   `venu3-001` (`POST /devices/bind`) and link it with the doctor pairing
   code (`POST /auth/link-doctor`) before the demo; register/admin creation
   is only the fallback when `SEED_DEMO_USERS=false`.
7. **Where the dual-stream demo runs.** Host-launched publishers
   (`start_sim_device.sh` + native broker, `docs/RUN_TERMINAL.md`) or the
   containerized AWS stack? `docker-compose.aws.yml` has one `publisher`
   service (`:118-121`) — a containerised dual-stream demo needs a second
   publisher service/override, which must be scoped separately.
8. **AI recommendation for the Garmin patient.** `AI_DEMO_PATIENT_ID`
   targets one account (`docker-compose.aws.yml:143-153`); should the
   Garmin patient also publish a `sleep/recommendation` band (run
   `ai/recommend.py --patient-id <garmin uuid> --publish` manually, or
   add a second AI demo target)?
9. **Provenance (Stage 8).** Does the demo need `deviceModel` = "Garmin Venu 3"
   and the original recording window, or leave the existing fallback strings?
10. **Field naming.** If Stage 8 proceeds: `deviceModel` and
    `recordingStartedAt`/`recordingEndedAt` naming and placement (session
    event payload + `sessions` columns) — and whether `GET /patients`
    should expose `patientId` explicitly or the app should key by
    `patient.id` (recommended under the UUID convention).

## Open / deferred

- **Health API / live route** — deferred; revisit only if a Garmin partner
  account is granted. Only the adapter's input changes if it ever lands.
- **Connect IQ app** — rejected (see Options); scope amended 2026-12-28 to add
  the CIQ live watch source (owner + supervisor) — see
  `docs/design/ciq-venu3-live-source.md`. The recorded Option 3 rejection
  remains the historical 2026-12-23 decision.
- **`garminconnect` library** — dev-only fallback, unofficial and pinned;
  never in the image or service requirements.
- **Recalibration of tier rules on real Garmin distributions** — explicitly
  out of scope under guardrail A.
