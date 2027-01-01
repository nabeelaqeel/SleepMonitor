# Design: day-scoped patient view + day "Sleep report"

Status: **implemented on `feature/day-scope-and-sleep-report`** (2027-01-01;
commits `69ad84d`, `6a6f4e0`, `b038b92`, `3f3aa36`, `6ff96f9`, `5617d40`, `6227945`) — direction
agreed with the owner; scope check, task breakdown and delegation belong to
`fyp-manager`. Scope: `api/` (one new patient-only endpoint), `app/` (context
state, Home/Report screens, PDF builder, display strings, auth client) and
docs. No schema change, `ingest/` unchanged, and none of the locked decisions
touched (`publisher/tier_rules.py`, `benchmark/README.md`,
`mosquitto/mosquitto.conf` all stay as-is).

**Implementation status (updated 2027-01-01):**

| Stage / item | Status | Evidence |
|---|---|---|
| API — patient-only `GET /readings/day` | Implemented | `api/main.py:619-647` (401 bad bearer, 403 non-patient `Only patients view their day readings`, naive bound 422, `from >= to` 422, span > 48 h 422, UTC normalise; route beside `GET /readings/latest` `:602-616`); `api/db.py:1597-1598` (`DAY_READINGS_LIMIT = 2000`, `DAY_WINDOW_MAX_SPAN = timedelta(hours=48)`) and `patient_day_summary()` `:1601-1719` (stats/vitals over all in-window rows, `sessions` `started_at ASC`, `readings` `ts ASC, seq ASC` capped, `truncated`/`totalReadings`); tests `tests/test_api_readings.py:364-551` (7 new DB-backed cases) |
| App — day state (`daySummary`, `refreshDaySummary`) | Implemented | `app/auth/apiAuth.js:424-429` `fetchDaySummary`; `app/context/daySummary.js` (`DAY_READINGS_LIMIT = 2000` `:1`, `INITIAL_DAY_SUMMARY` `:3-17`, `localDayWindow` `:24-33`, `mergeDaySnapshot` `:40-67`, `applyLiveReading` `:80-123`); `app/context/SleepContext.js:21` `DAY_REFRESH_MS = 10000`, `:251` state, `:265-267` refs, `:324-345` `refreshDaySummary` (`dayInFlightRef`, `dayIssuedAtRef` set before the await, date-key guard on merge, catch keeps last summary), `:582-592` live increment / rollover, `:713-729` patient-only effect (mount + `AppState` active + active-gated interval), `:821-822` provider value; session-scoped `networkStats`/`networkStatsBySession`/`recordDelivery` unchanged |
| App — Home "Today" strip | Implemented | `app/screens/HomeScreen.js:46-53` focus refresh (`refreshLatestReading` + `refreshDaySummary`), `:127-168` day strip (`No readings yet today` / `—` on an empty day, tier chips via `tierShortLabel`, `min / avg / max` with units); `app/config/displayText.js:96-109` `DAY_TEXT` (incl. `spo2Unit`/`hrUnit`/`hrvUnit`) |
| App — day-scoped "Sleep report" + doctor live-session caller | Implemented | `app/services/exportSessionReport.js:76-262` `buildSleepReportPdf`, `:264-275` `exportSleepReport`/`shareSleepReport` (old `buildSessionReportPdf`/`exportSessionReport`/`shareSessionReport` removed); `app/config/displayText.js:191-201` `SLEEP_REPORT_TEXT`, `:177-181` `EXPORT_SHEET_TEXT.liveSession`; `app/screens/ReportScreen.js:17,21-25,39,97-110` day args; `app/screens/doctor/PatientDetailScreen.js:188-202,243-251` `scopeLabel: 'Live session'`, `sessions: []`, live-session sheet copy (fix `6ff96f9`) |
| Docs — API, architecture, data model, checklist, design note | Complete (2027-01-01) | `docs/AUTH_API.md` (endpoint row, `## Day summary endpoint (patient only)` contract, `fetchDaySummary` app row), `docs/ARCHITECTURE.md` (state shape, update-flow step, `### Day-scoped summary (patient only)`, Home/Report/PatientDetail entries), `docs/DATA_MODEL.md` (payload → `daySummary` row, `### Day summary snapshot (patient only)`), `docs/DEVICE_TESTING.md` §C C5–C13; sweep 2027-01-01: `.venv-dev/bin/python -m pytest tests/ benchmark/tests/ ai/tests/ -q` → **723 passed / 0 failed / 0 skipped** (local Postgres up); babel parse check on the 8 modified app files ok; `ruff check api ingest publisher garmin` clean |
| Fix wave — doctor live-session report copy, truncation note, escaping, sheet wiring | Implemented | `5617d40`: `buildSleepReportPdf` takes `measuredOnly = true` (`app/services/exportSessionReport.js:88`) and prints `sleepOnlyNote` or `liveStatsNote` under the QoS table (`:252`); the doctor passes `measuredOnly: false` with `truncated: liveReadings.length < liveTotal` / `totalReadings: liveTotal` (`app/screens/doctor/PatientDetailScreen.js:188-202`) so a 120-row timeline subset prints `liveTruncationNote` ("Showing the last N of TOTAL session readings.") (`exportSessionReport.js:172-174`; `app/config/displayText.js:194-197`); `rowDisplayTime` and the tier/current-tier labels are HTML-escaped (`:165,169,234`); the patient day export row is disabled when `dayStats.total === 0` (`app/screens/ReportScreen.js:148-149`; `EXPORT_SHEET_TEXT.session.unavailable`, `displayText.js:175`) |
| Fix wave — API tests | Implemented | `6227945`: `tests/test_api_readings.py` 13 tests, adding `test_day_omitted_bounds_422` (`:520-532`) and `test_day_same_ts_orders_by_seq` (`:535-551`); full sweep 2027-01-01 after the fix wave: `.venv-dev/bin/python -m pytest tests/ benchmark/tests/ ai/tests/ -q` → **725 passed / 0 failed / 0 skipped** |
| Docs — whole-branch review pass | Complete (2027-01-01) | this commit (`docs/` only): re-anchored report references (`docs/ARCHITECTURE.md`, `docs/DEVICE_TESTING.md` C10–C12 + I17, `docs/DEMO_SETUP.md` §7.2, decision anchors in this note), documented `measuredOnly` / `liveStatsNote` / `liveTruncationNote` and the disabled-on-empty-day day row, added the omitted-bounds test citation (`docs/AUTH_API.md`), corrected the D3 rollover, D5 live-session and doctor row-enable wording |
| Remaining (manual on-device) | Still remaining | `docs/DEVICE_TESTING.md` §C C5–C13 — live day increments, publisher restart/stop survival, local-midnight rollover, non-UTC timezone, PDF truncation past 2,000 rows, sleep-only note, doctor "Live session" export (now incl. the live-stats note and 120-row `liveTruncationNote`), disabled day export row on an empty day, API-down resilience; the app has no test runner |

