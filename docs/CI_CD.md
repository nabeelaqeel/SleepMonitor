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
                          └► ssh staging: deploy-update.sh --image …:staging-<sha>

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
  `deploy-production`'s `if:` (ci.yml:278) — a merge can never restart the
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
  just built (ci.yml:267, 288) — and the server pulls that tag with no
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

1. `./deploy/bootstrap.sh` as today — generates `.env.development` and
   `mosquitto/passwd` once, both gitignored.
2. Checkout at `/opt/SleepMonitor` (the deploy one-liner `cd`s there,
   ci.yml:271, 292).
3. `.deployment-role` file in the repo root: `production` on the prod box;
   absent (or any other value) on staging — only `production` restricts
   (deploy-update.sh:204-209, 227-230).
4. CI deploy key's public half in the `STAGING_HOST`/`PROD_HOST` user's
   `authorized_keys` (key-only auth).
5. EC2 SG allows :22 from GitHub runner IPs; `0.0.0.0/0` accepted for FYP
   (design decision 5).

## Deploy-time behavior

The CI seam is one line (deploy-update.sh:32-33), unchanged from the script's
original design:

```bash
ssh <host> 'cd /opt/SleepMonitor && ./deploy/deploy-update.sh --image <tag>'
```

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
- mode-aware as ever: TEST waits up to 60 s for `sleep-postgres [healthy]`
  before verifying.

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

- Secrets stay server-local: `.env.development` and `mosquitto/passwd` are
  per-server, gitignored, bootstrap-generated. CI never sees, builds, or
  ships them — no build args are passed; the image is code + demo CSV only
  (ci.yml:22-26).
- Broker untouched: pinned `eclipse-mosquitto:2.1.2-alpine` with the locked
  `mosquitto/mosquitto.conf` and server-local passwd; not part of our image
  and never touched by the workflow.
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
