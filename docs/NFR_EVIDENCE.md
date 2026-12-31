# NFR Evidence — QoS 2 Guaranteed Delivery & 8-Hour Continuous Operation

Citable evidence note for two FYP non-functional requirement clauses. Every
number below is recomputed from the raw CSVs and reports cited beside it
(delivery corpus recomputed 2026-11-20; soak artifacts recomputed 2026-12-23;
test suite re-verified 2026-12-23 and again 2026-12-31 — 718 passed / 0
skipped; the Connect IQ note added 2026-12-31 cites
`docs/design/ciq-venu3-live-source.md`; on-device Connect IQ pairing
acceptance A4 passed 2026-12-31 — `docs/design/ciq-in-app-onboarding-and-unified-devices.md`
§10). Nothing
here quotes the retired `evaluation.py` simulation figures — v1-era numbers
live only in `docs/BENCHMARK_V1_HISTORY.md` at tag `benchmark-v1-frozen`.

**Last updated:** 2026-12-31

## 1. The clauses and their verdicts

| # | NFR clause | Verdict | Evidence form |
|---|---|---|---|
| 1 | "Critical tier achieves 100% MQTT QoS 2 guaranteed delivery." | **Met — measured.** Critical-tier readings are 57/57 = 100% delivered in every recorded run of the tier-mapped experiment (B), across clean, netem, and all three outage severities. | `benchmark/results_v2/` (75 runs), enforced by `tests/test_benchmark_delivery_gate.py` |
| 2 | "System operates continuously for 8-hour overnight session without crash." | **Met — measured, all three forms recorded.** All 75 recorded runs each replay the complete 480-minute night end to end without harness or publisher failure; compressed harness validations passed (0 exceptions / 0 reconnects); and a real-time overnight soak ran 2026-12-22→23 with verdict **pass** — 526/526 readings over 8.768 h of wall clock, 0 reconnects, 0 exceptions, clean session end. | `benchmark/results_v2/` + `benchmark/soak_results/soak_20261120T081832Z/report.json` + `benchmark/soak_results/soak_20261222T151255Z/report.json` |
| — | Real-time 8-hour soak | **Recorded — verdict PASS.** Overnight 2026-12-22T15:12:55Z → 2026-12-22T23:59:01Z: wall clock 8.768 h ≥ the 7.9 h real-time duration gate (`benchmark/run_soak.py:48`); 526/526 published = acked = expected, seq 0–525 complete (no gaps, no duplicates); 0 reconnects, 0 exceptions (0 fatal); 1025/1025 broker pings OK; publisher exit code 0; clean session end with `session_end_total_readings` = 526. | `benchmark/soak_results/soak_20261222T151255Z/report.json` |

## 2. Clause 1 — QoS 2 guaranteed delivery

### Method

A reading counts as delivered iff its `seq` appears in the receiving log's seq
set (readings-only join — the recv log has no `kind` column and also carries
52 session-stats rows per run; e.g. `recv_B-outage-p25-r01.csv` has 541 rows vs
536 readings). Zero duplicate seqs were found in any recv log of either
corpus, so "delivered" never means "delivered twice": QoS 2's exactly-once
semantics held on every wire.

### Corpus

`benchmark/results_v2/` — 75 git-tracked sent/recv CSV pairs: experiments
A/B/C × scenarios clean/netem/outage-p25|p50|p75 × repetitions r01–r05, 536
readings per run (57 Critical / 191 Important / 288 Normal, tiered by
`publisher/tier_rules.py`). Plus `benchmark/results_v2_sensitivity/` — 12
runs × 110 readings (A/B/C × clean/netem × r01–r02), all lossless.

### Delivery by experiment × condition

| Condition | A — all QoS 0 (control) | B — tier map (Critical→2, Important→1, Normal→0) | C — all QoS 2 |
|---|---|---|---|
| Clean (5 runs each) | 100% | 100% | 100% (536/536) |
| Netem (5 runs each) | 100% | 100% | 100% (536/536) |
| Outage p25 (5 runs each) | 90.49% (485/536) | every missing reading is tier=Normal qos=0 (42); **Critical 57/57** | 100% (536/536) |
| Outage p50 (5 runs each) | 90.49% (485/536) | every missing reading is tier=Normal qos=0 (35); **Critical 57/57** | 100% (536/536) |
| Outage p75 (5 runs each) | 90.49% (485/536) | every missing reading is tier=Normal qos=0 (14); **Critical 57/57** | 100% (536/536) |

