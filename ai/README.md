# AI Recommendation Module

This module is a **supplementary, non-diagnostic** layer. It is completely
separate from the RB-QoSPCTF QoS tiering and the publisher/ingest pipeline.

It uses the trained Random Forest model from the AI-recommendation repo to
produce post-night guidance bands: Healthy / Monitor / See Doctor. It does not
compute AHI, does not use respiratory events, and does not diagnose any
condition.

## Deployment

```text
session ends
    → ingest worker persists readings
    → nightly analysis job loads the session
    → `ai/nightly_adapter.py` maps the session to nightly features
    → `ai/classifier.py` produces the guidance band
    → the app displays the band and disclaimer
```

It is intentionally never run during the live session. The model requires a
10-minute / night-level rolling buffer, and the app only needs the completed
band, not per-reading inference.

## Demo mode (container, always on in the AWS stack)

`ai/demo.py` fabricates a synthetic night of readings in-process and runs them
through the REAL trained model, so everything it prints/publishes is a genuine
model output. Scenarios — `healthy`, `monitor`, `apnea` — mirror the three
research bands by episode cadence and nightly SpO2 profile. `rotate` cycles all
three in order. `--patient-id` (or the `AI_DEMO_PATIENT_ID` env) targets that
synthetic band at one account.

With `--all-patients` (the container mode) each cycle splits the fan-out into
two targets:

| Target | Source | Payload |
|---|---|---|
| Demo patient — `AI_DEMO_PATIENT_ID` env, default seeded `patient@sleep.com` (`00000000-0000-0000-0000-000000000002`) | rotating synthetic night (`healthy → monitor → apnea` via `ai.demo`) → real model | demo payload with `demoScenario` / `synthetic` extras (ignored by the app) |
| Every OTHER `role='patient'` account | that patient's MOST RECENT STORED SLEEP SESSION in Postgres — latest `sessions` row for the patient + its `readings` (`ai/session_loader.py`) → row-order epoch timeline → real model | standard `ai/recommend.py` `recommendation_payload` carrying that session's `sessionId`; on a limited-data night also top-level `limitedData` + `quality` (below); no `demoScenario` / `synthetic` extras |

The last-sleep path evaluates stored readings on an **epoch timeline
reconstructed from row order** — reading `i` gets timestamp
`i × epoch_seconds` (30 s per row, from `ai/config/phase2.yaml`) instead of
the stored replay wall-clock timestamps (`ai/recommend.py:_timed_readings`).
Dense recorded/replayed nights therefore pass the model's normal full-night
gates regardless of how the replay clock was stamped (526 rows → ~4.4 h);
`window` in the payload remains the stored readings' first→last timestamp
(`_readings_window`).

If a night still fails the model's full-night quality gates — duration below
`min_tst_h` 2.0 h, valid-reading coverage below `min_valid_reading_coverage`
0.5, or a gap above `max_gap_seconds` 60 s, e.g. the sparse 41-row Garmin
night (~0.34 h) — the service publishes a **best-effort band** from the real
trained model on the available samples instead of `band: null`, with explicit
metadata (`ai/recommend.py:latest_recommendation_for_patient`):

- top-level `limitedData: true`
- `quality` object: `limitedData: true`, `reason` (gate failure, e.g.
  `"session shorter than min_tst_h"` or
  `"session does not meet coverage/gap criteria"`), `readingsCount`,
  `durationHours`, `coverage`, `maxGapSeconds`, `minTstHours`,
  `minValidReadingCoverage`, `maxAllowedGapSeconds` (`durationHours`,
  `coverage` and `maxGapSeconds` are measured on the epoch timeline; the last
  three echo the config thresholds)
- no `demoScenario` / `synthetic` extras (those stay demo-patient only)

Nights that pass the normal gates carry no `limitedData` / `quality` keys.
The app shows a visible limited-data caveat on Home, Report and the doctor
detail whenever `limitedData` is true (`DISCLAIMER.limitedDataNote`,
`app/config/displayText.js`), and the Sleep Pattern Report/PDF includes the
limited-data notice (`PATTERN_REPORT_TEXT.limitedDataNotice`).

- A non-demo patient with no stored sleep session at all is skipped and logged;
  the app keeps `Awaiting nightly analysis.` — no synthetic data is generated
  for non-demo patients.
- The loop re-queries patients and latest sessions each cycle, so a newly
  ingested night or a newly registered account is picked up within one
  `AI_DEMO_INTERVAL`; per-patient DB/model errors are logged and isolated (the
  remaining patients still publish), and a directory DB failure logs and skips
  the cycle.
- Other patients include `patient2@sleep.com` once their recorded night is
  ingested: its sparse 41-row Garmin night yields a best-effort band (e.g.
  `Monitor`) flagged `limitedData: true` with the visible caveat. The demo
  patient keeps cycling the synthetic band regardless of its stored sessions.

```bash
# Local, print only (what the model says for a synthetic night)
.venv-dev/bin/python -m ai.demo --scenario apnea

# Local, publish the synthetic band to the host broker for ONE account
# (--patient-id single-account synthetic mode)
.venv-dev/bin/python -m ai.demo --scenario monitor --publish \
  --patient-id 00000000-0000-0000-0000-000000000002 --host localhost

# Local, one-shot --all-patients fan-out (needs DATABASE_URL in
# .env.development; --topic is invalid with --all-patients): demo patient gets
# the synthetic scenario, other role='patient' accounts their latest
# stored-session recommendation (skipped when none exists)
.venv-dev/bin/python -m ai.demo --scenario apnea --publish --all-patients
```

