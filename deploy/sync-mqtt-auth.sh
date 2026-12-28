#!/usr/bin/env bash
# =============================================================
# Sleep Monitor — sync Mosquitto passwd + acl from DB accounts
#
# Reads users (role, uuid, email) + doctor_patients links via psql (or
# docker exec sleep-postgres psql in local TEST), derives per-account
# credentials with api/mqtt_auth.py + MQTT_AUTH_SECRET, writes
# mosquitto/passwd + mosquitto/acl atomically (owner 1883, mode 600), then
# reloads sleep-broker (SIGHUP; compose restart fallback).
#
#   ./deploy/sync-mqtt-auth.sh              # sync + SIGHUP reload
#   ./deploy/sync-mqtt-auth.sh --dry-run    # counts + usernames only, no writes
#   ./deploy/sync-mqtt-auth.sh --no-reload  # write files, skip broker reload
#   ./deploy/sync-mqtt-auth.sh --help       # show this help
#
# Re-run after account/link changes or MQTT_AUTH_SECRET rotation. Never
# prints passwords.
# =============================================================
set -euo pipefail

ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
cd "$ROOT"

DRY=0
NO_RELOAD=0
while [ $# -gt 0 ]; do
  case "$1" in
    --dry-run) DRY=1 ;;
    --no-reload) NO_RELOAD=1 ;;
    -h|--help) sed -n '2,18p' "$0"; exit 0 ;;
    *) printf 'unknown flag: %s (see --help)\n' "$1" >&2; exit 2 ;;
  esac
  shift
done

say()  { printf '%s\n' "$*"; }
die()  { printf '✗ %s\n' "$*" >&2; exit 1; }

ENV_FILE="$ROOT/.env.development"
MOSQUITTO_DIR="$ROOT/mosquitto"
IMAGE="eclipse-mosquitto:2.1.2-alpine"

SECRET="${MQTT_AUTH_SECRET:-}"
if [ -z "$SECRET" ] && [ -f "$ENV_FILE" ]; then
  SECRET="$(sed -n 's/^MQTT_AUTH_SECRET=//p' "$ENV_FILE" | tail -n 1 | tr -d '\r')"
fi
[ -n "$SECRET" ] || die "MQTT_AUTH_SECRET is missing or empty in .env.development (or environment)"

DB_URL="${DATABASE_URL:-}"
if [ -z "$DB_URL" ] && [ -f "$ENV_FILE" ]; then
  DB_URL="$(sed -n 's/^DATABASE_URL=//p' "$ENV_FILE" | tail -n 1 | tr -d '\r')"
fi
[ -n "$DB_URL" ] || die "DATABASE_URL missing — check $ENV_FILE"

PY=""
if [ -x "$ROOT/.venv-dev/bin/python" ]; then
  PY="$ROOT/.venv-dev/bin/python"
elif command -v python3 >/dev/null 2>&1; then
  PY="$(command -v python3)"
else
  die "python3 not found — required for stdlib HMAC credential derivation"
fi