Reading of the table:

- **Experiment C (all QoS 2) is lossless in all 25 runs** — exactly 536/536
  in clean, netem, and every outage severity. Broker offline queueing with a
  persistent session delivered everything, with zero duplicates.
- **Experiment B is the NFR's real tier map** (`publisher/tier_rules.py:42`,
  `TIER_QOS = {"Critical": 2, "Important": 1, "Normal": 0, "Background": 0}`,
  pinned by `tests/test_tier_rules.py`). Clean and netem are lossless; in all
  15 outage runs, every single missing reading is a tier=Normal qos=0 one
  (42 at p25, 35 at p50, 14 at p75) and Critical is 57/57 = 100% in every run.
- **Experiment A is the control**: all-QoS 0 delivers only 90.49% (485/536)
  during outages. The guarantee is therefore QoS-dependent, not luck.

The v1-era observation that "in-window QoS 1/2 delivery was 100% during
outages" (`docs/BENCHMARK_V1_HISTORY.md:64`) is hereby confirmed on v2 data
and may now be cited from this note instead of the frozen history.

## 3. Clause 2 — continuous 8-hour overnight operation

Three evidence layers, all recorded:

1. **Replay-form evidence.** All 75 recorded runs in
   `benchmark/results_v2/` each replay the complete 480-minute night
   (accelerated pacing) and completed — no run aborted mid-corpus.
2. **Real-time harness, compressed validation (recorded).**
   `benchmark/soak_results/soak_20261120T081832Z/report.json` (fields
   verified): verdict **pass**, 526/526 published **and** acked, 0 reconnects,
   0 exceptions (0 fatal), 0/17 broker pings failed, publisher exit code 0,
   clean session end received with `session_end_total_readings` = 526. The
   verdict reason notes the compressed pacing (`--pace 1s` per reading), so
   the 7.9 h real-time duration gate was not applied to this run.
   Re-validated the same evening, right before the overnight launch:
   `benchmark/soak_results/soak_20261222T145450Z/report.json` — verdict
   **pass**, 526/526 published and acked, 0.148 h wall clock, 0/17 pings
   failed, and the same gate-not-applied note for its `--pace 1s` pacing.
3. **Real-time overnight run (recorded 2026-12-22→23, verdict PASS).** The
   harness needed no code change for real-time pacing — `PUBLISH_INTERVAL=60`
   gives one reading per minute (≈8.8 h wall clock for the 526-row night) and
   `LOOP_CSV=false` plays the CSV once (`benchmark/run_soak.py:7-8`):

   ```bash
   .venv-dev/bin/python benchmark/run_soak.py --broker-host 127.0.0.1
   ```

   `benchmark/soak_results/soak_20261222T151255Z/report.json`, fields
   recomputed 2026-12-23 from the run's own CSVs and logs: started
   2026-12-22T15:12:55Z (23:12:55 local, UTC+8), ended 2026-12-22T23:59:01Z
   — wall clock 8.768 h, clearing the 7.9 h real-time duration gate
   (`benchmark/run_soak.py:48`). 526/526 readings published = acked =
   expected, seq 0–525 complete (no gaps, no duplicates), 0 reconnects,
   0 exceptions (0 fatal), 1025/1025 broker pings OK, publisher exit code 0,
   clean session end received with `session_end_total_readings` = 526,
   `completed_naturally` true, no stall detected, 0 foreign sessions,
   `netem_check_end` "clean". The publisher's final stats line, quoted from
   `publisher_stdout.log`: `Publisher shut down cleanly. Final stats:
   {'critical': 57, 'important': 191, 'normal': 278, 'background': 52,
   'total': 526}`.

   The launch ran against the host's native mosquitto 2.0.18 — a systemd
   service on 127.0.0.1:1883 with `allow_anonymous true`
   (`/etc/mosquitto/mosquitto.conf`) — and `--broker-host 127.0.0.1` is
   passed because `.env.development`'s `MQTT_HOST=broker` only resolves
   inside the container stack. Preconditions held as with any soak: the
   distinct identity `sleepband-soak-001` (no client-id collision, 0 foreign
   sessions), no netem/qdisc on `lo` (the harness never touches tc; clear a
   leftover with `sudo tc qdisc del dev lo root && tc qdisc show dev lo`),
   and the laptop awake for the full ≈8.8 h. The run's `meta.json` pins the
   dataset (`csv_sha256`
   `b247f4b8953e46e4899d70ae94b22389b86e292ecd85e9c55143d78dfa555390`,
   526 rows) and the env overrides actually applied (`LOOP_CSV=false`,
   `PUBLISH_INTERVAL=60`).