Container demo (AWS stack) — the `ai-demo` compose service (container
`sleep-ai-demo`) has no profile and starts with the normal stack:

```bash
# No AI profile flag; TEST mode keeps its usual --profile local-db for Postgres.
docker compose -f docker-compose.aws.yml --env-file .env.development up -d --build

# ./deploy/bootstrap.sh and ./deploy/deploy-update.sh always start and verify
# sleep-ai-demo. The legacy --ai-demo flag is accepted as a deprecated no-op
# (prints a notice).
```

The container runs
`python -m ai.demo --publish-loop --scenario rotate --interval ${AI_DEMO_INTERVAL:-60} --retain --all-patients`.
Every `AI_DEMO_INTERVAL` seconds each cycle it re-queries Postgres for every
`role='patient'` `user_id` and publishes one QoS 1 retained message per account
to `patient/<uuid>/recommendation` with payload `patientId` equal to that uuid.
The demo patient (`AI_DEMO_PATIENT_ID` from `.env.development`, default the
seeded `patient@sleep.com`, `00000000-0000-0000-0000-000000000002`) receives
the rotating synthetic band; every other patient — `patient2@sleep.com` once
their recorded night is ingested, plus newly registered accounts after their
first stored session — receives the band computed by the real model from their
latest stored session (requires the `users` directory plus `sessions`/
`readings` rows in the same Postgres; no stored session = skipped/logged, app
stays on `Awaiting nightly analysis.`; a sparse/short stored night still gets
the best-effort band flagged `limitedData` described above). A DB failure
inside the loop logs and skips the cycle; the next interval retries. The
service reads `DATABASE_URL`
and `AI_DEMO_PATIENT_ID` from `.env.development` via compose
`env_file` (`docker-compose.aws.yml:43,141-149`; TEST: the `postgres` service
on `:5432`; DEMO: the RDS endpoint with `?sslmode=require`; see
`docker-compose.aws.yml:6-15,129-140`). Manual runs can still target a single
account with `--patient-id` (synthetic band only). Drops of ~0.1 probability
aside, the demo bands match the model's real behaviour for the staged night,
and stored-session bands are computed by the real model from that session's
rows (best-effort with `limitedData` + `quality` when the full-night gates
fail; see above).

> Model artifact: the demo model (`ai/models/rf_phase2.joblib`, ~1.3 MB) is
> tracked in the repository and baked into every CI-built image, so the
> always-on `sleep-ai-demo` service runs on staging and production. The
> `Dockerfile` fails the build unless the model and config load, and
> `ai/tests/test_model_artifact.py` (run by CI) asserts the artifact is
> present and loads. Other trained artifacts under `ai/models/` stay
> gitignored.

## Non-diagnostic disclaimer

Every output includes:

```text
Research guidance band only. Not a diagnosis, not clinically validated, and not
a substitute for medical review.
```

The demo model artifact (`ai/models/rf_phase2.joblib`) and the clinical config
(`ai/config/phase2.yaml`) are tracked in the repo; other trained artifacts under
`ai/models/` stay gitignored. The model is trained from PAAWS, not SleepMonitor
data, so the app treats the output as a research prototype and never as a
clinical finding.

## Command used after nightly analysis

```bash
.venv-dev/bin/python -m ai.recommend --session-id <session-id>
```

Optionally publish the result to the broker:

```bash
.venv-dev/bin/python -m ai.recommend --session-id <session-id> --publish
```

The message is delivered on `patient/<patient_uuid>/recommendation` with:

- QoS 1
- retain false by default
- non-diagnostic disclaimer

> Note: the manual `ai.recommend --session-id/--patient-id` CLI path calls
> `ai/nightly_adapter.get_recommendation` directly on the stored timestamps
> and can still produce `band: null` / `AI recommendation unavailable.` when
> the strict gates fail; the row-order epoch timeline and best-effort
> `limitedData` fallback above are specific to the always-on `sleep-ai-demo`
> last-sleep path (`ai/recommend.py:latest_recommendation_for_patient`).

```json
{
  "sessionId": "...",
  "patientId": "...",
  "band": "Monitor",
  "p_positive": 0.31,
  "thresholdFlagged": false,
  "disclaimer": "Research guidance band only. Not a diagnosis, not clinically validated.",
  "computedAt": "..."
}
```

## Related modules

| Path | Purpose |
|---|---|
| `ai/config.py` | Phase-2 config loader (`ai/config/phase2.yaml`) |
| `ai/features.py` | Nightly feature computation from session readings |
| `ai/classifier.py` | Trained model wrapper (`ai/models/rf_phase2.joblib`) |
| `ai/nightly_adapter.py` | Session-to-nightly-feature bridge |
| `ai/nightly.py` | Optional post-night CLI |
| `ai/recommend.py` | Post-night CLI + `recommendation_payload` / `latest_recommendation_for_patient` |
| `ai/session_loader.py` | Reads stored `readings` and the latest `sessions` row for a patient |
| `ai/demo.py` | Always-on demo publisher: synthetic band for `AI_DEMO_PATIENT_ID`, stored-session bands for other patients (`--all-patients`) |
| `ai/mqtt.py` | Broker publisher used by the AI module only |
| `ai/config/phase2.yaml` | Band boundaries and feature thresholds |
