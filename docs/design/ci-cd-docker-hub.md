# Design: CI/CD pipeline via Docker Hub (staging auto, production tag-gated)

Status: agreed with owner, 2026-11-29. Ready for `fyp-manager` scope check and
task breakdown.

## Decisions (owner, this discussion)

1. **Registry: Docker Hub, public image** (`nabeelaqeel/sleepmonitor`).
   GitHub repo is public; the image carries only code + the demo CSV
   (secrets are runtime-injected), so public is consistent and free.
2. **Branch model: long-lived `staging` + protected ~~`main`~~ `master`.**
   Amended 2026-11-30 (owner): the integration branch is the existing `master`,
   not `main` — no new branch, no default-branch rename. Day-to-day work lands
   on `staging`; `master` moves only via PR with the CI `test` check required
   before merge (GitHub branch protection, "require status checks").
3. **Staging deploys automatically on every push to `staging`.**
4. **Production deploys only on a pushed version tag** (`v*`): merging to
   main (now `master`, see Decisions §2) builds and pushes a candidate image
   but does NOT touch prod; `git push origin v1.4` ships it.
   Auto-deploy-on-main was considered and
   rejected for demo safety (a merge must never restart the broker mid-demo).
5. **Servers: one EC2 + one generic Ubuntu 24 cloud box** — both plain
   Ubuntu + Docker + SSH. GitHub-hosted runners deploy over SSH (key-only
   auth; EC2 SG must allow :22 from runner IPs — 0.0.0.0/0 accepted for FYP).
6. **Staging DB: TEST mode** (compose `--profile local-db` postgres
   container), already the default path in `deploy-update.sh`. No RDS for
   staging. Prod DB mode unchanged (TEST or DEMO/RDS per its own
   `.env.development`).
7. **Rollback = redeploy an older tag's prebuilt image.**

## Flow

```
push staging ─► Actions: pytest → build → push :staging-<sha>
              └► ssh staging: deploy-update.sh --image staging-<sha>   (auto)

PR staging→master (tests must pass to merge) ─► build → push :prod-<sha>
                                            (candidate only; prod untouched)

git push tag v1.4 ─► Actions: ssh prod: deploy-update.sh --image prod-<sha>
                     (sha = the tagged commit; image already in Docker Hub)

rollback ─► push a tag pointing at the old commit (redeploys :prod-<old-sha>);
            fallback stays the existing git path: deploy-update.sh --branch v1.3
```

The tag workflow selects by SHA, so the deployed image is bit-identical to the
one that passed tests at merge time. If a tagged commit was somehow never
built, the tag workflow builds it first, then deploys.

## Image tags

- `nabeelaqeel/sleepmonitor:staging-<sha>` (immutable, per push) + `:staging` (rolling)
- `nabeelaqeel/sleepmonitor:prod-<sha>` (immutable, per merge to `master`) + `:prod` (rolling)
- Anonymous pulls suffice on both servers (public image; a couple of pulls per
   day is far below Docker Hub per-IP rate limits). CI pushes with a Docker
   Hub access token stored as an Actions secret.

## File deltas (the ONLY code changes this design requires)

1. **`docker-compose.aws.yml`** — add one line to `x-python-common`:
   `image: ${SM_IMAGE:-sleep-monitor}:${SM_IMAGE_TAG:-local}`. Today's
   `up -d --build` path keeps working unchanged (the local build just gets
   that name); the CI path sets the tag and runs `compose pull` + `up -d`
   without `--build`.
2. **`deploy/deploy-update.sh`** — new `--image <tag>` mode: replaces the
   build step with `docker compose pull`, then `up -d`, then the EXISTING
   verification (container states, broker 3-layer proof, `/auth/login`
   round-trip) unchanged. Extend the `.deployment-role` guard: a
   `production` server refuses `staging-*` image tags, mirroring the
   existing branch refusal (with a `--force` one-shot override, same as
   today's `--force-branch`). The script still never creates or rotates
   secrets.
3. **`.github/workflows/ci.yml`** (new) — test job (pytest from `tests/`),
   build+push job (docker build/push, branch→tag mapping above), deploy job
   (ssh one-liner per the script's existing "CI seam" comment:
   `ssh <host> 'cd /opt/SleepMonitor && ./deploy/deploy-update.sh --image …'`).

Server one-time setup per box: `bootstrap.sh` as today, `.deployment-role`
file (`production` on the prod box; absent/staging on the other), and the CI
deploy key in `authorized_keys`.

## Invariants (what CI/CD must NOT change)

- Secrets stay server-local: `.env.development` and `mosquitto/passwd` are
  per-server, gitignored, generated once by `bootstrap.sh`. CI never sees,
  builds, or ships them. The image contains code + demo CSV only.
- Broker untouched: pinned `eclipse-mosquitto:2.1.2-alpine` + locked
  `mosquitto/mosquitto.conf` + server-local passwd. Not part of our image.
- Locked decisions (`publisher/tier_rules.py`, `benchmark/README.md`,
  `mosquitto/mosquitto.conf`) are not modified by any delta above.
- Local laptop dev flow (`docker-compose.yml`, native anonymous broker per
  `docs/RUN_TERMINAL.md`) and the mobile EAS/APK path are out of this
  pipeline's scope.
- Git-based deploy (`git pull` + `up -d --build`) remains a working fallback
  path on both servers.

## Open / deferred

- ~~Exact Docker Hub username and repo name.~~ Decided 2026-11-29:
  `nabeelaqeel/sleepmonitor` (set as the Actions variable `DOCKERHUB_REPO`).
- Whether prod server runs TEST or DEMO(RDS) mode — orthogonal to this
  design; decided per-session as today via `.env.development`.
- Docker Hub per-IP rate numbers should be sanity-checked against current
  docs.docker.com policy (design drafted without live web access); the
  conclusion (limits are a non-issue at this deploy frequency) holds under
  any published tier.