A retained **failed** run, `benchmark/soak_results/soak_20261120T074328Z/`,
is kept deliberately: a real concurrent-publisher identity collision produced
2 fatal exceptions, 2/526 readings published, exit code 1, verdict **fail**.
It documents that the harness detects real crashes rather than passing
unconditionally.

## 4. Enforcement

The evidence is pinned by tests, not just recorded. Suite status re-verified
2026-12-31 (`staging`, in-app Connect IQ onboarding + unified watch/source
model milestone, including the pairing-only `--api-base` `.SET`, the collector
boot guard, the on-device `25cd35f` Monkey C fix and the `demo_band` source
kind / Devices-page cleanup): **718 passed / 0 failed / 0 skipped** in 65 s
across `tests/`,
`benchmark/tests/`, `ai/tests/`
(`.venv-dev/bin/python -m pytest tests/ benchmark/tests/ ai/tests/ -q`, local
Postgres up; `ruff check api ingest publisher garmin tests` → all checks
passed; Monkey C collector build `BUILD SUCCESSFUL` with the CIQ 9.3.1 SDK).
That sweep includes the new `tests/test_ciq_pairing.py` (28 tests) and
extended `tests/test_ciq_bridge.py`, `tests/test_api_devices.py`,
`tests/test_api_garmin.py`, `tests/test_api_patients.py` and
`tests/test_ciq_provision.py`. The 2026-12-23 pre-hardening sweep on `staging`
was **239 passed / 0 failed / 0 skipped** in 37 s with the same command
(includes the 44 new tests in `tests/test_garmin_adapter.py` and
`tests/test_dual_stream.py`). The pilot-hardening branch (`feature/real-use`)
sweep on 2026-12-23: **428 passed / 0 failed / 0 skipped** in 42 s with the same
command — adds `tests/test_mqtt_auth.py`, `tests/test_mqtt_sync.py`,
`tests/test_api_mqtt_credentials.py`, `tests/test_api_garmin.py`,
`tests/test_garmin_patient_job.py`, `tests/test_echo.py` and the namespaced
publisher/ingest/dual-stream updates; broker ACL enforcement itself is a manual
stack check (`docs/DEVICE_TESTING.md` §I). The earlier same-day sweep without Postgres —
**134 passed / 0 failed / 61 skipped** — carried the single environmental skip
reason "local Postgres unreachable" (DB-backed API tests; expected on the
host-venv flow, not a gate failure); those DB-backed tests plus the 4 in
`tests/test_dual_stream.py` self-skip when Postgres is down. The 2026-11-29
sweep — **195 passed / 0 failed / 0 skipped** in 35 s — was pre-Garmin.
Dual-stream adapter/replay numbers are **not** NFR evidence (§5).

| Suite | Covers |
|---|---|
| `tests/test_benchmark_delivery_gate.py` (7 tests) | Corpus completeness (all 75 pairs, pinned schema), no-duplicate seqs in any recv log, Experiment C lossless in all 25 runs, B clean/netem lossless, B-outage losses confined to Normal/QoS-0 with Critical 100%, and the 12-run sensitivity sweep. |
| `benchmark/tests/test_soak_verdict.py` (23 tests) | Soak verdict/report logic (no MQTT, no subprocess), including session attribution and artifact checks. |
| `tests/test_tier_rules.py` | The tier→QoS mapping the NFR clause depends on. |

Because the evidence CSVs are git-tracked, their **loss makes the gate fail**
rather than silently skipping — a fresh clone cannot pass without the corpus.

## 5. Limitations (stated plainly)

