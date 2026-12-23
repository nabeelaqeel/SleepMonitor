# Data Model

## MQTT Message Payload

All four MQTT topics share the same JSON payload schema. The publisher constructs and sends this; `SleepContext.js` parses and consumes it.

### Full Schema

```json
{
  "sessionId":   "9b87cfb7-5159-4eed-9722-edecd5d4de3f",
  "patientId":   "patient-001",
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
  "topic":     "sleep/critical",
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
| `patientId` | string | Yes | Identifies the monitored patient. In the live app this is the patient's **app account UUID** (e.g. `00000000-0000-0000-0000-000000000002`), so patient-mode state and the patient gate (`app/context/SleepContext.js:268-271`) isolate each patient; the doctor roster matches devices, not `patientId` (`docs/DEMO_SETUP.md` §4) |
| `seq` | number | Yes | Monotonic per-session counter starting at 0. Gaps reveal QoS 0 loss |
| `publishedAt` | number | Yes | Publish time as epoch milliseconds. Enables real end-to-end latency (`ts - published_at`) |
| `tier` | string | Yes | `"Critical"` / `"Important"` / `"Normal"` / `"Background"` — drives all UI logic |
| `spo2` | number | Yes | Blood oxygen saturation (%) |
| `heartRate` | number | Yes | Heart rate in BPM |
| `hrv` | number | Yes | Heart rate variability — RMSSD in milliseconds |
| `motion` | number | No | Limb/body movement index. Defaults to `0` if absent |
| `timestamp` | string | Yes | Formatted time string displayed in the event log (e.g. `"02:14 AM"`) |
| `reason` | string | No | Human-readable classifier explanation. Defaults to `""` if absent |
| `qos` | number | Yes | QoS level used (0, 1, or 2). Used by the app to assign a display latency value |
| `topic` | string | Yes | MQTT topic name, echoed inside the payload and shown in the event log |
| `stats` | object | No | Cumulative session counters maintained by the publisher |

There is no `deviceModel` or recording-window field in the payload today: those
are Stage 8 optional proposals (`docs/design/garmin-venu3-integration.md`),
**not implemented**.

`sleep/background` carries two message types: **Background-tier readings**
(out-of-band values classified by `tier_rules.py`) and **periodic statistics**:
the statistics message carries `sessionId`, `patientId` and `publishedAt` but
**no `seq`**. Consumers must distinguish by `seq` presence — readings (any
tier, with `seq`) are persisted and shown live; stats messages are skipped for
storage and the vitals display, but still update session/network statistics.
See `docs/DATABASE.md`.

### Session Lifecycle Messages

The publisher owns the session lifecycle and publishes to a separate `session/#`
topic namespace, so the app's per-topic statistics are unaffected.

| Topic | QoS | Fields |
|---|---|---|
| `session/start` | 1 | `sessionId`, `event: "start"`, `patientId`, `deviceId`, `startedAt` |
| `session/end` | 1 | `sessionId`, `event: "end"`, `patientId`, `deviceId`, `endedAt`, `totalReadings`, `reason` (optional) |

A **MQTT Last Will** is registered on `session/end` (QoS 1) so a crashed publisher
still closes its session. `totalReadings` is the exact reading count, used by the
worker to compute delivery loss.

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
| 1 | SpO2 < 90% OR HR < 40 bpm OR HR > 100 bpm | Critical | `sleep/critical` | 2 |
| 2 | 90 ≤ SpO2 < 95% OR 40 ≤ HR < 50 bpm OR 90 < HR ≤ 100 bpm OR HRV < 20 ms | Important | `sleep/important` | 1 |
| 3 | 95 ≤ SpO2 ≤ 100% AND 50 ≤ HR ≤ 90 bpm AND HRV ≥ 20 ms | Normal | `sleep/normal` | 0 |
| 4 | All other readings (out-of-band values) | Background | `sleep/background` | 0 |