run_py() {
  PYTHONPATH="$ROOT${PYTHONPATH:+:$PYTHONPATH}" \
  MQTT_AUTH_SECRET="$SECRET" \
  SYNC_ROWS="${DB_ROWS:-}" \
  SM_DATABASE_URL="$DB_URL" \
    "$PY" - "$@" <<'PY'
import os
import shlex
import sys
from urllib.parse import parse_qs, unquote, urlsplit

from api.mqtt_auth import (
    acl_for_accounts,
    credentials_for_service,
    credentials_for_user,
    username_for_service,
    username_for_user,
)

SERVICES = ("ingest", "echo", "ai")


def normalise(ids):
    return sorted({str(v).strip().lower() for v in ids if str(v).strip()})


def parse_rows(raw):
    patients, doctors, admins, links = [], [], [], []
    for line in raw.splitlines():
        if not line:
            continue
        parts = line.split("\t")
        tag = parts[0]
        if tag == "U" and len(parts) >= 3:
            role, user_id = parts[1], parts[2]
            if role == "patient":
                patients.append(user_id)
            elif role == "doctor":
                doctors.append(user_id)
            elif role == "admin":
                admins.append(user_id)
            else:
                raise SystemExit(f"unexpected role in users table: {role!r}")
        elif tag == "L" and len(parts) >= 4:
            links.append((parts[2], parts[3]))
    return (
        normalise(patients),
        normalise(doctors),
        sorted({(d.strip().lower(), p.strip().lower()) for d, p in links if d and p}),
        normalise(admins),
    )


mode = sys.argv[1] if len(sys.argv) > 1 else ""

if mode == "url":
    raw_url = os.environ.get("SM_DATABASE_URL", "")
    parsed = urlsplit(raw_url)
    if parsed.scheme not in ("postgresql", "postgres"):
        raise SystemExit("DATABASE_URL must start with postgresql://")
    query = parse_qs(parsed.query)
    values = {
        "DB_ORIGINAL_HOST": parsed.hostname or "",
        "DB_HOST": parsed.hostname or "",
        "DB_PORT": str(parsed.port or 5432),
        "DB_USER": unquote(parsed.username or ""),
        "DB_NAME": unquote(parsed.path.lstrip("/")) or "sleep_monitor",
        "DB_PASSWORD": unquote(parsed.password or ""),
        "DB_SSLMODE": (query.get("sslmode") or [""])[0],
    }
    for key, value in values.items():
        print(f"{key}={shlex.quote(value)}")
elif mode in ("dry", "acl", "creds"):
    patients, doctors, links, admins = parse_rows(os.environ.get("SYNC_ROWS", ""))
    if mode == "dry":
        counts = (len(patients), len(doctors), len(links), len(admins), len(SERVICES))
        print("counts\t" + "\t".join(str(n) for n in counts))
        usernames = (
            [username_for_user("patient", u) for u in patients]
            + [username_for_user("doctor", u) for u in doctors]
            + [username_for_user("admin", u) for u in admins]
            + [username_for_service(s) for s in SERVICES]
        )
        for name in usernames:
            print(f"user\t{name}")
    elif mode == "acl":
        sys.stdout.write(acl_for_accounts(patients, doctors, links, admins))
    else:
        secret = os.environ.get("MQTT_AUTH_SECRET", "")
        if not secret:
            raise SystemExit("MQTT_AUTH_SECRET missing")
        for role, ids in (
            ("patient", patients),
            ("doctor", doctors),
            ("admin", admins),
        ):
            for user_id in ids:
                creds = credentials_for_user(role, user_id, secret)
                if not creds:
                    raise SystemExit(f"could not derive {role} credential")
                print(f"{creds['username']}\t{creds['password']}")
        for service in SERVICES:
            creds = credentials_for_service(service, secret)
            if not creds:
                raise SystemExit(f"could not derive {service} credential")
            print(f"{creds['username']}\t{creds['password']}")
else:
    raise SystemExit(f"unknown mode: {mode!r}")
PY
}

url_vars="$(run_py url)" || die "failed to parse DATABASE_URL"
eval "$url_vars"
DB_ORIGINAL_HOST="${DB_ORIGINAL_HOST:-}"
case "$DB_ORIGINAL_HOST" in
  postgres|localhost|127.0.0.1) DB_LOCAL_COMPOSE=1 ;;
  *) DB_LOCAL_COMPOSE=0 ;;
esac
if [ "$DB_HOST" = "postgres" ]; then
  DB_HOST="127.0.0.1"
fi
[ -n "$DB_HOST" ] || DB_HOST="localhost"

container_running() {
  local name="$1" names
  command -v docker >/dev/null 2>&1 || return 1
  names="$(docker ps --format '{{.Names}}' 2>/dev/null || true)"
  case $'\n'"$names"$'\n' in
    *$'\n'"$name"$'\n'*) return 0 ;;
    *) return 1 ;;
  esac
}

docker_postgres_running() {
  container_running sleep-postgres
}

query_db() {
  local sql="$1" out=""
  if command -v psql >/dev/null 2>&1; then
    if out="$(PGPASSWORD="$DB_PASSWORD" PGSSLMODE="${DB_SSLMODE:-prefer}" \
        psql -w -X -A -t -F $'\t' -v ON_ERROR_STOP=1 \
        -h "$DB_HOST" -p "$DB_PORT" -U "$DB_USER" -d "$DB_NAME" \
        -c "$sql")"; then
      printf '%s\n' "$out"
      return 0
    fi
    if [ "$DB_LOCAL_COMPOSE" = 1 ] && [ "$DRY" != 1 ] && docker_postgres_running; then
      : # fall through to the local TEST container below
    else
      printf '✗ psql query failed against %s:%s/%s\n' "$DB_HOST" "$DB_PORT" "$DB_NAME" >&2
      return 1
    fi
  fi
  if [ "$DB_LOCAL_COMPOSE" = 1 ] && [ "$DRY" != 1 ] && docker_postgres_running; then
    if out="$(docker exec -i sleep-postgres psql -w -X -A -t -F $'\t' \
        -v ON_ERROR_STOP=1 -U "$DB_USER" -d "$DB_NAME" -c "$sql" 2>&1)"; then
      printf '%s\n' "$out"
      return 0
    fi
    printf '✗ docker exec psql failed: %s\n' "$out" >&2
    return 1
  fi
  if [ "$DRY" = 1 ]; then
    printf '✗ psql unavailable — --dry-run makes no docker calls; install postgresql-client\n' >&2
  else
    printf '✗ could not query database (psql unavailable and no sleep-postgres container)\n' >&2
  fi
  return 1
}