- The guarantee was tested under netem impairment and broker outages of
  severity p25/p50/p75 with persistent sessions — i.e. a broker that comes
  back. It does **not** cover broker downtime beyond the session expiry
  window (`persistent_client_expiration 2h`, `docs/DATABASE.md:378`), a
  disk-full broker, or disk loss of the queued messages.
- Evaluation and benchmark scope is **single-stream on the synthetic
  corpus**: one publisher, one `DEVICE_ID`, `data/sleep_data_realistic.csv`.
  That is the scope of every number in §1–§4. Parallel publishers sharing an
  identity still collide on client id and mis-attribute (the retained failed
  soak run in §3 is a live demonstration; `docs/DEMO_SETUP.md` §8).
- The demo runs **two patients / two streams concurrently** — the seeded
  synthetic patient (`sleepband-001`) and a second Garmin Venu 3 replay
  patient (`venu3-001`), each device bound in the `devices` registry, sessions
  keyed by `session_id` (`tests/test_dual_stream.py`; design
  `docs/design/garmin-venu3-integration.md`). This is demo wiring only: no
  evaluation or benchmark claim in this note is dual-stream.
- The sensor is simulated — the evaluation corpus comes from
  `data/generate_data.py → data/sleep_data_realistic.csv`, transmitted via
  `publisher/` (`docs/DEMO_SETUP.md` §8). The demo additionally accepts an
  optional **recorded Garmin Venu 3 overnight session** replayed through the
  same publisher path (`data/garmin/<night>.csv` or the per-patient
  `data/garmin/patients/<uuid>/<night>.csv`, normalised by
  `garmin/adapter.py` from a redacted fixture, `event = unlabeled`). Garmin
  data is pulled in **batch** by the host job `garmin/patient_job.py` using
  each patient's own encrypted Personal API key (pilot scope expansion,
  `docs/design/real-use-hardening.md` §C) — it is never live wearable
  monitoring and nothing streams continuously from the vendor API into the
  pipeline. One real Venu 3 night (2026-12-23) has been captured and is
  replayed **locally only** as a privacy-held fixture (not committed; the
  redacted JSON/CSV and per-patient raw/patient files stay gitignored, raw API
  responses under the gitignored `data/garmin/raw/`; the 12-minute
  hand-written sample `data/garmin/sample_night.json` remains the committed
  test fixture). No apnea-validation claim is made on Garmin data.
- **Connect IQ live watch source is an additive demo relay, not NFR
  evidence.** A Venu 3 foreground collector (`connectiq/collector/`) posts
  1-min rows to `POST /ciq/reading` + `POST /ciq/session` (`api/ciq.py`) and
  the bridge republishes them at `TIER_QOS` — a **live vitals relay** into
  the existing MQTT pipeline. The watch→phone→HTTPS leg is **outside the MQTT
  QoS evaluation**, so every QoS 2 delivery claim in this note remains proven
  only on the synthetic corpus under the `benchmark/README.md` methodology.
  `event = unlabeled` (no apnea labels); SpO2 stays hourly (no SpO2 gain);
  motion is recorded but ignored by `publisher/tier_rules.py`. Measured
  Stage 0 facts (`docs/design/ciq-venu3-live-source.md`, 2026-12-31):
  `makeWebRequest` round-trip p95 **0.74 s** through the phone proxy (G3),
  battery delta **~0%** over 12.55 min at 0.1% API resolution — 0%/8 h
  extrapolation (G4), and **13.3 min** foreground survival with the screen
  dimmed (G5). Short-run evidence only: **no overnight or 8-hour CIQ claim**
  is made, and the recorded-night dual-stream replay remains the demo
  backbone/fallback. The offline bridge tests (`tests/test_ciq_bridge.py`)
  do not change the §1–§4 corpora.
