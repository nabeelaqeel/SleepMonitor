# Day-scoped patient view + day Sleep report — Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Add a patient-only `GET /readings/day` endpoint and wire a live, day-scoped view and one day-scoped "Sleep report" PDF into the patient app, keeping the doctor report session-scoped on the same builder.

**Architecture:** The API computes day stats/vitals/sessions/readings from persisted `readings` (patient-scoped, day window, capped list). The app keeps its existing MQTT live cards and session-scoped delivery accounting, adds a `daySummary` context value fetched via `apiAuth` (mount/focus/app-active + 10 s while active) with local increments for post-fetch live readings, and renders a day report from that snapshot.

**Tech Stack:** Python 3.12 / FastAPI / psycopg2 / Postgres (`api/`), pytest in `tests/`, React Native + Expo plain JS (`app/`, no test runner), PDF via `expo-print` (`app/services/exportSessionReport.js`).

**Spec:** `docs/design/day-scope-and-sleep-report.md`

## Global Constraints

- Python 3.12 via `.venv-dev/bin/python`.
- API tests live in `tests/` and run with `.venv-dev/bin/python -m pytest`; DB-backed tests use the shared `pg` fixture (`tests/conftest.py`) and self-skip without local Postgres.
- `ruff check api ingest publisher garmin` must be clean.
- All user-facing app wording lives in `app/config/displayText.js`; never inline user-facing strings in screens.
- Read-only / locked — no change to `publisher/tier_rules.py`, `benchmark/README.md`, `mosquitto/mosquitto.conf`, `postgres/init/01_schema.sql`, or `ingest/`.
- No new npm or pip dependency.
- The app has no test runner: app verification is the babel parse check plus manual rows in `docs/DEVICE_TESTING.md`.
- Run `graphify update .` after code changes.
- Minimal comments — only the "why".
- Branch: `feature/day-scope-and-sleep-report` off `staging` (no worktree needed).

## Review Focus

- Empty day / zero rows: no `Math.min(...[])`, no `NaN` rendered — Task 1 `test_day_empty_window`, Task 4 builder 0-row path, DEVICE_TESTING §C row.
- Null vitals values in responses — Task 1 `test_day_empty_window` asserts `min/avg/max == None` for all three metrics; Task 3 renders `—`.
- Out-of-window and other-patient rows never counted — Task 1 isolation test.
- Day crossing 2,000 readings: truncation note, stats still complete — Task 1 monkeypatch test; Task 4 truncation note; DEVICE_TESTING row.
- Refetch boundary double-count — Task 2 `applyLiveReading` gate (`receivedAt >= issuedAt`); DEVICE_TESTING row (live increments, then refresh replaces wholesale).
- Local-midnight rollover with app left open — Task 2 `dayDateKeyRef` mismatch resets state and calls `refreshDaySummary()`; DEVICE_TESTING row.
- Device timezone ≠ UTC — Task 2 `localDayWindow` uses local date getters, not UTC; DEVICE_TESTING row.
- API unreachable or 401 while live MQTT continues: day view keeps last known values, no crash — Task 2 refresh catch; DEVICE_TESTING row.
- Doctor live-session report with no readings yet — Task 4 `sessions: []`, 0-row builder path; DEVICE_TESTING row.

---

### Task 1: `GET /readings/day` (backend)

**Files:**
- Modify: `api/db.py` — add `DAY_READINGS_LIMIT`, `DAY_WINDOW_MAX_SPAN`, `patient_day_summary` (place after `latest_patient_session`, `api/db.py:1499-1594`; `timedelta` is already imported at `api/db.py:24`; reuse `_utc_iso` `api/db.py:1450-1452`, `_epoch_ms` `:1455-1460`, `_plain_float` `:1463-1465`).
- Modify: `api/main.py` — route beside `GET /readings/latest` (`api/main.py:600-614`); `Query` is NOT currently imported — extend `from fastapi import Depends, FastAPI, Header, HTTPException` (`:63`) with `Query`; extend `from datetime import date` (`:58`) with `datetime`; add `DAY_WINDOW_MAX_SPAN, patient_day_summary` to the `from api.db import (...)` block (`:69-97`).
- Test: `tests/test_api_readings.py` (append; reuse `register_and_login`, `admin_token`, `add_session`, `add_reading`, `_auth` already defined there).

