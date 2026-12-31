# Stage 0 spike measurements — Venu 3 (filled 2026-12-31)

Filled from the archived device logs (`connectiq/spike/logs/`, local only,
gitignored) and run photos. The redacted summary is recorded in
`docs/design/ciq-venu3-live-source.md` ("Stage 0 results (2026-12-31) — GO").
Do not commit raw logs, keys, or personal biometric data; keep the raw log
local only (`connectiq/spike/logs/` is gitignored).

Thresholds are copied verbatim from the design note §5 (Stage 0). Record
`PASS` / `FAIL` / `NO THRESHOLD` against each criterion in the outcome column.

## Run metadata

| Field | Value |
|---|---|
| Date / local start–end time | `2026-12-30` (G1/G2/G4/G5 clean run); `2026-12-31` (G3 burst + v5 probes). Local wall-clock start–end times: `not recorded` (only elapsed `t=` logged) |
| Owner / watch worn on wrist | Owner; watch worn on wrist |
| Device (Venu 3, part number) | Garmin Venu 3, part `006-B4260-00` |
| Watch firmware version | 17.58 (`GarminDevice.xml` SoftwareVersion 1758); CIQ API 5.2.0 |
| Connect IQ / SDK version | SDK 9.3.1 (built 2026-12-07) |
| Phone model / OS / Garmin Connect version | `not recorded` |
| App / PRG name | `SleepSpike.prg` (spike iterations v1–v6; v3 clean run, v5 probes, v6 burst) |
| Endpoint used (HTTPS) | `https://postman-echo.com/post` (v6 burst + v5 probes; `GETHTTPBIN` probe also hit `https://httpbin.org/get`; earlier runs hit `https://httpbin.org/post`) |
| Raw log exported to (local only, not committed) | `connectiq/spike/logs/` (exported over MTP; gitignored, local only) |
| Log file bytes / lines | Local archive (log rotates TXT→BAK at the 5 KiB cap, so earlier lines were overwritten): `SleepSpike_run3.TXT` 828 B / 6 lines, `SleepSpike_run3.BAK` 5,215 B / 57 lines (v3 run); `SleepSpike_v6.TXT` 2,382 B / 79 lines, `SleepSpike_v6.BAK` 5,141 B / 147 lines (v5/v6) |

## G1 — R-R callback continuity

Threshold (verbatim): **G1** — R-R callbacks arrive continuously across the
10-min foreground run with no silent gap >60 s.

| Measurement | Value |
|---|---|
| First callback time (elapsed s / wall clock) | R-R first delivered at t=46 s (`RROK t=46s n=1 first=656`); wall clock `not recorded` |
| Last callback time (elapsed s / wall clock) | t=783 s (last `RRLOG` line; run photo `t 13.3m`); wall clock `not recorded` |
| Total callbacks (`cb`) at end | 795 (photo `beats 757 cb 795`); `RRLOG` shows `cb` 29–31 per 30 s |
| Total beats (`beats`) at end | 757 (photo) |
| Largest silent gap between callbacks (`gap max`, ms) | 1113 ms |
| Any gap >60 s? (yes/no; list if yes) | No — `gap max 1113 ms`; `hdn=0` throughout; `hie` 29→245 (≈31% of ~790 callbacks had empty interval arrays — partial beat delivery, no silent gap >60 s) |
| Outcome (PASS/FAIL) | **PASS** (v3 clean run, 3rd launch; first two launches produced empty intervals) |

## G2 — Exportable ≥10 min interval log

Threshold (verbatim): **G2** — the captured interval log is exportable (device
log or stub POSTs) and covers ≥10 min.

| Measurement | Value |
|---|---|
| Device log path | `GARMIN/APPS/LOGS/SleepSpike.txt` (copied to `connectiq/spike/logs/` — `SleepSpike_run3.TXT`/`.BAK`; local only, gitignored; exported over MTP) |
| First `RRLOG t=` / last `RRLOG t=` | `t=30 s` / `t=783 s` |
| Log coverage (minutes) | 13.05 min (t=30–783 s; ≥10 min) |
| Number of `RRLOG` lines / RR intervals logged | 26 `RRLOG` lines; 25/26 carried R-R lists (per-line `rr` lists; total interval count `not recorded`) |
| At least one POST reached stub endpoint? (2xx code) | Yes — v6 burst (2026-12-31): 10/10 HTTP 200 to `https://postman-echo.com/post`; the v3 run's POSTs returned code 0 pre-fix (see G3) |
| Pass reachable (`tx 10/10`, `ok` count ≥ 1) | v6 burst: `tx 10/10`, ok 10; v3 run: `tx 10/10`, ok 0 (code 0, pre-v6 fix) |
| Outcome (PASS/FAIL) | **PASS** (device log exportable, 13.05 min; stub POST 2xx proven in the v6 burst) |

## G3 — HTTPS POST latency through phone proxy

Threshold (verbatim): **G3** — `makeWebRequest` round-trip p95 ≤5 s through the
phone proxy, succeeding with the phone locked in pocket state, ≥9/10 attempts.

Phone state during burst (locked in pocket? / screen off?): Locked in pocket,
screen off (v6 burst, 2026-12-31)

| Attempt # | Latency (ms) | Response code | Success (2xx)? |
|---|---|---|---|
| 1 | 434 | 200 | yes |
| 2 | 446 | 200 | yes |
| 3 | 463 | 200 | yes |
| 4 | 744 | 200 | yes |
| 5 | 536 | 200 | yes |
| 6 | 716 | 200 | yes |
| 7 | 401 | 200 | yes |
| 8 | 627 | 200 | yes |
| 9 | 534 | 200 | yes |
| 10 | 448 | 200 | yes |