## Intent

Today the patient app scopes everything to one publisher session: the live
cards, the on-screen counters and the exported "Session report" all reset or
go stale the moment the publisher ends its session. The owner wants:

1. the patient screens to show a **day-scoped view** that keeps updating and
   survives a session ending;
2. the on-screen counts to be **day counts**;
3. the exported report to carry **as much measured data as possible**, with an
   explicit statement that it is sleep (measured) data.

This note records the agreed design. It is not an implementation plan.

## Current-state findings (file:line evidence)

| Area | Finding |
|---|---|
| Live session counters | `app/context/SleepContext.js:528-536` overwrites `sessionStats` from each payload's `stats`. That counter is the publisher's per-process `_stats` (`publisher/publisher.py:95`, incremented at `:248-249`), reset on launch and ended at `session/end` (`publisher/publisher.py:211-232`, `totalReadings: _stats["total"]`). Payload stats include periodic statistics messages in `background`/`total`; persisted `readings` do not. |
| Publisher timing | `now_iso()` (`publisher/publisher.py:201-203`) stamps the payload `timestamp` with wall-clock send time (`HH:MM AM/PM`). Replay loop `publisher/publisher.py:345-365`; `PUBLISH_INTERVAL` `:54`, `LOOP_CSV` `:55`, `STATS_INTERVAL` `:60`. With `LOOP_CSV=true` the 526-row night replays every ~26 s at demo `PUBLISH_INTERVAL=0.05`, so a clock-hour windows filter would be empty at an afternoon demo. |
| Persistence | Only seq-bearing messages are stored: `ingest/worker.py:209` returns early for `sleep/background` without `seq` (periodic statistics). `readings` table + indexes `postgres/init/01_schema.sql:103-121` (`idx_readings_patient_ts (patient_id, ts DESC)`). `published_at` is `TIMESTAMPTZ`, surfaced as epoch-ms `publishedAt` by `_reading_entry` (`api/db.py:1468-1497`). |
| Existing patient endpoint | `GET /readings/latest` (`api/main.py:600-615`) returns the newest reading-bearing session for the patient (`401` on bad bearer, `403` for non-patient roles). `latest_patient_session` (`api/db.py:1499-1594`) scopes `sessions` **and** `readings` by the caller's `patient_id` — the guard this design mirrors. |
| Dataset | `data/sleep_data_realistic.csv`: 526 rows; Normal 278 / Important 191 / Critical 57 / Background 0. |
| Current report | `app/screens/ReportScreen.js:89-102,128-148` builds a session-scoped PDF from `sessionStats`/`sleepTimeline`; `app/services/exportSessionReport.js` renders "Sleep Session Report", timeline capped at 120 entries in memory (`app/context/SleepContext.js:503`) and, after restore, `readings.slice(-120)` of the 500 the API returns (`app/context/SleepContext.js:174`; `api/db.py:1564`). |
| Doctor report | `app/screens/doctor/PatientDetailScreen.js:188-200` builds its session report from live `patientStates` via the same `exportSessionReport` builder. |
| Wording | `app/config/displayText.js:20-25` `TIER_LONG_LABELS` (Important → "Moderate", Normal → "Low Priority"); `:149-168` `EXPORT_SHEET_TEXT` session/pattern sheet labels. |
| Verification | `app/package.json` has no test script — app verification is syntax checks plus the manual checklist in `docs/DEVICE_TESTING.md`. |