Boundary convention: the checks are exclusive on the Critical side
(SpO2 = 90%, HR = 40/100 bpm land in **Important**) and inclusive on the
Normal side (SpO2 = 95%, HR = 50/90 bpm land in **Normal**). SpO2 = 100 is
Normal because many sensors clamp exactly at 100%. HRV < 20 ms escalates to
Important even when SpO2 and HR look fine. Motion is accepted for the ML
upgrade path but not used by the rule-based tiers.

---

## SleepContext State — Derived from Payload

The context keeps **per-patient state** in `patientStates`, keyed by payload
`patientId` (with `deviceId` fallback; `app/context/SleepContext.js:270-271`).
Patient mode reads only its own account's entry; doctor mode reads all entries.
The table maps each payload field to the state it updates:

| Payload field | Context state updated |
|---|---|
| `tier`, `spo2`, `heartRate`, `hrv`, `motion`, `timestamp`, `reason` | `patientStates[patientId].currentData` |
| `stats.*` | `patientStates[patientId].sessionStats` |
| `spo2` | `patientStates[patientId].spo2History` (appended, last 10 kept) |
| `tier`, `spo2`, `heartRate`, `timestamp`, `reason`, `topic`, `patientId`, `deviceId`, `sessionId`, `publishedAt` | `patientStates[patientId].eventLog` (Critical and Important only; identity kept on the entry) |
| `sessionId`, `tier`, `qos`, `seq`, `stats` | `networkStatsBySession` (delivery accumulator per session) and the derived `networkStats` |
| `patientId` | `patientSnapshots` (per-patient last reading) |
| `deviceId` | `deviceSnapshots` (per-device last reading — the roster's LIVE overlay) |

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
> `data/garmin/raw/`). It yields a sparse 41-row replay (hourly SpO2
> averages, no motion, sleep-stage totals only, `event = unlabeled`). The
> committed fixture remains the 12-minute hand-written sample
> `data/garmin/sample_night.json` used by the tests. The Stage 8 Personal
> API fetcher is `garmin/fetch_personal_api.py` (`tests/test_fetch_personal_api.py`).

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
  nightly AI gate return "session does not meet coverage/gap criteria"
  (`ai/nightly_adapter.py:188-202`) — the honest failure mode.
- Rows are replayed by a publisher instance with `CSV_PATH=data/garmin/<night>.csv`
  and `LOOP_CSV=false` as the second patient's stream (below).

### Dual-stream identity convention

- `PATIENT_ID` of each publisher instance is the **app account UUID** of its
  patient (`app/context/SleepContext.js:268-271`). The seeded synthetic patient
  is `patient@sleep.com` (`00000000-0000-0000-0000-000000000002`); the Garmin
  replay patient is the seeded `patient2@sleep.com`
  (`00000000-0000-0000-0000-000000000004`, `Patient Two`, no physical
  profile), seeded unlinked and linked to the doctor with
  `POST /auth/link-doctor`.
- Each patient owns its bound device (`POST /devices/bind`): `sleepband-001`
  for the synthetic stream, `venu3-001` (example) for the Garmin replay; the
  registry (`devices`) attributes Postgres rows per session.
- Two concurrent publishers produce two independent `sessions` rows (distinct
  `patient_id`/`device_id`), each keyed by its own `sessionId`; readings,
  alerts and `session_stats` are per session, and the app keeps per-session
  delivery accounting (`networkStatsBySession`) and per-patient state
  (`patientStates`). No ingest or schema change is involved
  (`tests/test_dual_stream.py`).

---

## SleepContext — eventLog Entry Shape

```js
{
  id:        string,   // `${now}-${order}` at receive time (order = monotonic counter)
  order:     number,   // monotonic receive counter — newest-first ordering
  tier:      string,   // 'Critical' or 'Important'
  time:      string,   // data.timestamp from payload (e.g. '02:14 AM')
  spo2:      number,
  hr:        number,
  duration:  string,   // always '—' in Phase 1 (not yet calculated)
  topic:     string,   // MQTT topic name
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
