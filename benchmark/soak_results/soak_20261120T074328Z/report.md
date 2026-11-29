# Overnight Soak — continuous-operation NFR evidence

**Verdict: FAIL**

Scenario: clean (no tc/netem applied by this harness) · Mode: compressed · Broker: 127.0.0.1:1883

| field | value |
|---|---|
| started_at | 2026-11-20T07:43:28+00:00 |
| ended_at | 2026-11-20T07:43:34+00:00 |
| wall_clock_hours | 0.0015 |
| readings published / expected / acked | 2 / 526 / 4 |
| reconnects / exceptions (fatal) | 0 / 2 (2) |
| broker pings ok / failed | 0 / 0 |
| publisher exit code | 1 |
| seq gaps | 2-525 |
| interrupted | False |

## Verdict reasons

- readings_published 2 != expected 526
- 2 fatal exception event(s)
- note: compressed validation (--pace 1s per reading) — the 7.9 h real-time duration gate was not applied

## Evidence

Same directory: `report.json` (this summary's source), `meta.json` (config/hashes/broker version), `readings_published.csv` (publisher-log rows), `readings_received.csv` (harness-subscriber deliveries), `events.csv`, and the raw `publisher_stdout.log`.

## Reproduce

```bash
.venv-dev/bin/python benchmark/run_soak.py             # real-time overnight (≈8.8 h)
.venv-dev/bin/python benchmark/run_soak.py --validate  # compressed validation (≈9 min)
```

SIGINT/SIGTERM stop the run and still write a partial-data report.
The harness never touches tc/netem; if a leftover qdisc is ever found on lo, clear it before rerunning: `sudo tc qdisc del dev lo root && tc qdisc show dev lo`.