The graph was consulted first (`graphify-out/GRAPH_REPORT.md` snapshot
2027-01-01) and confirmed that no day-scoped endpoint, context value or "Sleep
report" existed at design time — this section and the "Likely files touched"
list describe the pre-build tree; the implementation status table above holds
the shipped anchors.

## Decisions

**D1 — Scope is the calendar day, device local time.** The app computes local
midnight → now, converts both to UTC ISO-8601 instants, and sends them as
`from` / `to`. The response echoes them as `window.from` / `window.to`.

- *Rejected:* a 22:00–08:00 clock-hour night window. Payload `timestamp` is
  wall-clock at send time (`publisher/publisher.py:201-203`) and `LOOP_CSV`
  replays the whole night every ~26 s at demo pace, so an afternoon demo would
  filter to nothing. A day window always works and still reads as "Today".

**D2 — Source of truth is persisted `readings` in Postgres, via one new
patient-scoped endpoint.** `GET /readings/day?from=<ISO>&to=<ISO>` — patient
only, same bearer/role guard pattern as `GET /readings/latest`
(`api/main.py:602-616`; raises 401/403 the same way). Every query is scoped by
the caller's `patient_id` on both `sessions` and `readings`, mirroring
`latest_patient_session` (`api/db.py:1499-1513`).

- `stats` and `vitals` are computed over **all** measured readings in the
  window, not over the (possibly truncated) `readings` list.
  `stats.background` counts measured rows whose tier is `Background`; seq-less
  periodic statistics messages are never stored (`ingest/worker.py:209`) and
  are therefore outside the totals.
- `readings` holds measured rows in the window, ordered `ts ASC, seq ASC`,
  capped by module constant `DAY_READINGS_LIMIT = 2000`; `truncated` is true
  when more rows exist and `totalReadings` carries the untruncated count. The
  owner left the cap open; 2,000 with a truncation note is the lead's call.
- `vitals` averages rounded to 1 decimal; each of min/avg/max is `null` when
  there are no rows for that metric.
- `sessions` lists the sessions that contributed readings in the window
  (scoped to the caller), each with its window reading count.
- Existing `GET /readings/latest` is untouched — it still powers the
  last-session restore (`SleepContext.js:295-322`).
- *Rejected:* client-only counting in AsyncStorage. It would forget data on
  reinstall/new device, could not survive a session ending on the server side,
  and would duplicate the persisted truth the ingest worker already writes.

**D3 — Live updates.** `SleepContext` keeps live MQTT for the current-reading
cards (`currentData`, `spo2History`) exactly as today. The day state is a new
context value (`daySummary`) fetched on mount, screen focus and app-active,
and refreshed on an interval (~10 s) while the patient app is connected.
Between fetches, each own-patient measured MQTT reading (seq-bearing) bumps
local day counters/statistics so the screen updates immediately.

