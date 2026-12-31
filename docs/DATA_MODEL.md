# Data Model

## MQTT Message Payload

All four sleep topics live under the per-patient namespace
(`patient/<patient_uuid>/sleep/<tier>`) and share the same JSON payload
schema. The publisher constructs and sends this; `SleepContext.js` parses the
topic with `parseTopic` and consumes the payload. Legacy un-namespaced topics
(`sleep/*`, `session/*`, `qos/ping|pong`, `sleep/recommendation`) are retired.

### Full Schema

```json
{
  "sessionId":   "9b87cfb7-5159-4eed-9722-edecd5d4de3f",
  "patientId":   "00000000-0000-0000-0000-000000000002",
  "seq":         42,
  "publishedAt": 1760342451533,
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

### Field Reference

| Field | Type | Required | Description |
|---|---|---|---|
| `sessionId` | string (UUID) | Yes | Session the reading belongs to; minted per publisher run. Used by the ingest worker as one half of the dedup key `(session_id, seq)` |
| `patientId` | string | Yes | Identifies the monitored patient. In the live app this is the patient's **app account UUID** (e.g. `00000000-0000-0000-0000-000000000002`); it must equal the topic's patient segment (ingest drops a mismatch, `ingest/worker.py:166-172`) and patient-mode state gates on it (`app/context/SleepContext.js:355-357`). The doctor roster matches devices, not `patientId` (`docs/DEMO_SETUP.md` §4) |
| `seq` | number | Yes | Monotonic per-session counter starting at 0. Gaps reveal QoS 0 loss |
| `publishedAt` | number | Yes | Publish time as epoch milliseconds. Enables real end-to-end latency (`ts - published_at`) |
| `tier` | string | Yes | `"Critical"` / `"Important"` / `"Normal"` / `"Background"` — drives all UI logic. Raw wire/topic strings; display labels map Important → **Moderate** and Normal → **Low Priority** (`TIER_LONG_LABELS`, `app/config/displayText.js:20-25`), including session PDF cards/timeline (`Critical Events` / `Moderate Events` / `Low Priority Readings`) while the QoS topic table keeps raw topic strings (`app/services/exportSessionReport.js:39,91-99,113,120-142`) |
| `spo2` | number | Yes | Blood oxygen saturation (%) |
| `heartRate` | number | Yes | Heart rate in BPM |
| `hrv` | number | Yes | Heart rate variability — RMSSD in milliseconds |
| `motion` | number | No | Limb/body movement index. Defaults to `0` if absent |
| `timestamp` | string | Yes | Formatted time string displayed in the event log (e.g. `"02:14 AM"`) |
| `reason` | string | No | Human-readable classifier explanation. Defaults to `""` if absent |
| `qos` | number | Yes | QoS level used (0, 1, or 2). Used by the app to assign a display latency value |
| `topic` | string | Yes | **Full namespaced** MQTT topic (e.g. `patient/00000000-0000-0000-0000-000000000002/sleep/critical`), echoed inside the payload; the app derives tier/kind from the topic via `parseTopic` |
| `stats` | object | No | Cumulative session counters maintained by the publisher |

There is no `deviceModel` or recording-window field in the payload today: those
are Stage 8 optional proposals (`docs/design/garmin-venu3-integration.md`),
**not implemented**.

`patient/<uuid>/sleep/background` carries two message types: **Background-tier readings**
(out-of-band values classified by `tier_rules.py`) and **periodic statistics**:
the statistics message carries `sessionId`, `patientId` and `publishedAt` but
**no `seq`**. Consumers must distinguish by `seq` presence — readings (any
tier, with `seq`) are persisted and shown live; stats messages are skipped for
storage and the vitals display, but still update session/network statistics
(`app/context/SleepContext.js:346-348`). See `docs/DATABASE.md`.

### Session Lifecycle Messages

The publisher owns the session lifecycle and publishes to the patient's
`session/` sub-namespace (`patient/<uuid>/session/...`), so the app's per-topic
statistics are unaffected.

| Topic | QoS | Fields |
|---|---|---|
| `patient/<uuid>/session/start` | 1 | `sessionId`, `event: "start"`, `patientId`, `deviceId`, `startedAt` |
| `patient/<uuid>/session/end` | 1 | `sessionId`, `event: "end"`, `patientId`, `deviceId`, `endedAt`, `totalReadings`, `reason` (optional) |

A **MQTT Last Will** is registered on `patient/<uuid>/session/end` (QoS 1;
`publisher/publisher.py:135-138`) so a crashed publisher still closes its
session. `totalReadings` is the exact reading count, used by the worker to
compute delivery loss.

### Other namespaced topics

| Topic | QoS | Payload |
|---|---|---|
| `patient/<uuid>/qos/ping` | probe's QoS (0/1/2) | `{type: "ping", pingId, qos}` — patient app only |
| `patient/<uuid>/qos/pong` | probe's QoS | Ping relayed verbatim by `publisher/echo.py` (`publisher/echo.py:57-69,120`) |
| `patient/<uuid>/recommendation` | 1 | AI nightly band (`ai/recommend.py`, `ai/demo.py`), keyed by payload `patientId`; payload fields below |

#### Recommendation payload (`patient/<uuid>/recommendation`)

Built by `ai/recommend.py:recommendation_payload`. The always-on
`sleep-ai-demo` loop (`ai/demo.py --all-patients`) publishes the demo patient's
synthetic payload and, for every other `role='patient'` account, the latest
stored session's payload from `ai/recommend.py:latest_recommendation_for_patient`
(stored readings mapped to an epoch timeline of 30 s per row for feature
extraction/gating; `window` still reports the stored first→last timestamps).

| Field | Type | Notes |
|---|---|---|
| `sessionId` | string (UUID) | Evaluated session |
| `patientId` | string (UUID) | Owner; app state is keyed on it |
| `band` | string \| null | `Healthy` / `Monitor` / `See Doctor`; `null` only on an unavailable manual `ai.recommend` result |
| `p_positive` | number \| null | Model positive score (0–1) |
| `thresholdFlagged` | boolean | Score crossed the review threshold |
| `threshold` | number \| null | Threshold used |
| `nightly` | object | Nightly features plus any gate error context (`error`, `duration_hours`, `min_tst_h`, …) |
| `window` | object \| null | Stored recording window `{start, end}` |
| `modelVersion`, `trainedOn`, `disclaimer`, `computedAt` | strings | Model/disclaimer metadata |
| `demoScenario`, `synthetic` | string / boolean | Demo patient only (`AI_DEMO_PATIENT_ID` rotating synthetic night); ignored by the app; absent on stored-session payloads |
| `limitedData` | boolean | Present and `true` on the best-effort last-sleep band when the stored night fails the full-night quality gates; absent on nights that pass the normal gates |
| `quality` | object | Present with `limitedData`: `{limitedData: true, reason, readingsCount, durationHours, coverage, maxGapSeconds, minTstHours, minValidReadingCoverage, maxAllowedGapSeconds}` (`ai/recommend.py:157-170`) |

The limited-data `limitedData: true` + `quality` pair is how the always-on
last-sleep path reports a best-effort band (e.g. the sparse 41-row Garmin
night, duration < `min_tst_h` 2.0 h) instead of `band: null`; the app
(`DISCLAIMER.limitedDataNote`, `app/config/displayText.js:103-104`) and the
Sleep Pattern Report/PDF (`PATTERN_REPORT_TEXT.limitedDataNotice`) render a
visible caveat whenever `limitedData` is true. A demo payload never carries
these keys.

### `stats` Sub-object

The publisher is the authoritative counter. It embeds cumulative totals in every message so the app always has an up-to-date session summary without counting locally.

| Field | Type | Description |
|---|---|---|
| `stats.critical` | number | Total Critical-tier messages published this session |
| `stats.important` | number | Total Important-tier messages |
| `stats.normal` | number | Total Normal-tier messages |
| `stats.background` | number | Total Background-tier messages |
| `stats.total` | number | Sum of all four tiers |

---

## Tier Classification

The shared rules live in **`publisher/tier_rules.py`** — the single source
of truth imported by the publisher, the benchmark runner and the benchmark
analysis. Edit the thresholds there and every consumer picks the change up.

Rules are evaluated strictly in this order, so overlapping ranges always
resolve the same way (HR 45 → Important, never Normal; HR 105 → Critical,
not Important):

| # | Condition | Tier | Topic | QoS |
|---|---|---|---|---|
| 1 | SpO2 < 90% OR HR < 40 bpm OR HR > 100 bpm | Critical | `patient/<uuid>/sleep/critical` | 2 |
| 2 | 90 ≤ SpO2 < 95% OR 40 ≤ HR < 50 bpm OR 90 < HR ≤ 100 bpm OR HRV < 20 ms | Important | `patient/<uuid>/sleep/important` | 1 |
| 3 | 95 ≤ SpO2 ≤ 100% AND 50 ≤ HR ≤ 90 bpm AND HRV ≥ 20 ms | Normal | `patient/<uuid>/sleep/normal` | 0 |
| 4 | All other readings (out-of-band values) | Background | `patient/<uuid>/sleep/background` | 0 |

`<uuid>` is the publisher's `PATIENT_ID` (the patient's app account UUID).
Thresholds and QoS mapping in `publisher/tier_rules.py` are unchanged.

Boundary convention: the checks are exclusive on the Critical side
(SpO2 = 90%, HR = 40/100 bpm land in **Important**) and inclusive on the
Normal side (SpO2 = 95%, HR = 50/90 bpm land in **Normal**). SpO2 = 100 is
Normal because many sensors clamp exactly at 100%. HRV < 20 ms escalates to
Important even when SpO2 and HR look fine. Motion is accepted for the ML
upgrade path but not used by the rule-based tiers.

---

## SleepContext State — Derived from Payload

The context keeps **per-patient state** in `patientStates`, keyed by payload
`patientId` (with `deviceId` fallback; `app/context/SleepContext.js:138,361-435`).
`parseTopic(topic)` (`app/context/SleepContext.js:33-62`) maps
`patient/<uuid>/sleep|session|qos/<leaf>` and
`patient/<uuid>/recommendation` to `{patientId, kind, tier}` and rejects
anything outside the namespace. Role scoping is enforced by subscriptions and
the broker ACL: patient sees its own `patient/<own-uuid>/#` (payload gate as
defence in depth), doctor subscribes the linked roster patients
(`app/context/SleepContext.js:180-200`), admin reads the granted wildcards.
The table maps each payload field to the state it updates:

