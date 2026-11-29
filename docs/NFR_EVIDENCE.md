# NFR Evidence — QoS 2 Guaranteed Delivery & 8-Hour Continuous Operation

Citable evidence note for two FYP non-functional requirement clauses. Every
number below is recomputed from the raw CSVs and reports cited beside it
(recomputation date 2026-11-20; test suite re-verified 2026-11-29). Nothing
here quotes the retired `evaluation.py` simulation figures — v1-era numbers
live only in `docs/BENCHMARK_V1_HISTORY.md` at tag `benchmark-v1-frozen`.

**Last updated:** 2026-11-29

## 1. The clauses and their verdicts

| # | NFR clause | Verdict | Evidence form |
|---|---|---|---|
| 1 | "Critical tier achieves 100% MQTT QoS 2 guaranteed delivery." | **Met — measured.** Critical-tier readings are 57/57 = 100% delivered in every recorded run of the tier-mapped experiment (B), across clean, netem, and all three outage severities. | `benchmark/results_v2/` (75 runs), enforced by `tests/test_benchmark_delivery_gate.py` |
| 2 | "System operates continuously for 8-hour overnight session without crash." | **Met in replay form, plus a validated real-time harness.** All 75 recorded runs each replay the complete 480-minute night end to end without harness or publisher failure; a compressed real-time-harness validation passed with 0 exceptions / 0 reconnects. | `benchmark/results_v2/` + `benchmark/soak_results/soak_20261120T081832Z/report.json` |
| — | Real-time 8-hour soak | **Scheduled overnight launch, not yet recorded.** The command and preconditions are in §3; the harness applies a 7.9 h duration gate (`benchmark/run_soak.py:48`). | pending |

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

Two evidence layers, one pending:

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
3. **Real-time overnight run (scheduled).** The harness needs no code change
   for real-time pacing — `PUBLISH_INTERVAL=60` gives one reading per minute
   (≈8.8 h wall clock for the 526-row night) and `LOOP_CSV=false` plays the
   CSV once (`benchmark/run_soak.py:7-8`):

   ```bash
   .venv-dev/bin/python benchmark/run_soak.py --broker-host 127.0.0.1
   ```

   Preconditions: broker up (mosquitto on 127.0.0.1, or pass
   `--broker-host/--broker-port`), a distinct soak identity
   (`sleepband-soak-001`) so no second publisher collides on client id, no
   netem/qdisc left on `lo`, and the laptop awake and unplugged-from-sleep
   for the full ≈8.8 h. The harness never touches tc/netem; clear a leftover
   qdisc with `sudo tc qdisc del dev lo root && tc qdisc show dev lo`.

A retained **failed** run, `benchmark/soak_results/soak_20261120T074328Z/`,
is kept deliberately: a real concurrent-publisher identity collision produced
2 fatal exceptions, 2/526 readings published, exit code 1, verdict **fail**.
It documents that the harness detects real crashes rather than passing
unconditionally.

## 4. Enforcement

The evidence is pinned by tests, not just recorded. Suite status re-verified
2026-11-29: **195 passed / 0 failed / 0 skipped** in 35 s across `tests/`,
`benchmark/tests/`, `ai/tests/`
(`.venv-dev/bin/python -m pytest tests/ benchmark/tests/ ai/tests/ -q`).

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
  window (`persistent_client_expiration 2h`, `docs/DATABASE.md:259`), a
  disk-full broker, or disk loss of the queued messages.
- Single-stream operation only: one publisher, one `DEVICE_ID`. Parallel
  publishers with the same identity collide on client id and mis-attribute
  (`docs/DEMO_SETUP.md:214-236`; the retained failed soak run in §3 is a
  live demonstration). Multi-device operation is out of scope.
- The sensor is simulated — data comes from
  `data/generate_data.py → data/sleep_data_realistic.csv`, transmitted via
  `publisher/` (`docs/DEMO_SETUP.md:235-236`). No physical hardware or vendor
  API (e.g. Garmin) is involved anywhere in this pipeline.
- Broker-crash semantics: the publisher's Last Will is published **by the
  broker**, so nothing delivers during the broker's own outage — killing the
  broker to test LWT delivery is a false test (`docs/DEVICE_TESTING.md`,
  hypotheses H1/H2, lines 103–104). QoS 1/2 messages queued while the broker
  is down are redelivered on restart (H2), which is the mechanism the outage
  runs in §2 exercise.
- Clause 2's real-time form rests on the harness validation plus the
  scheduled overnight launch (§3, item 3); the 75 replay runs use accelerated
  pacing, so "8-hour" is evidenced as *end-to-end completion of the full
  480-minute night without crash*, not 8 hours of wall-clock soak per run.