- *Double-count rule:* a local increment applies only to readings received
  **after** the in-flight fetch was issued, and every fetch **replaces** the
  counters wholesale with server truth.
- *Midnight rollover:* a local-date change observed on a message resets
  `daySummary` to `INITIAL_DAY_SUMMARY` and refetches
  (`app/context/SleepContext.js:582-588`). A refresh recomputes the day window
  and points the date-key ref at the new day before awaiting; on success the
  new day's window replaces the summary, on failure the last summary is kept
  (`:324-345`).
- The provider exposes `refreshDaySummary()` alongside
  `refreshLatestReading()`.
- *Rejected:* last-session-only retention (what `/readings/latest` gives
  today). It drops the morning session as soon as a new session starts and
  cannot show a full day's totals.

**D4 — Session-scoped QoS accounting does not change.** Per-tier delivery
accounting (`networkStats`, `networkStatsBySession`, `recordDelivery` at
`SleepContext.js:360-440`) stays session-scoped: delivery % is only meaningful
against a session's `seq` baseline and is the FYP's evaluation evidence. It is
not folded into the day view.

**D5 — Report.** Replace the current session-scoped "Session report" export
(`ReportScreen.js:128-148`, `exportSessionReport.js`) with one day-scoped
**"Sleep report"**: day window, sessions that contributed, measured-reading
tier totals and distribution, SpO2/HR/HRV min/avg/max, the QoS topic mapping
table scaled to the day's measured counts, the full table of measured readings
from `GET /readings/day` (with a truncation note when `truncated`), and the
standard `DISCLAIMER` footer. The day-scoped patient report is sleep-only by
construction and carries `SLEEP_REPORT_TEXT.sleepOnlyNote` (periodic statistics
messages are excluded and why); the doctor's live-session copy on the same
builder passes `measuredOnly: false` and carries `liveStatsNote` instead (its
counts are the publisher's live session statistics and do include periodic
statistics messages), and discloses its 120-row subset with
`liveTruncationNote` (`app/config/displayText.js:194-197`;
`app/services/exportSessionReport.js:88,172-174,252`). There is **no toggle**
for including them: those messages are not persisted, so an "include
everything" variant cannot be produced from the day store; that is the lead's
call. The AI "Sleep pattern report (nightly)" export is unchanged.

**D6 — Doctor side is out of scope for the day view.**
`PatientDetailScreen.js:188-202` keeps its session-scoped report (label it
"Live session") but feeds the same rebuilt report builder, so there is one
builder. A day-scoped doctor view needs a doctor-authorised per-patient
summary endpoint — a later follow-up, listed below.

**D7 — User-facing wording lives in `app/config/displayText.js`** (repo
convention); renames stay consistent with `TIER_LONG_LABELS`
(`displayText.js:20-25`, Important → "Moderate", Normal → "Low Priority" in
reports).

## Endpoint contract — `GET /readings/day`

Query: `from` and `to`, UTC ISO-8601 instants (the caller's local-midnight and
now). Patient bearer only; 401 invalid/missing bearer, 403 non-patient role.

Response shape:

```json
{
  "window":  {"from": "2026-12-31T16:00:00Z", "to": "2027-01-01T07:30:00Z"},
  "stats":   {"critical": 0, "important": 0, "normal": 0, "background": 0, "total": 0},
  "vitals":  {"spo2": {"min": null, "avg": null, "max": null},
              "heartRate": {"min": null, "avg": null, "max": null},
              "hrv": {"min": null, "avg": null, "max": null}},
  "sessions": [{"sessionId": "...", "startedAt": "...", "endedAt": null, "readings": 0}],
  "readings": [{"seq": 0, "sessionId": "...", "ts": "...", "publishedAt": null,
                "tier": "Normal", "spo2": 0.0, "heartRate": 0.0, "hrv": 0.0,
                "motion": 0.0}],
  "truncated": false,
  "totalReadings": 0
}
```

- Values shown are placeholders only; the echoed `window` must be UTC ISO-8601
  instants, `ts`/`startedAt`/`endedAt` UTC ISO strings, `publishedAt` epoch-ms
  or `null` (same conventions as `latest_patient_session`,
  `api/db.py:1499-1512`).
