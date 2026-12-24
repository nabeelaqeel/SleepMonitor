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
three in order.

```bash
# Local, print only (what the model says for a synthetic night)
.venv-dev/bin/python -m ai.demo --scenario apnea

# Local, publish to the host broker for one account
.venv-dev/bin/python -m ai.demo --scenario monitor --publish \
  --patient-id 00000000-0000-0000-0000-000000000002 --host localhost

# Local, one-shot fan-out to every role='patient' account in Postgres
# (needs DATABASE_URL in .env.development; --topic is invalid with --all-patients)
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
`role='patient'` `user_id` and publishes one QoS 1 retained message per patient
to `patient/<uuid>/recommendation` with payload `patientId` equal to that uuid
— covering the seeded `patient@sleep.com` and `patient2@sleep.com` accounts as
well as newly registered patients. A DB failure inside the loop logs and skips
the cycle; the next interval retries. The service reads `DATABASE_URL` from
`.env.development` (TEST: the `postgres` service on `:5432`; DEMO: the RDS
endpoint with `?sslmode=require`; see `docker-compose.aws.yml:6-15`, `:135-137`).
Manual runs can still target a single account with `--patient-id`. Drops of
~0.1 probability aside, the bands match the model's real behaviour for the
staged night.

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
| `ai/mqtt.py` | Broker publisher used by the AI module only |
| `ai/config/phase2.yaml` | Band boundaries and feature thresholds |