- **Connect IQ in-app pairing + unified watch/source model is a product
  milestone, not new NFR evidence.** The pairing endpoints, device-token auth
  (SHA-256-hashed `smon_ciq_v1_…` tokens), unified `watches`/`watch_sources`
  tables (`garmin_connect` / `connect_iq` / `demo_band`, idempotent
  constraint-widening migration + three-pass backfill) and the app/collector
  wiring are
  covered by the 2026-12-31 sweep above (`tests/test_ciq_pairing.py`,
  extended `tests/test_ciq_bridge.py` / `test_api_devices.py` /
  `test_api_garmin.py` / `test_api_patients.py` / `test_ciq_provision.py`).
  **On-device acceptance A4 passed 2026-12-31** on the Venu 3 against staging
  (design note §10; raw log kept local-only, not committed):
  pair request → `PAIRCLM 202 ×3` → `200` → `PAIRED` → 7 rows accepted under
  device `ciq-0bd32fed-6060-42a9-b2ae-6966133633d8`, session
  `7c671049-bffa-554d-9173-beb0eae6e85f` (15:11:51→15:19:51 UTC, 7 readings,
  `Important`/QoS 1, SpO2 93, HR ~66–73, HRV 40–82, 3 Important alerts,
  classified server-side by `publisher/tier_rules.py`), attached as a
  `connect_iq` source on the existing unified watch alongside
  `garmin_connect:garmin-…0004`; `DELETE /devices/ciq-…` then returned the
  watch's next session-start POST `401` (`SESSPOST event=start code=401
  ms=948`), it cleared `ciq_*` and re-paired
  (`PAIRREVOKE` → new code → claim `202…200` → `seq=1` at 15:21:18 UTC under
  `ciq-b093cad7-654f-4b4a-b335-c3a1c0d8b7c9`). The run surfaced and fixed a
  Monkey C bug (`25cd35f`): `==` on Strings is reference equality, so the
  state machine's string comparisons silently evaluated false — numeric mode
  enum + 9 `.equals(...)` conversions; the simulator exercised the flow
  against staging before the watch retry. This remains a short-run relay
  check only — **no on-device overnight/8-hour claim** is added, and pairing
  changes only how the watch obtains credentials: the watch never speaks
  MQTT, the watch→phone→HTTPS leg stays **outside the MQTT QoS evaluation**
  (`event = unlabeled`, no live apnea claim, no QoS guarantee on the watch
  leg), and the recorded-night dual-stream replay remains the demo
  backbone/fallback.
- **The in-app pairing flow also does not alter the evaluation sensor scope.**
  The sensor remains simulated (`data/generate_data.py` →
  `data/sleep_data_realistic.csv`, transmitted via `publisher/`); the
  Connect IQ live relay and the recorded Garmin replay are additive demo
  paths only. No Garmin/vendor API change and no ESP32/embedded work is part
  of the pairing milestone.
- **Pilot hardening is not part of the measured NFR claims above.** Per-account
  MQTT credential derivation + broker ACLs (`api/mqtt_auth.py`,
  `deploy/sync-mqtt-auth.sh`, `mosquitto/acl`) and the namespaced topics are
  verified by offline tests (`tests/test_mqtt_auth.py`, `tests/test_mqtt_sync.py`,
  `tests/test_echo.py`, `tests/test_api_mqtt_credentials.py`) and a manual
  stack check; the measured delivery/soak corpora (`benchmark/results_v2*/`,
  `benchmark/soak_results/`) were recorded before/independently of the
  namespacing and are **not** re-measured here. Limits: the broker ACL is a
  static snapshot synced only by `deploy/sync-mqtt-auth.sh` (new accounts/links
  lag until the next sync; an unlinked doctor keeps read access until re-sync),
  one shared `MQTT_AUTH_SECRET` derives every credential (coarse per-user
  revocation), the patient app and simulated watch share the patient
  credential, and the laptop's anonymous dev broker enforces **no isolation**
  (`docs/MQTT_SETUP.md` §6, `docs/DEMO_SETUP.md` §6.1/§8).
- Broker-crash semantics: the publisher's Last Will is published **by the
  broker**, so nothing delivers during the broker's own outage — killing the
  broker to test LWT delivery is a false test (`docs/DEVICE_TESTING.md`,
  hypotheses H1/H2, lines 103–104). QoS 1/2 messages queued while the broker
  is down are redelivered on restart (H2), which is the mechanism the outage
  runs in §2 exercise.
- Clause 2's real-time form is recorded — the 2026-12-22→23 overnight soak
  (§3, item 3) ran 8.768 h of wall clock at real-time pace with verdict
  pass. The 75 replay runs still use accelerated pacing, so their
  contribution is *end-to-end completion of the full 480-minute night
  without crash* at compressed cost; the 8-hour wall-clock claim itself
  rests on the recorded real-time run.
