# soak_results/

Evidence for the NFR clause "System operates continuously for 8-hour overnight
session without crash" — output of `benchmark/run_soak.py` (clean scenario, no
tc/netem). One directory per run, `soak_<UTCtimestamp>/`, containing:

- `report.json` / `report.md` — the structured verdict (written even when the
  run is interrupted by SIGINT/SIGTERM)
- `meta.json` — mode, pace, dataset/config hashes, broker version, tc guard state
- `readings_published.csv` — per-reading rows parsed from the publisher's log
- `readings_received.csv` — per-reading deliveries seen by the harness subscriber
- `events.csv` — reconnects, exceptions, ping failures, gaps, preflight refusals
- `publisher_stdout.log` — the raw publisher stream

This directory follows the repo convention of committing benchmark results
(see `benchmark/results_v2/`); it is deliberately not gitignored.

Typical usage:

```bash
.venv-dev/bin/python benchmark/run_soak.py             # real-time overnight (≈8.8 h)
.venv-dev/bin/python benchmark/run_soak.py --validate  # compressed validation (≈9 min)
```

The soak publisher uses the distinct identity `patient-soak-001` /
`sleepband-soak-001` by default so it can coexist with a concurrently running
demo publisher (same client_id would make the two evict each other); override
with `--patient-id/--device-id`. On the host-venv flow pass
`--broker-host 127.0.0.1` (the `.env.development` default `broker` hostname
only resolves inside the container stack).