Second burst in the same session (also locked in pocket): 10/10 HTTP 200,
latencies [505, 421, 606, 491, 716, 533, 494, 492, 716, 401] ms (nearest-rank
p95 = max = 716 ms).

| Summary | Value |
|---|---|
| Success count (2xx / 10) | 10/10 |
| p95 latency (ms) — for 10 samples nearest-rank p95 = max of the 10 | 744 ms (≤5 s) |
| Screen showed `tx 10/10 ok … lat … max … code …` | Not recorded verbatim; log-implied `tx 10/10 ok 10 lat 448 max 744 code 200` |
| Outcome (PASS/FAIL) | **PASS** |

### G3 root cause / v5 probe evidence

Pre-v6 burst POSTs returned `code 0` (`UNKNOWN_ERROR`). Root cause (v5
probes): the request option
`:headers => {"Content-Type" => Communications.REQUEST_CONTENT_TYPE_JSON}`
**with** `:body` makes `makeWebRequest` return `code 0`; the identical body
**without** `:headers` returns 200. v6 omits `:headers` from the burst POST;
what the server receives as `Content-Type` in that case was `not recorded`.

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

## G4 — Battery delta over 10 min → 8-h extrapolation

Threshold (verbatim): **G4** — battery delta over 10 min extrapolates to ≤30%
over an 8-h night. Above that, overnight viability is **unproven**: either stop
(no-go), or the owner explicitly descopes to a bounded daytime live demo — no
overnight claim is made either way.

| Measurement | Value |
|---|---|
| Battery at start (`bat`, %) | 94.0 (first `RRLOG` t=30 s) |
| Battery at end (`bat`, %) | 94.0 (last `RRLOG` t=783 s) |
| Elapsed minutes (`t`, min) | 12.55 min (t=30→783 s); app foreground 13.3 min |
| Battery delta (%) | 0.0 |
| Extrapolated 8-h drain (%) = delta × 480 / elapsed_min | 0.0% (≤30% threshold); at 0.1% API resolution one step would extrapolate to ≈3.8%/8 h |
| Charging during run? (must be no) | No (battery constant at 94.0% throughout) |
| Outcome (PASS if ≤30% / FAIL if >30% / explicit descope decision) | **PASS** (0.0%/8 h ≤30%; `bat=94.0` in all 26 `RRLOG` lines) |

## G5 — Foreground survival with screen dimmed

Threshold (verbatim): **G5** — the foreground app survives 10 min with the
screen dimmed without manual re-wake.

| Measurement | Value |
|---|---|
| Screen dimmed during run? (yes/no) | Yes |
| Manual re-wake needed during 10 min? (yes/no) | No |
| App still foreground at t ≥ 10 min? (yes/no) | Yes (photo `t 13.3m`) |
| Last `RRLOG t=` ≥ 600 s? (yes/no) | Yes (t=783 s) |
| App/foreground notes (notifications, dimming behaviour) | Screen dimmed on its own; no manual re-wake; callbacks + `RRLOG` continuous to t=783 s |
| Outcome (PASS/FAIL) | **PASS** |

## G6 — SpO2 history cadence

Threshold (verbatim): **G6** — SpO2 history cadence is measured and recorded (no
threshold — it feeds the honesty statement, not the gate).

| Measurement | Read 1 (elapsed min) | Read 2 (elapsed min) |
|---|---|---|
| Press time (elapsed min) | t=248 s (4.1 min) | t=787 s (13.1 min) |
| Sample count (`spo2 n`) | 15 | 15 |
| Newest-sample age (`age`) | 21922 s (~6.1 h) | 21665 s (~6.0 h) |
| Spacing between newest two samples (`gap`) | 3600 s | 3600 s |
| Screen/log line (`SPO2 t=.. n=.. age=.. gap=..`) | `SPO2 t=248s n=15 age=21922s gap=3600s` | `SPO2 t=787s n=15 age=21665s gap=3600s` |

Additional read in the same run: `SPO2 t=782s n=15 age=21660s gap=3600s`
(age range across the run ≈21660–21922 s ≈ 6.0–6.1 h). Earlier-run read:
`SPO2 t=79s n=14 age=25267s gap=3600s` — `n` rose 14→15 across runs (new
samples arriving).

| Summary | Value |
|---|---|
| Observed cadence (e.g. ≈ hourly / other) | ≈ hourly (`gap=3600 s`); 15 samples in the 24 h window; newest sample ~6 h old |
| Outcome | `NO THRESHOLD` (recorded for the honesty statement; feeds the `is it still worth it` decision if coarse) |

## Overall Stage 0 decision

| Item | Value |
|---|---|
| Any of G1–G5 failing? (yes/no; list) | No — G1–G5 all PASS |
| G6 coarse (≈ hourly)? (yes/no) | Yes (≈ hourly, `gap=3600 s`) |
| Go / no-go | **GO** (Stage 0 completed 2026-12-31; G1–G5 pass, G6 recorded) |
| If G6 coarse: owner confirms HRV resolution + live latency still justify Stage 1? (yes/no) | Yes — recorded via the Stage 0 GO verdict (2026-12-31); G6 coarse recorded, claimed gain stays HRV resolution + live latency |
| Notes / anomalies / redaction check | Logs archived local-only in `connectiq/spike/logs/` (gitignored); no raw logs, keys, or personal biometric data committed — redacted summaries only. Anomalies/quirks: intermittent empty `heartBeatIntervals` at launch (relaunch until `beats` moves); `hie` partial delivery (~⅓ of callbacks with empty interval arrays); `Content-Type` header + `:body` → code 0 (v6 fix omits `:headers`); app properties persist in `GARMIN/APPS/SETTINGS/SleepSpike.SET`; device log capped at 5 KiB (rotates TXT→BAK); phone model / OS / Garmin Connect version not recorded |