- `stats`/`vitals` cover all measured rows in the window; `readings` is the
  `ts ASC, seq ASC` capped list (`DAY_READINGS_LIMIT = 2000`); `truncated`
  and `totalReadings` describe the untruncated set.

## App state and flow

1. On mount / focus / app-active, the patient provider computes device-local
   midnight → now and calls `GET /readings/day` through `apiAuth`.
2. The result becomes `daySummary` in context and is rendered by the patient
   screens (day counts, day vitals, day window).
3. While connected, a ~10 s interval refetches. Each fetch replaces counters
   wholesale with server truth.
4. Incoming own-patient, seq-bearing MQTT readings (received after the in-flight
   fetch was issued) increment local day counters so the UI moves immediately;
   stats-only background messages (no `seq`) never increment day totals.
5. A local-date change on a message resets day state to `INITIAL_DAY_SUMMARY`
   and refetches (`app/context/SleepContext.js:582-588`); a refresh whose day
   window has rolled over points the date-key ref at the new day and replaces
   the summary with the new day's window on success, keeping the last summary
   on failure (`:324-345`).
6. Live MQTT cards (`currentData`, `spo2History`), the latest-session restore
   (`refreshLatestReading`), and all session-scoped delivery accounting
   (`recordDelivery`, `networkStats*`) are unchanged.

## Report — "Sleep report"

Rebuilt builder (single source for patient "Sleep report" and doctor "Live
session" copy) renders, in order:

1. Day window (`window.from` → `window.to`) and generation time;
2. Sessions that contributed (id, start/end, reading count);
3. Measured-reading tier totals + distribution (using `TIER_LONG_LABELS`);
4. SpO2 / HR / HRV min / avg / max from `vitals`;
5. QoS topic mapping table scaled to the day's measured counts (raw topic
   strings retained, as in `exportSessionReport.js:247-250`);
6. Full measured-reading table from `readings`, with a truncation note when
   `truncated` is true (`totalReadings` in the heading);
7. A sleep-only statement: periodic statistics messages are excluded because
   they are not persisted (`ingest/worker.py:209`), plus `DISCLAIMER.footer`.

No "include periodic statistics" toggle. The AI "Sleep pattern report
(nightly)" sheet row and builder are unchanged.

## Explicitly out of scope

- **Doctor day view.** Session-scoped only for now; a day-scoped doctor view
  needs a doctor-authorised per-patient summary endpoint (follow-up).
- **"Include everything" report variant.** Cannot be built from the day store.
- **External wearables / vendor APIs**, physical ESP32 or firmware (scope
  gate); the sensor remains `data/generate_data.py` + `publisher/publisher.py`.
- **Locked decisions.** No change to `publisher/tier_rules.py`,
  `benchmark/README.md`, or `mosquitto/mosquitto.conf`; no schema change.

## Likely files touched

`api/main.py`, `api/db.py`, `tests/test_api_readings.py`,
`app/context/SleepContext.js`, `app/auth/apiAuth.js`,
`app/screens/HomeScreen.js`, `app/screens/ReportScreen.js`,
`app/services/exportSessionReport.js`, `app/config/displayText.js`,
`docs/AUTH_API.md`, `docs/DATA_MODEL.md`, `docs/ARCHITECTURE.md`,
`docs/DEVICE_TESTING.md` (new manual checklist rows; no app test runner).
Doctor `PatientDetailScreen.js` touched only to call the rebuilt builder.

## Open questions

Resolved in the implementation: (1) the ~10 s day refresh polls whenever the
patient app is `active` (`AppState.currentState === 'active'`, not broker
state) — the day view is API-backed; (2) naive bounds → 422, `from >= to` →
422, span > 48 h → 422 (`api/main.py:635-646`); (3) `sessions` ordered
`started_at ASC, session_id ASC` (`api/db.py:1647`).

1. Should the ~10 s day refresh keep polling when the MQTT broker is
   disconnected but the API is reachable (i.e. is "connected" broker-state or
   app-active)? Recommended: poll whenever the patient app is active — the
   day view is API-backed, not MQTT-backed.
2. Server-side validation of `from` / `to`: reject `from >= to` (422) and cap
   the window span (e.g. > 24 h rejected) or accept arbitrary ranges?
   Recommended: reject `from >= to` and cap at a sane maximum so a malformed
   client cannot force an unbounded scan.
3. Ordering of `sessions` in the response (chronological `startedAt ASC` vs
   newest-first). Either is fine for the report; pick one in the plan.
