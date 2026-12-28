# CI/CD Runbook — Docker Hub (staging auto, production tag-gated)

The implemented pipeline behind `.github/workflows/ci.yml`. This documents
what runs today, not just the agreed design
([`design/ci-cd-docker-hub.md`](design/ci-cd-docker-hub.md), 2026-11-29).
Local dev (`docker-compose.yml`), the mobile EAS/APK path, and the git-based
deploy are unchanged — see [Invariants](#invariants).

## Flow

Three deploy-bearing paths; a PR never deploys anything.

```text
push staging ─► checks → test → build-push ─► deploy-staging (auto)
                          push :staging-<sha> + :staging
                          └► ssh staging: sync checkout (staging) + garmin-worker-setup.sh
                             then deploy-update.sh --image …:staging-<sha>

PR staging→master ─► checks → test → docker-image (build only, push: false)
                   test is the required status check; registry secrets untouched

push master ─► checks → test → build-push         (candidate ONLY)
              push :prod-<sha> + :prod — no deploy job matches refs/heads/master

push tag v1.4 ─► checks → test → build-push ─► deploy-production
                  push :prod-<sha-of-tag> + :prod
                  └► ssh prod: deploy-update.sh --image …:prod-<sha>
```

- A tagged commit that was somehow never built at merge time is built by the
  tag workflow first, then deployed — the tag path never assumes the image
  already exists.
- `concurrency: ci-<ref>` with `cancel-in-progress` (ci.yml:55): two rapid
  pushes to the same ref cannot race two deploys; the newest sha wins.
- A `master` merge is a push with ref `refs/heads/master` and never matches
  `deploy-production`'s `if:` (ci.yml:294) — a merge can never restart the
  prod broker mid-demo.

## Image tags

| Tag | Kind | Written by |
|---|---|---|
| `<repo>:staging-<sha7>` | immutable, per push | push to `staging` |
| `<repo>:staging` | rolling | same push |
| `<repo>:prod-<sha7>` | immutable, per merge/tag | push to `master` or tag `v*` |
| `<repo>:prod` | rolling | same push |

- `<sha7>` is `git rev-parse --short=7 HEAD` (ci.yml:221), not `GITHUB_SHA`:
  an annotated tag resolves at checkout to the tagged *commit*, so the image
  label is the commit's sha either way.
- Both deploy jobs pass `deploy-tag` — the exact `prod-<sha7>`/`staging-<sha7>`
  just built (ci.yml:267, 304) — and the server pulls that tag with no
  rebuild, so the image that runs is bit-identical to the one that passed
  `test` at that sha.
- PRs never touch registry secrets: `build-push` is push-event-only
  (ci.yml:199); PRs get `docker-image` with `push: false` (ci.yml:171, 186).
  Fork PRs could not see the secrets anyway.

## Owner setup (GitHub, one-time)

| Setting | Value |
|---|---|
| Actions variable `DOCKERHUB_REPO` | `nabeelaqeel/sleepmonitor` |
| Secret `DOCKERHUB_USERNAME` | Docker Hub user |
| Secret `DOCKERHUB_TOKEN` | Docker Hub access token, push scope |
| Secret `STAGING_HOST` | plain `user@host` |
| Secret `PROD_HOST` | plain `user@host` |
| Secret `DEPLOY_SSH_KEY` | private key for that user; public half in both servers' `authorized_keys` |

Branch protection: `master` requires a PR and the required status check `test`
(the job id at ci.yml:122 — required because it always reports, even on a
docs-only diff). Protecting `staging` (no direct pushes) is optional — the
owner currently pushes to `staging` directly, which is fine for the FYP flow.

## Server setup (one-time per box)

1. `./deploy/bootstrap.sh` as today — generates `.env.development`
   (including `MQTT_AUTH_SECRET` and `GARMIN_KEY_ENC_KEY`), then runs
   `deploy/sync-mqtt-auth.sh --no-reload` to build the server-local
   `mosquitto/passwd` + `mosquitto/acl` from the DB's `users` +
   `doctor_patients` before the locked broker's first start. All three files
   are gitignored.
2. Checkout at `/opt/SleepMonitor` (the deploy one-liner `cd`s there,
   ci.yml:274, 308).
3. `.deployment-role` file in the repo root: `production` on the prod box;
   absent (or any other value) on staging — only `production` restricts
   (deploy-update.sh:204-209, 227-230).
4. CI deploy key's public half in the `STAGING_HOST`/`PROD_HOST` user's
   `authorized_keys` (key-only auth).
5. EC2 SG allows :22 from GitHub runner IPs; `0.0.0.0/0` accepted for FYP
   (design decision 5).
6. **Staging host only — checkout sync + Garmin worker requirements:** the
   deploy user's `/opt/SleepMonitor` checkout must be a git clone of the repo
   on branch `staging` with pull access to GitHub (the `deploy-staging` job
   runs `git fetch --all --prune && git checkout staging && git pull --ff-only`
   on every push, ci.yml:276). The host also needs `python3` (with
   `python3-venv`), `crontab` (cron), `flock` (util-linux, used by both
   managed cron lines, `deploy/garmin-worker-setup.sh:43-44`), `sha256sum`
   (coreutils), and outbound HTTPS to `bootstrap.pypa.io` for the get-pip.py
   pip bootstrap when a venv has no pip (`deploy/garmin-worker-setup.sh:108-141`;
   preflight checks at `:92-95,159-168`). The script installs both requirement
   sets (`api/requirements.txt` + `publisher/requirements.txt`) into
   `.venv-dev` with `pip`; the worker also runs `publisher/publisher.py` as a
   subprocess, so publisher deps are required on the host venv too. The
   host-run worker rewrites compose-only service names before use —
   `DATABASE_URL` host `postgres` → `127.0.0.1`
   (`garmin/patient_job.py:166-185,580-596`) and
   the publisher subprocess's `MQTT_HOST` `broker`/`mosquitto`/empty →
   `127.0.0.1` (`garmin/patient_job.py:158-163,304`); explicit hosts pass
   through — so the synced `.env.development` can keep the compose values
   while the host reaches published TEST Postgres `127.0.0.1:5432` and broker
   `127.0.0.1:1883` (without it: `[Errno -3] Temporary failure in name
   resolution` ×10 → `publish_failed`). The
   script writes logs under the repo-local `logs/garmin-worker.log` (`logs/`
   gitignored, `.gitignore:62-63` — the deploy user cannot write `/var/log`).
   The script is run by the deploy job itself;
   `./deploy/garmin-worker-setup.sh [--dry-run]` is only needed
   for one-off repair/onboarding.

**Existing server upgrade to pilot hardening** (no CI step does this):

1. Pull the branch, run `./deploy/bootstrap.sh` — on an existing
   `.env.development` it appends the generated `MQTT_AUTH_SECRET` +
   `GARMIN_KEY_ENC_KEY` (`deploy/bootstrap.sh:78-107`), comments out legacy
   shared-broker override lines (`MQTT_USER=sm` / `MQTT_PASSWORD=…`; the old
   `sm` user is gone from the synced passwd and an active override wins over
   derived credentials, so services fail with `client is not currently
   connected`; `deploy/bootstrap.sh:108-126`) and, since `mosquitto/acl` does
   not exist yet, syncs `mosquitto/passwd` + `mosquitto/acl` from the local
   TEST Postgres (`deploy/bootstrap.sh:304-340`).
2. Deploy/recreate the services so the API, ingest, publisher and echo
   containers inherit the two new env keys — `bootstrap.sh` already restarts a
   running `sleep-broker` and runs `deploy-update.sh --skip-pull`
   (`deploy/bootstrap.sh:363-386`); if the sync ran separately or you edited
   `.env.development` by hand (comment/remove legacy `MQTT_USER`/`MQTT_PASSWORD`
   overrides), re-run `./deploy/deploy-update.sh --image <tag>` or
   `up -d --force-recreate api ingest publisher echo` afterwards.
3. Confirm one login returns a non-null `mqtt` credential block; if not, the
   API container did not pick up `MQTT_AUTH_SECRET`.

**Ongoing onboarding sync (manual, outside demo minutes):** the broker auth
files are static DB snapshots. After `/auth/register`, `/auth/google` first
sign-in, `/admin/users`, account deletion or `/auth/link-doctor` changes, run
`./deploy/sync-mqtt-auth.sh` — it regenerates both files atomically, sets
owner 1883:1883 / mode 600 and reloads `sleep-broker` via SIGHUP with a
compose-restart fallback (`deploy/sync-mqtt-auth.sh:299-324`). `--dry-run`
prints counts/usernames only; `--no-reload` writes without touching the
broker. The reload may briefly disrupt live traffic.

## Deploy-time behavior

The production CI seam is still one line (deploy-update.sh:32-33), unchanged
from the script's original design; staging prepends a checkout sync and the
Garmin worker setup (below):

```bash
ssh <host> 'cd /opt/SleepMonitor && ./deploy/deploy-update.sh --image <tag>'
```

### Staging pre-deploy: checkout sync + Garmin worker setup (`deploy-staging` only)

The `deploy-staging` ssh step runs a remote script over stdin
(`bash -s -- '$IMAGE'`, ci.yml:270-287) instead of that single line:

1. `cd /opt/SleepMonitor` (ci.yml:274).
2. **Checkout sync:** `git fetch --all --prune && git checkout staging &&
   git pull --ff-only` (ci.yml:276). The image still comes from Docker Hub —
   the host checkout is synced only so the host-side scripts
   (`deploy/deploy-update.sh`, `deploy/garmin-worker-setup.sh`) and the
   repo-local cron/log paths match the deployed commit.
3. **Worker setup (sync ok, script executable):** runs
   `./deploy/garmin-worker-setup.sh` (ci.yml:277-279). Failure fails the job
   before the image deploy (`|| exit 1`, ci.yml:279) — a misconfigured Garmin
   worker is surfaced rather than silently tolerated, and the new image is
   not deployed. A missing/non-executable script warns and skips setup
   (ci.yml:280-282).
4. **Sync failure:** warning, setup skipped, and the prebuilt image still
   deploys (ci.yml:283-285) — a git problem on the host never leaves staging
   on the old image.
5. **Image deploy:** `./deploy/deploy-update.sh --image "$IMAGE"`
   (ci.yml:286) exactly as documented below.

What `deploy/garmin-worker-setup.sh` does (idempotent, `--dry-run` /
`--help` at `:10-21`):

- **Venv:** `.venv-dev/bin/python` present or created with `python3 -m venv`
  (`:143-157`).
- **Pip:** present, or bootstrapped from `https://bootstrap.pypa.io/get-pip.py`
  (curl, python urllib fallback; `:108-141`).
- **Deps:** runs `.venv-dev/bin/python -m pip install -q -r
  api/requirements.txt -r publisher/requirements.txt` when api imports
  (`psycopg2`, `cryptography`) or publisher imports (`paho.mqtt.client`,
  `pandas`, `numpy`, `dotenv` — `patient_job.py` runs `publisher.py` as a
  subprocess) fail, or the sha256 marker `.venv-dev/.garmin-worker-reqs.sha256`
  (digest over both files) does not match the current `api/requirements.txt`
  + `publisher/requirements.txt` (`:37-39,97,170-198`). Missing publisher
  deps surface as `publish_failed` in the job log
  (`ModuleNotFoundError: No module named 'paho'`).
- **Logs dir:** creates repo-local `logs/` (`:205-209`; gitignored,
  `.gitignore:62-63`; Ubuntu deploy users cannot write `/var/log`).
- **Crontab:** removes prior lines containing `garmin.patient_job` or the
  managed comment, renders the managed block with absolute ROOT, and writes
  it only if changed (`cmp -s`; `:80-86,200-227`). The two lines are the
  every-minute `--queued` worker with `flock -n /tmp/garmin-job.lock` and the
  `--all` sweep at 07:17, 09:17 and 12:17 `Asia/Kuala_Lumpur` (three morning
  retries for late Garmin cloud syncs), each also under
  `flock -n /tmp/garmin-job.lock`; the script converts the MYT hours to
  server-local cron hours from `date +%z` — a UTC box gets `17 23,1,4 * * *`,
  an MYT server `17 7,9,12 * * *`, and fractional-hour server offsets are
  rejected (`:43-78`). Both lines use `--date
  "$(TZ=Asia/Kuala_Lumpur date +\%F)"` and redirect to
  `logs/garmin-worker.log` (`:42-44`). `--all` selects only due rows:
  `list_due_keys(night)` filters `status='active' AND (last_fetch_night IS
  DISTINCT FROM <night> OR last_fetch_status IS DISTINCT FROM 'ok')`
  (`garmin/patient_job.py:70-71,207-223,607-608`), so retries skip patients
  already `ok` for the date and retry `no_data`/failures/other nights; no due
  rows prints `no due garmin_keys rows for <night> — nothing to do` and exits
  0 (`:613-618`). `--queued` and `--patient-id` are unchanged.

`deploy-production` is unchanged: no checkout sync, no worker setup — the
single-line ssh call (ci.yml:307-308).

On the server, `--image` (deploy-update.sh:16-25):

- splits the value into `SM_IMAGE`/`SM_IMAGE_TAG` (a bare value is a tag on
  the default repo), exports them, and runs
  `docker compose -f docker-compose.aws.yml --env-file .env.development pull`
  then `up -d` — **no build** (deploy-update.sh:297-307). Compose interpolates
  `image: ${SM_IMAGE:-sleep-monitor}:${SM_IMAGE_TAG:-local}`
  (docker-compose.aws.yml:40).
- skips the git step entirely — the working tree is irrelevant to a prebuilt
  deploy (deploy-update.sh:243-249).
- runs the full existing verification unchanged: container states, the
  3-layer broker proof, and the `/auth/login` round-trip
  (deploy-update.sh:316; `verify_broker` at 407, `login_roundtrip` at 486).
  The broker proof taps the namespaced `patient/+/sleep/#` topic with a
  `svc-ingest` credential derived from `MQTT_AUTH_SECRET` (explicit
  `MQTT_USER`/`MQTT_PASSWORD` override wins; anonymous only if neither is
  set) — `deploy/deploy-update.sh:395-440,499-525` — and feeds the credential
  to `mosquitto_sub` via stdin, never argv.
- mode-aware as ever: TEST waits up to 60 s for `sleep-postgres [healthy]`
  before verifying. The deploy does **not** run `sync-mqtt-auth.sh`: account /
  link changes and secret rotations are operator steps (see "Ongoing onboarding
  sync" above).

`image_role_guard` (deploy-update.sh:225-240): a server marked `production`
refuses `staging-*` image tags — `prod-<sha>` (including a `prod-<old-sha>`
rollback) is the production shape. `--force-image` is the one-shot override
(same semantics as `--force-branch`; alone it is a warned no-op). The script
still never creates or rotates secrets.

## Rollback

```bash
# primary: tag the old commit — redeploys :prod-<old-sha> (building it if absent)
git tag v1.3.1 <old-commit> && git push origin v1.3.1

# fallback: the git path still works (detached-HEAD checkout + up -d --build)
ssh <host> 'cd /opt/SleepMonitor && ./deploy/deploy-update.sh --branch v1.3'
```

## Invariants

- Secrets stay server-local: `.env.development` (incl. `MQTT_AUTH_SECRET` +
  `GARMIN_KEY_ENC_KEY`) and the generated `mosquitto/passwd` + `mosquitto/acl`
  are per-server, gitignored, bootstrap/sync-generated. CI never sees, builds,
  or ships them — no build args are passed; the image is code + demo CSV +
  the tracked AI demo model only (ci.yml:22-26).
- Broker untouched by CI: pinned `eclipse-mosquitto:2.1.2-alpine` with the
  locked `mosquitto/mosquitto.conf` (approved amendment: `acl_file` at
  `mosquitto/mosquitto.conf:25-26`) and server-local passwd/acl; not part of
  our image and never touched by the workflow.
- Locked decisions (`publisher/tier_rules.py`, `benchmark/README.md`,
  `mosquitto/mosquitto.conf`) are modified by no CI path.
- Git-based deploy (`git pull`/`--branch` + `up -d --build`) remains a
  working fallback on both servers.

## Deferred / decisions

- Staging DB stays TEST mode (compose `--profile local-db` postgres, no RDS)
  — the default path in `deploy-update.sh`.
- Prod DB mode (TEST vs DEMO/RDS) is orthogonal to the pipeline: decided
  per-session via `.env.development`, as today.

## Docker Hub rate limits (non-issue, verified)

Per docs.docker.com/docker-hub/usage/pulls (checked 2026-11-29): anonymous
pulls are limited to **100 per 6 hours per IPv4 address** (or IPv6 /64);
authenticated Personal is 200; paid tiers unlimited. A deploy is one
`docker compose pull` from the server's own IP — the app image plus the
pinned broker manifest, so ~2 pulls — a few times per day at the very
busiest. That is two orders of magnitude below the anonymous tier. CI pushes
authenticate with `DOCKERHUB_TOKEN` and pushes do not count against pull
limits. The docs' numbers have changed before; if a pull is ever refused,
check the `ratelimit-remaining` response header before assuming a policy
shift.