**Interfaces:**
- Produces (`api/db.py`):
  - `DAY_READINGS_LIMIT = 2000` (module constant, read inside `patient_day_summary` at call time — no default arg — so `monkeypatch.setattr("api.db.DAY_READINGS_LIMIT", 2)` changes the query limit).
  - `DAY_WINDOW_MAX_SPAN = timedelta(hours=48)`.
  - `def patient_day_summary(patient_id: str, start: datetime, end: datetime) -> dict` returning exactly:
    `{"window": {"from": str, "to": str}, "stats": {"critical": int, "important": int, "normal": int, "background": int, "total": int}, "vitals": {"spo2": {"min": float|None, "avg": float|None, "max": float|None}, "heartRate": {...}, "hrv": {...}}, "sessions": [{"sessionId": str, "startedAt": str, "endedAt": str|None, "readings": int}], "readings": [{"seq": int, "sessionId": str, "ts": str, "publishedAt": int|None, "tier": str|None, "spo2": float|None, "heartRate": float|None, "hrv": float|None, "motion": float|None}], "truncated": bool, "totalReadings": int}`.
- Produces (`api/main.py`): `@app.get("/readings/day") def readings_day(authorization: str = Header(default=""), from_: datetime = Query(..., alias="from"), to: datetime = Query(..., alias="to"))`.
- Consumes: existing `require_bearer` (`api/main.py:244`), `_utc_iso`/`_epoch_ms`/`_plain_float`.

- [ ] **Step 1: Write the failing tests.** Add `get_day(headers, from_iso, to_iso)` calling `client.get("/readings/day", params={"from": from_iso, "to": to_iso}, headers=headers)` and:
  - `test_day_requires_bearer_and_forbids_other_roles`: valid window params `from=2026-12-31T16:00:00Z`, `to=2027-01-01T15:00:00Z`; `{}` and `Bearer not-a-jwt` → 401; doctor and admin (`_auth(admin_token(pg))`) → 403 with `"patients" in detail.lower()`.
  - `test_day_empty_window`: fresh patient → 200; assert `set(body) == {"window","stats","vitals","sessions","readings","truncated","totalReadings"}`; `datetime.fromisoformat(body["window"]["from"]) == datetime(2026,12,31,16,0,tzinfo=UTC)` and `.utcoffset() == timedelta(0)` (same for `to`); `body["stats"] == {"critical":0,"important":0,"normal":0,"background":0,"total":0}`; every metric in `vitals` equals `{"min": None, "avg": None, "max": None}`; `sessions == []`, `readings == []`, `truncated is False`, `totalReadings == 0`.
  - `test_day_window_counts_vitals_sessions_order_and_isolation`: patient A, window `2026-12-31T16:00:00Z` → `2027-01-01T15:00:00Z`; session 1 starts 17:00, session 2 starts 20:00. Insert: A-s1 rows at 17:00:01 (Normal, spo2 97.5, hr 63, hrv 42), 17:00:02 (Important, spo2 90.0, hr 110, hrv 30), A-s2 rows at 20:00:01 (Background, spo2 98.0, hr 60, hrv 45), 20:00:02 (Critical, spo2 84.0, hr 127, hrv 23); one row before `from` (15:59:59), one at exactly `to` (excluded by `< to`); patient B row inside window (Critical). Assert: `stats == {"critical":1,"important":1,"normal":1,"background":1,"total":4}`; `vitals["spo2"] == {"min": 84.0, "avg": 92.4, "max": 98.0}` (369.5/4 = 92.375 → 92.4), `vitals["heartRate"] == {"min": 60.0, "avg": 90.0, "max": 127.0}` (360/4 = 90.0), `vitals["hrv"] == {"min": 23.0, "avg": 35.0, "max": 45.0}` (140/4 = 35.0) — no average sits on a `.x5` rounding boundary; `sessions` == two entries ordered `startedAt ASC` (s1 then s2), counts 2 and 2; `readings` ordered by `ts ASC, seq ASC`, each row key set exactly `{"seq","sessionId","ts","publishedAt","tier","spo2","heartRate","hrv","motion"}`, no out-of-window or patient-B seq present; `truncated is False`, `totalReadings == 4`.
  - `test_day_truncation_keeps_full_stats`: patient with 3 in-window rows; `monkeypatch.setattr("api.db.DAY_READINGS_LIMIT", 2)`; assert `len(readings) == 2` (the two earliest), `truncated is True`, `totalReadings == 3`, `stats["total"] == 3` (and per-tier counts still cover all 3).
  - `test_day_window_validation_422`: `from == to`; `from > to`; span `48h + 1s`; naive `from=2026-12-31T16:00:00` → each 422.