| Payload field | Context state updated |
|---|---|
| `tier`, `spo2`, `heartRate`, `hrv`, `motion`, `timestamp`, `reason` | `patientStates[patientId].currentData` |
| `stats.*` | `patientStates[patientId].sessionStats` |
| `spo2` | `patientStates[patientId].spo2History` (appended, last 10 kept) |
| `tier`, `spo2`, `heartRate`, `timestamp`, `reason`, `topic`, `patientId`, `deviceId`, `sessionId`, `publishedAt` | `patientStates[patientId].eventLog` (Critical and Important only; identity kept on the entry) |
| `sessionId`, `tier`, `qos`, `seq`, `stats` | `networkStatsBySession` (delivery accumulator per session) and the derived `networkStats` |
| `seq`-bearing measured reading (own patient) | `daySummary` (patient only — `stats`, `vitals`, `readings`, `totalReadings`, `truncated`) via `applyLiveReading` when received at/after the in-flight fetch issue time; seq-less stats-only messages never count (`app/context/daySummary.js:80-123`, `app/context/SleepContext.js:582-592`) |
| `patientId` | `patientSnapshots` (per-patient last reading) |
| `deviceId` | `deviceSnapshots` (per-device last reading — the roster's LIVE overlay) |

### Persisted latest-session snapshot (patient only)

When a patient opens the app (provider mount) or revisits Home, the context
fetches `GET /readings/latest` (`app/auth/apiAuth.js:419-421`;
`app/context/SleepContext.js:295-320`, called at `:708-711` and
`app/screens/HomeScreen.js:49-53`) and maps the response through
`buildPersistedPatientState` (`app/context/SleepContext.js:122-191`) into the
same `patientStates[account]` entry the live MQTT path writes. The endpoint
contract is in `docs/AUTH_API.md`; the snapshot has `sessionId`, `deviceId`,
`startedAt`, `endedAt`, `totalReadings`, `stats`, `readings` (newest 500
`seq ASC`) and `latest` (highest-seq reading).

| Snapshot field | Context state | Mapping |
|---|---|---|
| `latest.tier/spo2/heartRate/hrv/motion/reason` | `currentData` | Copied; `motion` defaults to `0`, `reason` to `""`; `timestamp` is `formatTime(publishedAt \|\| ts)`; `lastUpdated: 'Last synced'` (`SleepContext.js:159-168`) |
| `stats.*` | `sessionStats` | `critical/important/normal/background/total` copied with `0` defaults (`:169-175`) |
| `readings[-10:].spo2` | `spo2History` | Last 10 persisted SpO2 values; `INITIAL_SPO2_HISTORY` when empty (`:128,176`) |
| `readings[-120:]` | `sleepTimeline` | `{ts, time, spo2, heartRate, hrv, motion, tier}` per reading, `ts` = `publishedAt \|\| Date.parse(ts)` (`:110-113,177-188`) |
| `readings` where `tier` is `Critical`/`Important` | `eventLog` | Newest-first, cap **50**; `id: 'persisted-<sessionId>-<seq>'`, `order: seq`, `duration: '—'`, `patientId` = account, `deviceId`/`sessionId` from the snapshot, `tsMs` = `readingEpoch(r)` (`:129-151`) |
| `latest.publishedAt` | `lastPublishedAt` | Guard value: a persisted seed never replaces state whose live `lastPublishedAt` is newer (and the snapshot must be present with `fetchedPublishedAt >= prior.lastPublishedAt`); live MQTT messages set `lastPublishedAt = data.publishedAt` (`SleepContext.js:309-316,506`) |

**Stats count persisted readings only.** Ingest persists reading rows
(any tier with `seq`) and skips seq-less background-stats messages, so the
snapshot's `stats` (and `totalReadings`) reflects saved `readings` rows — it is
not the publisher's live cumulative `stats` and can be lower. `readings` is
capped at the newest 500 `seq`s while `stats` aggregates every persisted
reading of the session (`api/db.py:1506-1508,1535-1565`). On arrival, a newer live
MQTT message replaces `currentData`/`sessionStats`/timeline/eventLog through
the normal update flow; the seed is a best-effort restore (failed/401 fetch
keeps live-only behaviour) and never touches doctor/admin, `deviceSnapshots`,
`patientSnapshots`, delivery accounting or latency.

### Day summary snapshot (patient only)

The patient screens' day view reads persisted `readings` — the day-scope
source of truth — through `GET /readings/day` (contract in
`docs/AUTH_API.md`) and keeps the result in the `daySummary` context value
(`app/context/SleepContext.js:251,821-822`); non-patient roles receive
`INITIAL_DAY_SUMMARY` (`app/context/daySummary.js:3-19`).

| Field | Meaning |
|---|---|
| `dateKey` | Device-local `YYYY-MM-DD` from local date getters — never the UTC date (`app/context/daySummary.js:24-33`) |
| `window.from` / `window.to` | UTC ISO instants of local midnight and "now", sent as `from`/`to` and echoed by the API (half-open `[from, to)`) |
| `stats` | `{critical, important, normal, background, total}` over all measured rows in the window |
| `vitals` | `{spo2, heartRate, hrv}` × `{min, avg, max}`; `null` when no in-window rows for that metric |
| `sessions` | Contributing sessions (`sessionId`, `startedAt`, `endedAt`, `readings` count), `startedAt ASC` |
| `readings` | Measured rows `ts ASC, seq ASC`, capped at `DAY_READINGS_LIMIT` (2000) — the report table renders these; live increments append the same entry shape while under the cap |
| `truncated` / `totalReadings` | Untruncated window count and `totalReadings > readings.length`; `stats`/`vitals` stay complete |
| `lastSyncedAt` | Client epoch-ms of the fetch that produced the snapshot |

- **Periodic statistics are never stored.** `ingest/worker.py:209` returns
  early for a `sleep/background` payload with no `seq`, so the day store holds
  measured rows only; `stats.background` counts measured rows classified
  `Background`. App-side, `applyLiveReading` returns the summary unchanged for
  a seq-less message (`app/context/daySummary.js:80-83`).
- **Fetch vs live:** `mergeDaySnapshot` replaces every server field wholesale
  with the response (it ignores `prev` counters, `:40-67`); `applyLiveReading`
  applies only to own-patient measured readings received at/after the in-flight
  fetch issue time (`app/context/SleepContext.js:333,582-592`), so a reading
  that raced a fetch is overwritten by the merge instead of double-counted.
- **Day rollover** (local date change while the app is open) resets
  `daySummary` to `INITIAL_DAY_SUMMARY` and refetches (`:584-588`); a fetch
  response whose date key no longer matches is discarded (`:339`).
- Session-scoped delivery accounting (`networkStats`,
  `networkStatsBySession`, `recordDelivery`) is unchanged and is **not**
  folded into `daySummary`.

---

## `data/sleep_data.csv` Schema

The CSV file is read by the Python publisher (and later by the ML pipeline) and replayed row-by-row to simulate a live sensor session.

### Column Headers

```
sr, rr, t, lm, bo, rem, sr, hr, sl
```

> **Known defect:** The header `sr` appears in both column 1 and column 7. `pandas.read_csv()` silently renames column 7 to `sr.1`. The Python publisher should reference columns by position or rename column 7 in the file.

### Column Definitions

| Position | Header | Likely Meaning | Observed Range | Notes |
|---|---|---|---|---|
| 1 | `sr` | SpO2 raw / Signal Ratio | 45–96 | Primary SpO2 proxy for tier classification |
| 2 | `rr` | Respiratory Rate (breaths/min) | 16–26 | Slightly above clinical normal (12–20) |
| 3 | `t` | Temperature (°F, normalised) | 85–99 | Plausible skin/oral temperature range |
| 4 | `lm` | Limb Movement index | 4–17 | Dimensionless; higher = more movement |
| 5 | `bo` | Blood Oxygen % (processed SpO2) | 82–96 | Recommended column for SpO2 — post-processing applied |
| 6 | `rem` | REM-related index / score | 61–100 | Probability or feature score, not raw REM time |
| 7 | `sr` *(duplicate)* | Stage Ratio / Secondary Signal | 0–9 | Duplicate header; reference as `sr.1` in pandas |
| 8 | `hr` | Heart Rate (BPM) | 50–76 | Resting sleep HR; plausible range |
| 9 | `sl` | Sleep Stage Label | 0–4 | Integer class label (see below) |

### Sleep Stage Labels (`sl` column)

| Value | Stage |
|---|---|
| 0 | Deep Sleep (N3 — Slow Wave Sleep) |
| 1 | Light Sleep (N1/N2) |
| 2 | REM Sleep |
| 3 | NREM (combined or N2) |
| 4 | Awake / Wake |

### Recommended Publisher Column Usage

Use `bo` (column 5) as the primary SpO2 input for tier classification, as it represents the processed blood oxygen percentage. Use `hr` (column 8) for heart rate. Derive HRV and motion from `lm` or `rr` if needed.

---

## `data/sleep_data_realistic.csv` Schema

The dataset used for live demos and DB ingestion. It is 526 rows (one session
minute per row) and is simpler and self-consistent (no duplicate headers).

> **Generator drift — resolved:** previously the committed file used `bo` for
> SpO2 and labeled its third vital `rr`, while `data/generate_data.py` emitted
> `spo2` and `hrv`. The committed file was regenerated in place (values
> unchanged — seed 42 — only the header renamed; see
> `docs/PROJECT_OVERVIEW.md`, Issue 3), so generator and file now agree. The
> publisher still accepts the legacy spellings (`bo` → SpO2, `lm` → motion
> fallbacks), and `publisher.load_csv` warns loudly when a CSV has no `hrv`
> column.

### Column Headers

```
minute, spo2, hr, hrv, motion, event
```

### Column Definitions

| Header | Meaning | Observed Range | Notes |
|---|---|---|---|
| `minute` | Session minute index | 0–479 | Repeats where apnea episodes overlap the minute loop; not published |
| `spo2` | Blood oxygen (SpO2 %) | 82.0–98.3 | Primary tier input |
| `hr` | Heart rate (BPM) | 48.2–67.1 | Published as `heartRate` |
| `hrv` | Heart rate variability — RMSSD (ms) | 10.2–52.2 | Apnea episodes 10.2–18.0; normal walk clamped 20–55 ms. Previously mislabeled `rr` |
| `motion` | Movement index | 0.0–0.4 | Publisher reads `lm` first, falling back to `motion` |
| `event` | Ground-truth label | `normal` / `apnea` | 467 normal, 59 apnea — available for ML training |

### Publisher Compatibility

`publisher/publisher.py` maps this file with no column-renaming needed:

* `spo2` ← `spo2` (the legacy `bo` spelling is still accepted via fallback)
* `heartRate` ← `hr`
* `hrv` ← `hrv` — RMSSD ms; if the column is absent, `load_csv` logs a loud
  warning and the constant `35` fallback applies
* `motion` ← `row.get("lm", row.get("motion", 0))` → resolves to `motion`

Tier distribution when replayed: 278 Normal, 191 Important, 57 Critical (526
rows) — unchanged by the `hrv` restore, since HRV < 20 ms always coincides with
the apnea SpO2 drop that already triggers the tier.

This remains the evaluation corpus and the seeded synthetic stream in the
dual-stream demo (`docs/design/garmin-venu3-integration.md`).

---

## `data/garmin/<night>.csv` Schema (optional recorded Venu 3 replay)

Adapter output for the optional second (Garmin Venu 3) stream, produced by
`garmin/adapter.py` from a redacted fixture `data/garmin/<night>.json`:

```
python -m garmin.adapter --input data/garmin/<night>.json --output data/garmin/<night>.csv
```

> **Real-night capture status:** a real Garmin Venu 3 night (sleep date
> 2026-12-23) is captured and adapted **locally only** as a privacy-held
> fixture (`data/garmin/2026-12-23.json` / `.csv`, gitignored — not
> committed; raw Personal API responses under the gitignored
> `data/garmin/raw/`; per-patient job output under the gitignored
> `data/garmin/raw/<uuid>/` and `data/garmin/patients/<uuid>/`). It yields a
> sparse 41-row replay (hourly SpO2 averages, no motion, sleep-stage totals
> only, `event = unlabeled`). The committed fixture remains the 12-minute
> hand-written sample `data/garmin/sample_night.json` used by the tests. The
> Personal API fetcher is `garmin/fetch_personal_api.py`
> (`tests/test_fetch_personal_api.py`); the per-patient nightly pull is
> `garmin/patient_job.py` (`docs/design/real-use-hardening.md` §C).
> The job has two host-cron modes: `--queued` (every minute, `flock`) selects
> rows with `status='active' AND last_fetch_status='queued'`
> (`garmin/patient_job.py:225-237,501-508,605-606`) — the flag set by
> `PUT /garmin/key` on save/re-save (`api/db.py:1164-1199`) — and `--all` runs
> at 07:17, 09:17 and 12:17 `Asia/Kuala_Lumpur` (three morning retries
> converted to server-local cron hours; `docs/DEMO_SETUP.md` §6.2) over only
> due rows: `list_due_keys(night)` selects `status='active' AND
> (last_fetch_night IS DISTINCT FROM <night> OR last_fetch_status IS DISTINCT
> FROM 'ok')` (`garmin/patient_job.py:207-223,607-608`), so retries skip
> patients already `ok` for that date and retry `no_data`/failures/other
> nights; no due rows prints `no due garmin_keys rows for <night> — nothing
> to do` exit 0 (`:613-618`). `--queued --dry-run` leaves the selected rows
> `queued` (`:324-333,414-420`); `--patient-id` is unchanged (`:599-604`).

### Column Headers

```
minute, spo2, hr, hrv, motion, event
```

### Column Definitions

| Header | Meaning | Notes |
|---|---|---|
| `minute` | Minute index within the fixture's sleep window (`sleepStart` floored to the minute) | `0 … bucket_count-1`, not a clock time. Samples outside `sleepStart`–`sleepEnd` are dropped (no extrapolation past the window edges) |
| `spo2` | SpO2 % — mean of samples falling in the minute, hold-last ≤ 5 min | `spo2Source: "summary"` refuses the night (`SummaryOnlySpO2Error`); absent/empty refuses (`MissingVitalError`) |
| `hr` | Heart rate (BPM) — mean of samples in the minute, linear interpolation ≤ 5 min | Absent/empty refuses (`MissingVitalError`) |
| `hrv` | HRV (RMSSD, ms) — mean of readings in the minute, hold-last ≤ 5 min; a nightly summary is held across the night and flagged `nightly-summary`; absent fails unless `--allow-fallback` (constant 35 ms, adapter result `hrvSource: "fallback-35"`) | Never fabricated from another channel |
| `motion` | Movement per minute (max reducer over the minute's samples); `0.0` when `motionSource: "absent"` | Documented optional default (`publisher` payload `motion` default `0`) |
| `event` | `unlabeled` for **every** row | Garmin provides no apnea labels; `apnea` is never fabricated |

### Gap and refusal policy

- Gaps of **at most 5 minutes** (`MAX_FILL_MINUTES` in `garmin/adapter.py`) are
  filled as above; longer gaps emit **no row** for the missing minutes.
- The adapter never emits NaN or blank vitals: a row is written only when
  `spo2`, `hr`, `hrv` and `motion` are all finite numeric values. A fixture that
  yields no such row raises `EmptyNightError`.
- Output is deterministic (same fixture → byte-identical CSV, LF endings), and
  keeps the `publisher.load_csv` column contract of the synthetic file.
- Linear interpolation for HR, hold-last for SpO2/HRV is the adapter's policy;
  downstream nothing else changes. A resulting > 60 s timestamp gap can make the
  nightly AI quality gate reject the night (`ai/nightly_adapter.py:188-202`):
  the always-on `sleep-ai-demo` last-sleep path evaluates stored readings on
  the row-order 30 s/row epoch timeline and, when the full-night gates still
  fail, publishes the real model's best-effort band flagged
  `limitedData: true` with a `quality` object (`docs/DATA_MODEL.md` recommendation
  payload; visible caveat in app/report) — no synthetic band is fabricated.
- Rows are replayed by a publisher instance with `CSV_PATH=data/garmin/<night>.csv`
  and `LOOP_CSV=false` as the second patient's stream (below).

### Dual-stream identity convention

- `PATIENT_ID` of each publisher instance is the **app account UUID** of its
  patient (`app/context/SleepContext.js:355-357`) and is the topic namespace
  `patient/<PATIENT_ID>/...`; the publisher derives its `p-<PATIENT_ID>`
  credential from `MQTT_AUTH_SECRET` (`publisher/publisher.py:68-81`). The
  seeded synthetic patient is `patient@sleep.com`
  (`00000000-0000-0000-0000-000000000002`); the Garmin replay patient is the
  seeded `patient2@sleep.com` (`00000000-0000-0000-0000-000000000004`,
  `Patient Two`, no physical profile), seeded unlinked and linked to the doctor
  with `POST /auth/link-doctor`.
- Each patient's devices live in the `devices` registry, owned per patient:
  `sleepband-001` for the synthetic stream, `venu3-001` for the
  `watch-up.sh` Garmin replay (bound via `POST /devices/bind`, which now also
  attaches it as a `demo_band` watch source), or `garmin-<full-uuid>`
  auto-created by `PUT /garmin/key` for the nightly job path
  (`api/main.py:617-646`). `DELETE /devices/{device_id}` removes a
  caller-owned row; deleting the caller's `garmin-<full-uuid>` also clears
  their Garmin key, and deleting a Connect IQ device revokes its device token
  and prunes an emptied watch (`api/db.py:860-888`). The registry cross-checks
  attribution while the topic patient is authoritative
  (`ingest/worker.py:287-319`).
- **Unified watch / source grouping (presentation only).** `GET /devices`
  keeps the flat `devices` array and adds `watches`:
  `[{watch_id, display_name, created_at, sources: [{kind, device_id,
  display_name, created_at}]}]` with
  `kind ∈ {garmin_connect, connect_iq, demo_band}` (`watch_sources_kind_check`,
  `docs/DATABASE.md`). `demo_band` is the simulated/replay band kind: the
  synthetic `sleepband-001`, the `watch-up.sh` `venu3-001` replay, and any
  legacy custom bind all attach as `demo_band` (`POST /devices/bind` or the
  startup backfill's third pass); `GET /patients` adds the same per roster
  row (`api/db.py:761-814, 1325-1348,1386`). For patient2 the backfill groups
  `garmin-<uuid>`, `venu3-ciq-001` and any other owned device under one watch
  (`api/db.py:672-722`) — every bound device now belongs to a watch, so
  “Other devices” is only a fallback for old-API/unmapped rows. Because the
  PK is `(watch_id, kind)`, a second `demo_band` device id creates a second
  watch (accepted, `docs/design/devices-page-cleanup.md` §6 Q1). Ingest never
  reads `watches`/`watch_sources` — `devices` remains the attribution map
  (`docs/DATABASE.md`). New Connect IQ pairings mint a unique server-side
  `ciq-<uuid4>` device id per watch; the shared `venu3-ciq-001` is legacy
  staging only.
- Two concurrent publishers produce two independent `sessions` rows (distinct
  `patient_id`/`device_id`), each keyed by its own `sessionId`; readings,
  alerts and `session_stats` are per session, and the app keeps per-session
  delivery accounting (`networkStatsBySession`) and per-patient state
  (`patientStates`). Ingest and the `devices` attribution map are unchanged
  (`tests/test_dual_stream.py`). The launcher `deploy/watch-up.sh` starts both
  watch containers from `deploy/watches.conf` (`docs/DEMO_SETUP.md` §7.4).
- Per-patient Garmin nights fetched by the job (`--queued` within ~1 min of a
  key save via `last_fetch_status='queued'`, `api/db.py:1164-1199`, or a morning
  `--all` retry) live under gitignored
  `data/garmin/patients/<uuid>/<night>.json|.csv` and publish as device
  `garmin-<full-uuid>` (`garmin/patient_job.py:111-113,289-443`); the replayed
  CSV keeps the same `minute,spo2,hr,hrv,motion,event` contract above.

---

## Connect IQ live watch rows (optional live source)

Optional additive live path (`docs/design/ciq-venu3-live-source.md`):
`connectiq/collector/` on the Venu 3 posts one row per minute as JSON to
`POST /ciq/reading` (plus `POST /ciq/session` for start/end). The bridge
(`api/ciq.py`) parses the raw JSON body regardless of `Content-Type`,
authenticates the caller with a **device token** (`smon_ciq_v1_…`, returned
once by the pairing claim; `deviceId` must match the token's device) or the
legacy patient JWT (body `token` or `Authorization` header — transitional
staging path), rate-limits ~1/min/device, maps the watch `sessionId`
(`ciq-…`) deterministically to a UUID (`uuid5(NAMESPACE_URL,
"sleepmonitor-ciq:" + raw)`) and publishes the same payload schema as the
publisher above — `stats` omitted (ingest derives), `event = unlabeled`, no
apnea labels.

**Paired flow (in-app onboarding).** A fresh watch has no credentials and
pairs through the API (`docs/AUTH_API.md` §Connect IQ bridge & watch pairing):

| Endpoint | Auth | Body → response |
|---|---|---|
| `POST /ciq/pair/request` | none (watch) | `{client:"ciq-collector", version:1}` → `{code:"XXXX-XXXX", expiresInSeconds:600}` |
| `POST /ciq/pair/claim` | code in body | `{code}` → `202 {status:"pending", retryAfterSeconds:5}` while pending; `200 {status:"claimed", deviceId:"ciq-<uuid4>", token:"smon_ciq_v1_...", endpoint, sessionEndpoint}` once (single-use); `404` unknown, `410` expired/consumed |
| `POST /ciq/pair/confirm` | patient Bearer JWT (app) | `{code, display_name?}` → `{watch, deviceId}` — creates the `devices` row, `connect_iq` source and watch atomically |

The watch persists the claimed credentials in `Application.Storage`
(`ciq_token`, `ciq_device_id`, `ciq_endpoint`, `ciq_session_endpoint`),
which take precedence over the legacy `.SET` app properties (`token`,
`deviceId`, `endpoint`, `sessionEndpoint`). Collecting requires token,
deviceId and endpoint all non-empty (`sessionEndpoint` optional); any missing
piece sends the watch to pairing. Pairing changes only how the watch obtains
credentials — no transport claim changes.

Watch row → bridge wire fields (`connectiq/collector/README.md`):

| Field | Type | Notes |
|---|---|---|
| `sessionId` | string | Raw watch id (`ciq-…`); mapped to UUID by the bridge |
| `deviceId` | string | Device id bound to the token: server-minted `ciq-<uuid4>` in the paired flow (unique per watch); `venu3-ciq-001` is the legacy `.SET` staging fallback only |
| `seq` | number | Monotonic per-session counter starting at 1 |
| `elapsedSec` | number | Watch elapsed seconds at row time (not published) |
| `spo2` | number | SpO2 % — hourly watch history, held across minutes (no SpO2 gain) |
| `hr` | number | Mean HR from the minute's R-R intervals |
| `hrv` | number | RMSSD from the minute's R-R intervals (ms) |
| `motion` | number | Accelerometer epoch — recorded, **ignored by the tier rules** |
| `event` | string | Always `unlabeled` (validated literal; no apnea labels) |
| `token` | string | Device token (`smon_ciq_v1_…`) from the pairing claim, or legacy patient JWT (staging); sent in the JSON body, never committed |

Session events carry `sessionId`, `deviceId`, `event: start|end`, optional
`totalReadings`/`reason` and publish to `patient/<uuid>/session/{start,end}`
at QoS 1. This is a **live vitals relay**: the watch→phone→HTTPS leg is
**outside the MQTT QoS evaluation** (QoS 2 delivery claims remain proven only
on the synthetic corpus per `benchmark/README.md`); SpO2 stays hourly, motion
is recorded but not classified, and the recorded-night dual-stream replay
remains the demo backbone/fallback. Ingest and the `devices` shape are
unchanged — the additive `watches`/`watch_sources` and CIQ pairing/token
tables are API-side only (`docs/DATABASE.md`), and the bridge publishes the
existing payload contract.

---

## SleepContext — eventLog Entry Shape

```js
{
  id:        string,   // `${now}-${order}` for live entries; `persisted-<sessionId>-<seq>` for persisted-seed entries
  order:     number,   // monotonic receive counter — newest-first ordering
  tier:      string,   // 'Critical' or 'Important'
  time:      string,   // data.timestamp from payload (e.g. '02:14 AM')
  spo2:      number,
  hr:        number,
  duration:  string,   // always '—' in Phase 1 (not yet calculated)
  topic:     string,   // full namespaced MQTT topic
  reason:    string,
  patientId: string|null,  // payload patientId (app account UUID)
  deviceId:  string|null,  // payload deviceId
  sessionId: string|null,  // payload sessionId
  tsMs:      number,   // payload publishedAt — dedupe key vs GET /alerts
}
```

The log is per-patient (`patientStates[patientId].eventLog`), newest-first and
capped at 50 entries. Only Critical and Important events are logged — Normal
and Background are discarded at ingestion time in `SleepContext`. In doctor mode
the context merges all patients' logs (newest-first, capped at 50) and
`alertHistory.js` dedupes on
`patientId | tier | publish-second | spo2 | hr` (`alertHistory.js:21-22`).

---

## SleepContext — networkStats Shape

```js
{
  connected:   boolean,
  critical:    { count: number, delivery: number|null },
  important:   { count: number, delivery: number|null },
  normal:      { count: number, delivery: number|null },
  background:  { count: number, delivery: number|null },
}
```

`connected` reflects the live connection state (set on connect, cleared on loss while the client reconnects). `count` is the number of **distinct** `seq` values received for that tier since the app joined the session; `delivery` is measured, not hardcoded:

```
delivery = round(count / (stats[tier] - baseline) × 100)     // capped at 100
baseline = stats[tier] - 1  at the first message for that tier
```

The baseline is captured at join, so a late-joining app starts near 100%; it resets when `data.sessionId` changes. Accumulators are kept per session
(`networkStatsBySession`, keyed by `sessionId`; `app/context/SleepContext.js:140-230`) because `seq` is per-session — a second publisher's session
never resets the first. In patient mode `networkStats` is that patient's own stream; in doctor/admin mode it aggregates the freshest session per
stream, and `NetworkScreen` renders the per-session breakdown (`app/screens/admin/NetworkScreen.js:132-150`).

## SleepContext — latencyStats Shape

```js
{
  0: { ms: number|null, samples: number },
  1: { ms: number|null, samples: number },
  2: { ms: number|null, samples: number },
}
```

Estimated latency (**RTT/2**) per QoS level. `ms` is the **window median** of completed round trips (rounded to 2 dp), `samples` the number of live samples. Samples older than 15 s are dropped; an empty window yields `null`, which the UI renders as `—`. These are on-device estimates — the authoritative latency figures come from the single-clock benchmark.
