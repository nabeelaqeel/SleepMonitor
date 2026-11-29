# Overnight Soak — continuous-operation NFR evidence

**Verdict: PASS**

Scenario: clean (no tc/netem applied by this harness) · Mode: compressed · Broker: 127.0.0.1:1883

| field | value |
|---|---|
| started_at | 2026-11-20T08:18:32+00:00 |
| ended_at | 2026-11-20T08:27:24+00:00 |
| wall_clock_hours | 0.1478 |
| readings published / expected / acked | 526 / 526 / 526 |
| identity | patient-soak-001/sleepband-soak-001 |
| reconnects / exceptions (fatal) | 0 / 0 (0) |
| broker pings ok / failed | 17 / 0 |
| publisher exit code | 0 |
| seq gaps | none |
| interrupted | False |

## Verdict reasons

- all readings published; zero fatal exceptions; all broker pings OK; compressed validation (--pace 1s per reading) so the 7.9 h real-time duration gate was not applied

## Evidence

Same directory: `report.json` (this summary's source), `meta.json` (config/hashes/broker version), `readings_published.csv` (publisher-log rows), `readings_received.csv` (harness-subscriber deliveries), `events.csv`, and the raw `publisher_stdout.log`.

## Reproduce

```bash
.venv-dev/bin/python benchmark/run_soak.py             # real-time overnight (≈8.8 h)
.venv-dev/bin/python benchmark/run_soak.py --validate  # compressed validation (≈9 min)
```

SIGINT/SIGTERM stop the run and still write a partial-data report.
The harness never touches tc/netem; if a leftover qdisc is ever found on lo, clear it before rerunning: `sudo tc qdisc del dev lo root && tc qdisc show dev lo`.