SQL="SELECT 'U', role::text, user_id::text, email FROM users WHERE role IN ('patient', 'doctor', 'admin') UNION ALL SELECT 'L', '', doctor_id::text, patient_id::text FROM doctor_patients"
DB_ROWS="$(query_db "$SQL")" || die "could not read users + doctor_patients from database"

if [ "$DRY" = 1 ]; then
  dry_lines="$(run_py dry)" || die "failed to derive account usernames"
  while IFS=$'\t' read -r kind a b c d e; do
    case "$kind" in
      counts)
        say "[dry-run] counts: patients=$a doctors=$b links=$c admins=$d services=$e accounts=$((a + b + d + e))"
        ;;
      user) say "[dry-run] username: $a" ;;
    esac
  done <<< "$dry_lines"
  exit 0
fi

[ -d "$MOSQUITTO_DIR" ] || die "mosquitto/ directory missing — not inside a full clone"
command -v docker >/dev/null 2>&1 || die "docker missing — required to run mosquitto_passwd ($IMAGE)"

tmpdir="$(mktemp -d "$MOSQUITTO_DIR/.sync-mqtt-auth.XXXXXX")"
# shellcheck disable=SC2329 # invoked indirectly via EXIT trap
cleanup() {
  if [ -n "${tmpdir:-}" ]; then
    rm -rf "$tmpdir"
  fi
}
trap cleanup EXIT
tmpbase="$(basename "$tmpdir")"
container_tmp="/mosquitto/config/$tmpbase"
container_passwd="$container_tmp/passwd"

if ! (umask 077; run_py acl > "$tmpdir/acl"); then
  die "failed to generate mosquitto/acl"
fi

if ! run_py creds | {
  first=1
  while IFS=$'\t' read -r user pass; do
    [ -n "$user" ] || continue
    args=(mosquitto_passwd "$container_passwd" "$user")
    if [ "$first" = 1 ]; then
      args=(mosquitto_passwd -c "$container_passwd" "$user")
    fi
    # mosquitto_passwd prompts on stdin; keeps the derived password out of
    # container argv and docker inspect.
    if ! printf '%s\n%s\n' "$pass" "$pass" | docker run --rm -i \
        -v "$MOSQUITTO_DIR:/mosquitto/config" "$IMAGE" "${args[@]}" \
        >/dev/null 2>&1; then
      printf '✗ mosquitto_passwd failed for %s\n' "$user" >&2
      exit 1
    fi
    first=0
  done
}; then
  die "failed to build mosquitto/passwd"
fi
[ -s "$tmpdir/passwd" ] || die "mosquitto_passwd produced no passwd file"

if ! docker run --rm -v "$MOSQUITTO_DIR:/mosquitto/config" "$IMAGE" \
    sh -c 'chown 1883:1883 "$1" "$2" && chmod 600 "$1" "$2"' sh \
    "$container_passwd" "$container_tmp/acl" >/dev/null; then
  die "failed to set owner/mode on generated broker auth files"
fi

mv "$tmpdir/passwd" "$MOSQUITTO_DIR/passwd"
mv "$tmpdir/acl" "$MOSQUITTO_DIR/acl"
rm -rf "$tmpdir"
tmpdir=""
say "✔ wrote mosquitto/passwd + mosquitto/acl (owner 1883, mode 600)"

if [ "$NO_RELOAD" = 1 ]; then
  say "── reload skipped (--no-reload): reload sleep-broker to pick up the new files"
  exit 0
fi

if container_running sleep-broker; then
  # Verified on eclipse-mosquitto:2.1.2-alpine: SIGHUP reloads both files.
  if docker kill -s HUP sleep-broker >/dev/null 2>&1; then
    say "✔ reloaded sleep-broker (SIGHUP)"
    exit 0
  fi
  say "⚠ SIGHUP failed — falling back to compose restart broker"
  if docker compose -f docker-compose.aws.yml --env-file .env.development \
      restart broker >/dev/null; then
    say "✔ restarted sleep-broker (compose fallback)"
    exit 0
  fi
  die "broker reload failed — restart sleep-broker manually"
fi
die "broker container sleep-broker is not running — start the stack or rerun with --no-reload"