- [ ] **Step 2: Run tests and see them fail.** `.venv-dev/bin/python -m pytest tests/test_api_readings.py -q` — new tests fail with 404/route absent.
- [ ] **Step 3: Implement `patient_day_summary`.** In `api/db.py`, one connection/cursor; every query scopes BOTH tables to the caller (`r.patient_id = %s::uuid` on `readings r` AND `JOIN sessions s ON s.session_id = r.session_id AND s.patient_id = %s::uuid`, mirroring `latest_patient_session`) plus the window `r.ts >= %s AND r.ts < %s`:
  - stats+vitals in one `SELECT COUNT(*) FILTER (WHERE r.tier = 'Critical'), ... ('Important'), ... ('Normal'), ... ('Background'), MIN(r.spo2), AVG(r.spo2), MAX(r.spo2), MIN(r.heart_rate), AVG(r.heart_rate), MAX(r.heart_rate), MIN(r.hrv), AVG(r.hrv), MAX(r.hrv) FROM readings r JOIN sessions s ON s.session_id = r.session_id AND s.patient_id = %s::uuid WHERE r.patient_id = %s::uuid AND r.ts >= %s AND r.ts < %s`, params `(patient_id, patient_id, start, end)`. `avg` = `round(float(v), 1)` when not None else None; `min`/`max` via `_plain_float`; `total` = sum of the four counts. Counts/vitals are identical to an unscoped `readings` filter for well-formed data (every reading's session belongs to the same patient).
  - sessions: `SELECT r.session_id::text, s.started_at, s.ended_at, COUNT(*) FROM readings r JOIN sessions s ON s.session_id = r.session_id AND s.patient_id = %s::uuid WHERE r.patient_id = %s::uuid AND r.ts >= %s AND r.ts < %s GROUP BY r.session_id, s.started_at, s.ended_at ORDER BY s.started_at ASC, s.session_id ASC`, params `(patient_id, patient_id, start, end)` → `startedAt`/`endedAt` via `_utc_iso`.
  - readings: `SELECT r.seq, r.session_id::text, r.ts, r.published_at, r.tier, r.spo2, r.heart_rate, r.hrv, r.motion FROM readings r JOIN sessions s ON s.session_id = r.session_id AND s.patient_id = %s::uuid WHERE r.patient_id = %s::uuid AND r.ts >= %s AND r.ts < %s ORDER BY r.ts ASC, r.seq ASC LIMIT %s`, params `(patient_id, patient_id, start, end, limit)` with `limit` read from the module constant at call time. Keep the contract row keys only (do NOT call `_reading_entry` — it adds `topic`/`reason` and takes no `sessionId`); use `_utc_iso`, `_epoch_ms`, `_plain_float`.
  - `totalReadings` from the stats `COUNT`; `truncated = totalReadings > len(readings)`; `window` = `{"from": _utc_iso(start), "to": _utc_iso(end)}` (returns `+00:00` UTC ISO, matching the existing tests' `utcoffset() == timedelta(0)` convention).
- [ ] **Step 4: Implement the route.** Handler body order: `claims = require_bearer(authorization)` → role != `"patient"` → `HTTPException(403, "Only patients view their day readings")` → naive check (`tzinfo is None or tzinfo.utcoffset(value) is None` for either bound) → `HTTPException(422, "from and to must be timezone-aware ISO-8601")` → `q_from, q_to = from_.astimezone(UTC), to.astimezone(UTC)` → `q_from >= q_to` → `HTTPException(422, "from must be earlier than to")` → `q_to - q_from > DAY_WINDOW_MAX_SPAN` → `HTTPException(422, "window must be 48 hours or less")` → `return patient_day_summary(str(claims["sub"]), q_from, q_to)`. FastAPI parses `from`/`to` as datetimes before the handler runs, so malformed values are 422 automatically.
- [ ] **Step 5: Run tests and see them pass.** `.venv-dev/bin/python -m pytest tests/test_api_readings.py -q`; then `ruff check api`.
- [ ] **Step 6: Commit.** `git add api/db.py api/main.py tests/test_api_readings.py && git commit -m "feat(api): add patient-scoped GET /readings/day day summary"`.

**Verification:** `.venv-dev/bin/python -m pytest tests/test_api_readings.py -q && ruff check api`

---

### Task 2: app API client + day state

**Files:**
- Modify: `app/auth/apiAuth.js` — add `fetchDaySummary` beside `fetchLatestReadings` (`apiAuth.js:418-421`); `authedFetch` (`:351`) takes a full path string, so query params go in the path.
- Create: `app/context/daySummary.js` — pure helpers, no React/RN imports.
- Modify: `app/context/SleepContext.js` — constants near `:13-18`, state/handlers in `SleepProvider`, `handleMessage` measured-reading branch (`:462-548`), provider value (`:743-764`).

**Interfaces:**
- Produces (`app/auth/apiAuth.js`): `export async function fetchDaySummary(fromIso, toIso)` → `authedFetch(\`/readings/day?from=${encodeURIComponent(fromIso)}&to=${encodeURIComponent(toIso)}\`, { fallback: 'Could not load day summary' })`.
- Produces (`app/context/daySummary.js`):
  - `export const DAY_READINGS_LIMIT = 2000;` (single definition, enforced by `applyLiveReading`).
  - `export const INITIAL_DAY_SUMMARY = { dateKey: null, window: { from: null, to: null }, stats: { critical: 0, important: 0, normal: 0, background: 0, total: 0 }, vitals: { spo2: { min: null, avg: null, max: null }, heartRate: { min: null, avg: null, max: null }, hrv: { min: null, avg: null, max: null } }, sessions: [], readings: [], truncated: false, totalReadings: 0, lastSyncedAt: null };`
  - `export function localDayWindow(now)` → `{ dateKey, fromIso, toIso }`: build local midnight with `new Date(d.getFullYear(), d.getMonth(), d.getDate())`; `dateKey` = `` `${yyyy}-${mm}-${dd}` `` from local `getFullYear/getMonth()+1/getDate()` (zero-padded) — never `toISOString().slice(0,10)` (UTC date); `fromIso = midnight.toISOString()`, `toIso = new Date(now).toISOString()`.
  - `export function mergeDaySnapshot(prev, response, dateKey, now)` → returns `{ dateKey, window, stats, vitals, sessions, readings, truncated, totalReadings, lastSyncedAt: now }` replacing server fields wholesale (safe defaults mirroring `INITIAL_DAY_SUMMARY` when a field is missing); ignores `prev` counters.
  - `export function applyLiveReading(summary, reading, receivedAt)` → pure; returns `summary` unchanged when `reading.seq === undefined || reading.seq === null` (stats-only background never counts). Otherwise increments `stats[tierKey]` (tier lowercased, must be one of `critical|important|normal|background`) and `stats.total`. Vitals per metric (`spo2`, `heartRate`, `hrv`): let `n = summary.stats.total` before the increment; `min = prev.min === null ? v : Math.min(prev.min, v)`, `max` likewise, `avg = prev.avg === null || n === 0 ? round1(v) : round1((prev.avg * n + v) / (n + 1))` with `round1 = x => Math.round(x * 10) / 10`; null metric value leaves that metric unchanged. Row appended only while `summary.readings.length < DAY_READINGS_LIMIT`: `{ seq: reading.seq, sessionId: reading.sessionId ?? null, ts: new Date(reading.publishedAt ?? receivedAt).toISOString(), publishedAt: reading.publishedAt ?? null, tier: reading.tier, spo2: reading.spo2, heartRate: reading.heartRate, hrv: reading.hrv, motion: reading.motion ?? 0 }`; `totalReadings = summary.totalReadings + 1`; `truncated = Boolean(summary.truncated) || totalReadings > readings.length`.
- Produces (`app/context/SleepContext.js`): `const DAY_REFRESH_MS = 10000;`; refs `dayInFlightRef = useRef(false)`, `dayIssuedAtRef = useRef(0)`, `dayDateKeyRef = useRef(null)`; provider value gains `daySummary` (patient role: state; other roles: `INITIAL_DAY_SUMMARY`) and `refreshDaySummary`. Existing `sessionStats`, `sleepTimeline`, `networkStats`, `networkStatsBySession`, `recordDelivery` (`:327-407`) unchanged.

- [ ] **Step 1: Baseline parse check (no app test runner).** From repo root:
  `node -e "const p=require('./app/node_modules/@babel/parser');const fs=require('fs');for(const f of process.argv.slice(1)){p.parse(fs.readFileSync(f,'utf8'),{sourceType:'module',plugins:['jsx']});console.log('ok',f)}" app/auth/apiAuth.js app/context/SleepContext.js`
  must print `ok` for both before edits.
- [ ] **Step 2: Add `fetchDaySummary`** (`apiAuth.js`, after `fetchLatestReadings`). Run the parse check on `app/auth/apiAuth.js`.
- [ ] **Step 3: Create `app/context/daySummary.js`** with the three helpers and two constants above.
- [ ] **Step 4: Wire `SleepContext.js`.** Add `import { AppState } from 'react-native';`, `fetchDaySummary` to the `../auth/apiAuth` import (`:3`), and `import { INITIAL_DAY_SUMMARY, applyLiveReading, localDayWindow, mergeDaySnapshot } from './daySummary';` (`DAY_READINGS_LIMIT` stays defined in `daySummary.js`, which is the file that enforces the cap). In `SleepProvider`: `const [daySummary, setDaySummary] = useState(INITIAL_DAY_SUMMARY);` plus `dayInFlightRef = useRef(false)`, `dayIssuedAtRef = useRef(0)`, `dayDateKeyRef = useRef(null)`. `refreshDaySummary = useCallback(async () => ...)`: no-op unless `roleRef.current === 'patient' && patientIdRef.current`; skip when `dayInFlightRef.current`; `now = Date.now()`, `{ dateKey, fromIso, toIso } = localDayWindow(now)`, set `dayDateKeyRef.current = dateKey` and `dayIssuedAtRef.current = now` before awaiting; on success `setDaySummary(prev => mergeDaySnapshot(prev, body, dateKey, now))` (guarded by role/patient re-check); `catch {}` keeps the last known summary; `finally` clears the in-flight flag. New `useEffect` (patient only, reset on `patientId`/role change: set `dayDateKeyRef.current = null`, `dayIssuedAtRef.current = 0`, `setDaySummary(INITIAL_DAY_SUMMARY)`): call `refreshDaySummary()`, subscribe `AppState.addEventListener('change', s => { if (s === 'active') refreshDaySummary(); })`, and `setInterval(() => { if (AppState.currentState === 'active') refreshDaySummary(); }, DAY_REFRESH_MS)`; cleanup removes the listener and clears the interval. Inside `handleMessage`, in the `isOwnPatient && !isStatsOnly` branch (own-patient measured readings only): `const key = localDayWindow(receivedAt).dateKey;` — if `dayDateKeyRef.current && key !== dayDateKeyRef.current` (rollover; a ref, because state updaters run later and cannot signal synchronously), set `dayDateKeyRef.current = key`, call `setDaySummary(INITIAL_DAY_SUMMARY)` and `refreshDaySummary()`, then return without applying the increment to the stale day's counters; otherwise, when `receivedAt >= dayIssuedAtRef.current` (double-count rule: only messages received after the in-flight fetch was issued), `setDaySummary(prev => applyLiveReading(prev, data, receivedAt))`. Expose `daySummary: activeRole === 'patient' ? daySummary : INITIAL_DAY_SUMMARY` and `refreshDaySummary` in the provider value (`:743-764`).
- [ ] **Step 5: Parse check.** Run the Step 1 command including `app/context/daySummary.js`.
- [ ] **Step 6: Commit.** `git add app/auth/apiAuth.js app/context/daySummary.js app/context/SleepContext.js && git commit -m "feat(app): add API-backed day summary state and live increments"`.

**Verification:**
`node -e "const p=require('./app/node_modules/@babel/parser');const fs=require('fs');for(const f of process.argv.slice(1)){p.parse(fs.readFileSync(f,'utf8'),{sourceType:'module',plugins:['jsx']});console.log('ok',f)}" app/auth/apiAuth.js app/context/daySummary.js app/context/SleepContext.js`

---

### Task 3: wording + Home day strip

**Files:**
- Modify: `app/config/displayText.js` — add `DAY_TEXT` (after `TOPIC_EVENT_LABELS`/near `DISCLAIMER`).
- Modify: `app/screens/HomeScreen.js` — `useSleep()` destructure (`:37-39`), `useFocusEffect` (`:41-45`), new block between the connection badge (`:85-…`) and the current-readings grid.

**Interfaces:**
- Produces (`app/config/displayText.js`): `export const DAY_TEXT = { title: 'Today', empty: 'No readings yet today', readingsUnit: 'readings', spo2Label: 'SpO2', hrLabel: 'Heart rate', hrvLabel: 'HRV', rangeSeparator: ' / ', emptyValue: '—' };` Per-tier day labels reuse existing `tierShortLabel` / `TIER_SHORT_LABELS` (never duplicate label strings).
- Consumes: `daySummary` and `refreshDaySummary` from Task 2.

- [ ] **Step 1: Baseline parse check** on `app/config/displayText.js` and `app/screens/HomeScreen.js` (Task 2 verification command, those two files).
- [ ] **Step 2: Add `DAY_TEXT`** to `displayText.js`.
- [ ] **Step 3: Update `HomeScreen.js`.** Destructure `daySummary, refreshDaySummary`; call both `refreshLatestReading()` and `refreshDaySummary()` inside the existing `useFocusEffect` callback (add `refreshDaySummary` to deps). Render a "Today" section between the connection badge and the current-readings grid: section title `DAY_TEXT.title`; tier counts from `daySummary.stats` labelled via `tierShortLabel` plus `${daySummary.stats.total} ${DAY_TEXT.readingsUnit}`; vitals rows from `daySummary.vitals` as `min / avg / max` using `DAY_TEXT.rangeSeparator` and `DAY_TEXT.emptyValue` for nulls; when `daySummary.stats.total === 0` render `DAY_TEXT.empty` and `DAY_TEXT.emptyValue` for vitals in the existing `NO_DATA_COLOR` (never `0` styled as real data).
- [ ] **Step 4: Parse check** on `app/config/displayText.js` and `app/screens/HomeScreen.js`.
- [ ] **Step 5: Commit.** `git add app/config/displayText.js app/screens/HomeScreen.js && git commit -m "feat(app): show Today day strip on Home with day wording"`.

**Verification:**
`node -e "const p=require('./app/node_modules/@babel/parser');const fs=require('fs');for(const f of process.argv.slice(1)){p.parse(fs.readFileSync(f,'utf8'),{sourceType:'module',plugins:['jsx']});console.log('ok',f)}" app/config/displayText.js app/screens/HomeScreen.js`

---

### Task 4: Sleep report builder + day-scoped Report screen + doctor caller

**Files:**
- Modify (replace contents): `app/services/exportSessionReport.js` — replace `buildSessionReportPdf`/`exportSessionReport`/`shareSessionReport`.
- Modify: `app/config/displayText.js` — add `SLEEP_REPORT_TEXT`; update `EXPORT_SHEET_TEXT.session` values (`:157-161`, keep the key names `session`/`pattern`).
- Modify: `app/screens/ReportScreen.js` (`:9,16,22-59,89-148,156-282`).
- Modify: `app/screens/doctor/PatientDetailScreen.js` (`:10,188-200`).

**Interfaces:**
- Produces (`app/services/exportSessionReport.js`):
  - `export async function buildSleepReportPdf({ scopeLabel, windowLabel, stats, vitals, sessions, readings, truncated, totalReadings, currentData, patientName, patientId })` → `{ uri, name: pdfBaseName('SleepReport') }`.
  - `export async function exportSleepReport(args)` → builds then shares (`Sharing.shareAsync`, same options as today).
  - When `vitals` is undefined (doctor path) the builder computes `{ min, avg, max }` per metric from `readings` (finite values only; avg rounded to 1 decimal; 0 rows → all `null`). Row display time: `row.time ?? formatTime(row.ts)` where `formatTime` accepts an ISO string or epoch-ms number; tier cell uses `TIER_LONG_LABELS[row.tier] || row.tier`; handles `readings: []` without `Math.min(...[])` or `NaN` percentages (`total = stats.total || 1`).
- Produces (`app/config/displayText.js`): `export const SLEEP_REPORT_TEXT = { title: 'Sleep Report', emptyReadings: 'No measured readings in this window.', sleepOnlyNote: 'Sleep (measured) data only — periodic statistics messages are excluded because they are not stored.', truncationNote: (shown, total) => \`Showing the first ${shown} of ${total} measured readings.\`, sessionsHeading: 'Sessions contributing', readingsHeading: 'Measured readings', qosHeading: 'QoS transmission summary' };` and `EXPORT_SHEET_TEXT.session = { title: 'Sleep report', subtitle: 'Today’s measured sleep data — tier counts, vitals, sessions and every stored reading', unavailable: 'No day data yet' }`.
- Consumes: `daySummary`/`refreshDaySummary` (Task 2); `liveState.sessionStats`/`liveState.sleepTimeline` (`PatientDetailScreen.js:105-109`); existing `EMPTY_SESSION_STATS`/`EMPTY_CURRENT_DATA` (`:36-53`).

- [ ] **Step 1: Baseline parse check** on all four files.
- [ ] **Step 2: Wording.** Add `SLEEP_REPORT_TEXT`; update `EXPORT_SHEET_TEXT.session` values (keys unchanged so `ReportExportSheet.js:3` keeps working).
- [ ] **Step 3: Rebuild `exportSessionReport.js`.** HTML sections in order: `<h1>${SLEEP_REPORT_TEXT.title}</h1>`; subtitle ``Generated: ${now} · ${scopeLabel}${windowLabel ? ` · ${windowLabel}` : ''} · ${effectiveTotal} total readings${patientLine}`` (reuse the existing `patientLine`/`topicPatient` logic); summary cards: 4 tier cards from `stats` using `TIER_LONG_LABELS` (Critical / Moderate / Low Priority / Background), SpO2 and Heart Rate min/avg/max cards (`--` when null), HRV min/avg/max card, and the existing Current Tier card from `currentData` (`TIER_LONG_LABELS[currentData.tier] || currentData.tier`); tier distribution bars; sessions table when `sessions.length > 0`; QoS table (same 4 topic rows as `exportSessionReport.js:139-142`, Message column = `stats` tier counts) followed by `SLEEP_REPORT_TEXT.sleepOnlyNote`; readings table when `readings.length > 0` (heading `SLEEP_REPORT_TEXT.readingsHeading`, columns Time/SpO2/Heart Rate/HRV/Tier) with `${SLEEP_REPORT_TEXT.truncationNote(readings.length, totalReadings)}` when `truncated`, else `${SLEEP_REPORT_TEXT.emptyReadings}`; footer `DISCLAIMER.footer`. PDF name `pdfBaseName('SleepReport')`.
- [ ] **Step 4: `ReportScreen.js`.** Change the import line `import { buildSessionReportPdf, exportSessionReport } from '../services/exportSessionReport';` (`:9`) to `import { buildSleepReportPdf, exportSleepReport } from '../services/exportSessionReport';`. Destructure `daySummary, refreshDaySummary` from `useSleep()` and call `refreshDaySummary()` once on mount/focus via `useFocusEffect` (mirror `HomeScreen.js:41-45`, `sleepTimeline` no longer destructured). On-screen tier counts/total from `daySummary.stats`; screen title uses `EXPORT_SHEET_TEXT.session.title` (`'Sleep report'`, distinct from the PDF's `SLEEP_REPORT_TEXT.title`), subtitle `` `Today · ${daySummary.stats.total} readings` ``; keep the Current SpO2 / Current HR / Current tier cards from `currentData` (`noData` rule at `:22`); charts fed by `daySummary.readings` downsampled to ≤180 entries via a local `downsample(rows, max = 180)` taking every `Math.ceil(rows.length / max)`-th row (server rows already carry `spo2`/`heartRate`); HR min/avg/max from `daySummary.vitals.heartRate`; export row 1 args: `{ scopeLabel: 'Today', windowLabel: local HH:MM → HH:MM from daySummary.window.from/to, stats: daySummary.stats, vitals: daySummary.vitals, sessions: daySummary.sessions, readings: daySummary.readings, truncated: daySummary.truncated, totalReadings: daySummary.totalReadings, currentData (noData placeholder rule kept), patientId }`; `handleShareSession` → `exportSleepReport(dayArgs)`, `handleSaveSession` → `buildSleepReportPdf(dayArgs)`. Pattern row (`exportPatternReport`/`buildPatternReportPdf`) unchanged.
- [ ] **Step 5: `PatientDetailScreen.js`.** Change the import line `import { buildSessionReportPdf, exportSessionReport } from '../../services/exportSessionReport';` (`:10`) to `import { buildSleepReportPdf, exportSleepReport } from '../../services/exportSessionReport';`. `sessionArgs` (`:188-200`) becomes `{ scopeLabel: 'Live session', windowLabel: '', stats: liveState?.sessionStats || EMPTY_SESSION_STATS, sessions: [], readings: liveState?.sleepTimeline || [], truncated: false, totalReadings: (liveState?.sessionStats?.total ?? 0), currentData: liveState?.currentData || EMPTY_CURRENT_DATA, patientName: patient.name, patientId: reportPatientId }` — `patient.name` and `reportPatientId` (`patient.id || patient.patientId || null`, defined at `:134`) are the existing values at `:192-193` and are passed unchanged (no `vitals` — builder derives from readings); handlers call `exportSleepReport(sessionArgs)` and `buildSleepReportPdf(sessionArgs)`.
- [ ] **Step 6: Parse check** on all four files.
- [ ] **Step 7: Commit.** `git add app/services/exportSessionReport.js app/config/displayText.js app/screens/ReportScreen.js app/screens/doctor/PatientDetailScreen.js && git commit -m "feat(app): day-scoped Sleep report PDF, Report screen and doctor live-session caller"`.

**Verification:**
`node -e "const p=require('./app/node_modules/@babel/parser');const fs=require('fs');for(const f of process.argv.slice(1)){p.parse(fs.readFileSync(f,'utf8'),{sourceType:'module',plugins:['jsx']});console.log('ok',f)}" app/services/exportSessionReport.js app/config/displayText.js app/screens/ReportScreen.js app/screens/doctor/PatientDetailScreen.js`

---

### Task 5: docs (delegate to `fyp-doc-reviewer`)

**Files:**
- Modify: `docs/AUTH_API.md` — endpoint table row for `GET /readings/day` (patient) beside `:113`; request params (`from`/`to` UTC ISO, tz-aware, `from < to`, ≤ 48 h, 422 otherwise), response contract, 401/403.
- Modify: `docs/ARCHITECTURE.md` — patient app day-scope flow (API-backed `daySummary`, 10 s refresh while active, live increments after issued-at, midnight reset; session-scoped QoS accounting unchanged).
- Modify: `docs/DATA_MODEL.md` — `readings` is the day-scope source of truth; seq-less periodic statistics are never stored (`ingest/worker.py:209`).
- Modify: `docs/DEVICE_TESTING.md` — new §C rows: day counts update live; survive a publisher restart; stay after publisher stop; reset at midnight; report PDF lists every measured reading + truncation note; doctor "Live session" report still exports; day strip shows `—` when empty; API unreachable keeps last day values.
- Modify: `docs/design/day-scope-and-sleep-report.md` — flip Status to implemented, add an evidence table (files, tests, checklist rows, full sweep counts).

**Interfaces:** Consumes the names/paths above; produces updated docs only.

- [ ] **Step 1: Edit the five docs** with the facts above (use the implemented file:line as found in the tree, not the plan's anchors where they moved).
- [ ] **Step 2: Run `graphify update .`** and list the touched docs.
- [ ] **Step 3: Commit.** `git add docs/ && git commit -m "docs: document GET /readings/day and the day-scoped Sleep report"`.

**Verification:** `graphify update . && git status --porcelain docs/`

---

### Task 6: QA gate (delegate to `qa-tester`)

**Files:** none (verification only).

**Interfaces:** Consumes Tasks 1–5.

- [ ] **Step 1: Full Python sweep.** `.venv-dev/bin/python -m pytest tests/ benchmark/tests/ ai/tests/ -q` — all pass (DB tests require local Postgres; record skipped count if Postgres is down and re-run with it up).
- [ ] **Step 2: Lint.** `ruff check api ingest publisher garmin` — clean.
- [ ] **Step 3: App parse check over every modified `app/` file:**
  `node -e "const p=require('./app/node_modules/@babel/parser');const fs=require('fs');for(const f of process.argv.slice(1)){p.parse(fs.readFileSync(f,'utf8'),{sourceType:'module',plugins:['jsx']});console.log('ok',f)}" app/auth/apiAuth.js app/context/daySummary.js app/context/SleepContext.js app/config/displayText.js app/screens/HomeScreen.js app/screens/ReportScreen.js app/screens/doctor/PatientDetailScreen.js app/services/exportSessionReport.js`
- [ ] **Step 4: Compose config sanity.** `docker compose -f docker-compose.aws.yml --env-file .env.development config --quiet`.
- [ ] **Step 5: Locked-file check.** `git diff --name-only staging...HEAD` must NOT list `publisher/tier_rules.py`, `benchmark/README.md`, `mosquitto/mosquitto.conf`, `postgres/init/01_schema.sql`, or anything under `ingest/`.
- [ ] **Step 6: Run `graphify update .`** and report the sweep totals, lint result, parse result, and locked-file check to the lead.

**Verification:** all five commands above exit 0 and the locked-file list is empty.
