#!/usr/bin/env bash
# Multi-watch launcher: starts one detached publisher container per entry in
# deploy/watches.conf (line format documented there). Non-baked CSVs stay on
# the host (design decision 9: Garmin nights are never in the image) and are
# bind-mounted read-only at /data/watch.csv for that container run.
set -euo pipefail

ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
cd "$ROOT"

CONF="$ROOT/deploy/watches.conf"
BAKED_CSV="data/sleep_data_realistic.csv"
CONTAINER_PREFIX="sleep-pub-"
DEVICE_RE='^[A-Za-z0-9][A-Za-z0-9._-]*$'
UUID_RE='^[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{12}$'

DRY=0
FORCE=0
ALL=0
DEVICE=""

usage() {
  cat <<'EOF'
Sleep Monitor — start simulated watch publisher container(s)

Usage:
  ./deploy/watch-up.sh [--dry-run] [--force] <device_id>
  ./deploy/watch-up.sh [--dry-run] [--force] --all

Starts one detached container per watch from deploy/watches.conf, named
sleep-pub-<device_id>, on the docker-compose.aws.yml stack (compose network):

  docker compose -f docker-compose.aws.yml --env-file .env.development run
    -d --name sleep-pub-<device_id>
    -e PATIENT_ID=... -e DEVICE_ID=... -e CSV_PATH=... -e LOOP_CSV=...
    [-e PUBLISH_INTERVAL=...] [-v <host csv>:/data/watch.csv:ro] publisher

CSV paths: data/sleep_data_realistic.csv is baked into the image (no mount);
any other path must exist on the host (relative to the repo root, or absolute)
and is bind-mounted read-only at /data/watch.csv. Missing CSVs abort the whole
invocation before any container starts.

Options:
  --all      start every watch listed in deploy/watches.conf
  --dry-run  print the exact commands without running them (no docker calls)
  --force    remove an existing sleep-pub-<device_id> container and recreate it
             (without --force an existing container is reported and skipped)
  -h, --help show this help

Stop watches with ./deploy/watch-down.sh.
EOF
}

say() { printf '%s\n' "$*"; }
die() { printf '\n✗ %s\n' "$*" >&2; exit 1; }

while [ $# -gt 0 ]; do
  case "$1" in
    --dry-run) DRY=1 ;;
    --force)   FORCE=1 ;;
    --all)     ALL=1 ;;
    -h|--help) usage; exit 0 ;;
    -*) printf 'unknown flag: %s (see --help)\n' "$1" >&2; exit 2 ;;
    *)
      if [ -n "$DEVICE" ]; then
        printf 'only one device_id can be given (got %s and %s)\n' "$DEVICE" "$1" >&2
        exit 2
      fi
      DEVICE="$1" ;;
  esac
  shift
done

if [ "$ALL" = 1 ] && [ -n "$DEVICE" ]; then
  printf '%s\n' "--all and <device_id> are mutually exclusive" >&2
  exit 2
fi
if [ "$ALL" = 0 ] && [ -z "$DEVICE" ]; then
  usage >&2
  exit 2
fi

[ -f "$CONF" ] || die "config not found: deploy/watches.conf"
[ -f "$ROOT/docker-compose.aws.yml" ] || die "docker-compose.aws.yml missing — deploy/watch-up.sh must run from the repo clone"
if [ "$DRY" = 0 ] && [ ! -f "$ROOT/.env.development" ]; then
  die ".env.development missing — compose needs it (run ./deploy/bootstrap.sh on a fresh server)"
fi

trim() {
  local s="$1"
  s="${s#"${s%%[![:space:]]*}"}"
  s="${s%"${s##*[![:space:]]}"}"
  printf '%s' "$s"
}

W_DEV=()
W_PAT=()
W_CSV=()
W_LOOP=()
W_INT=()
declare -A seen_dev=()
declare -A seen_pat=()

lineno=0
while IFS= read -r line || [ -n "$line" ]; do
  lineno=$((lineno + 1))
  line="${line%$'\r'}"
  [[ "$line" =~ ^[[:space:]]*(#|$) ]] && continue

  IFS='|' read -r f_dev f_pat f_csv f_loop f_int f_extra <<<"$line"
  f_dev="$(trim "$f_dev")"
  f_pat="$(trim "$f_pat")"
  f_csv="$(trim "$f_csv")"
  f_loop="$(trim "$f_loop")"
  f_int="$(trim "$f_int")"
  f_extra="$(trim "${f_extra:-}")"

  if [ -n "$f_extra" ]; then
    die "deploy/watches.conf:$lineno: too many fields (expected: device_id | patient_id | csv | loop | [interval])"
  fi
  if ! [[ "$f_dev" =~ $DEVICE_RE ]]; then
    die "deploy/watches.conf:$lineno: invalid device_id '$f_dev' (letters, digits, . _ -, starting with a letter or digit)"
  fi
  if [ -n "${seen_dev[$f_dev]:-}" ]; then
    die "deploy/watches.conf:$lineno: duplicate device_id '$f_dev' (first at line ${seen_dev[$f_dev]})"
  fi
  if ! [[ "$f_pat" =~ $UUID_RE ]]; then
    die "deploy/watches.conf:$lineno: patient_id '$f_pat' is not a UUID (expected the app account's user id)"
  fi
  if [ -n "${seen_pat[${f_pat,,}]:-}" ]; then
    die "deploy/watches.conf:$lineno: duplicate patient_id '$f_pat' (first at line ${seen_pat[${f_pat,,}]}) — concurrent publishers would share MQTT client id sleep-publisher-$f_pat"
  fi
  if [ -z "$f_csv" ]; then
    die "deploy/watches.conf:$lineno: empty csv path"
  fi
  case "${f_loop,,}" in
    true|false) f_loop="${f_loop,,}" ;;
    *) die "deploy/watches.conf:$lineno: loop must be true or false (got '$f_loop')" ;;
  esac
  if [ -n "$f_int" ] && ! [[ "$f_int" =~ ^[0-9]+([.][0-9]+)?$ ]]; then
    die "deploy/watches.conf:$lineno: interval must be a number of seconds (got '$f_int')"
  fi

  seen_dev[$f_dev]="$lineno"
  seen_pat[${f_pat,,}]="$lineno"
  W_DEV+=("$f_dev")
  W_PAT+=("$f_pat")
  W_CSV+=("$f_csv")
  W_LOOP+=("$f_loop")
  W_INT+=("$f_int")
done < "$CONF"

[ "${#W_DEV[@]}" -gt 0 ] || die "deploy/watches.conf has no watch entries"

selected=()
if [ "$ALL" = 1 ]; then
  for i in "${!W_DEV[@]}"; do selected+=("$i"); done
else
  idx=""
  for i in "${!W_DEV[@]}"; do
    if [ "${W_DEV[$i]}" = "$DEVICE" ]; then idx="$i"; break; fi
  done
  [ -n "$idx" ] || die "unknown watch '$DEVICE' — configured: ${W_DEV[*]} (see deploy/watches.conf)"
  selected+=("$idx")
fi

# Resolve every selected CSV before starting anything: a missing replay file
# must abort the whole invocation, not leave a half-started demo.
declare -a RES_CSV=()
declare -a RES_MOUNT=()
for i in "${selected[@]}"; do
  csv="${W_CSV[$i]}"
  dev="${W_DEV[$i]}"
  if [ "$csv" = "$BAKED_CSV" ]; then
    RES_CSV[i]="$BAKED_CSV"
    RES_MOUNT[i]=""
    continue
  fi
  case "$csv" in
    /*) host_csv="$csv" ;;
    *)  host_csv="$ROOT/$csv" ;;
  esac
  if [ ! -f "$host_csv" ]; then
    die "watch '$dev': CSV not found: $csv (looked for $host_csv).
  Non-baked CSVs are host-local (Garmin nights are gitignored, never in the image):
  copy the file there, or point the watch at an existing path in deploy/watches.conf."
  fi
  if [ ! -r "$host_csv" ]; then
    die "watch '$dev': CSV not readable: $host_csv"
  fi
  RES_CSV[i]="/data/watch.csv"
  RES_MOUNT[i]="$host_csv:/data/watch.csv:ro"
done

for i in "${selected[@]}"; do
  dev="${W_DEV[$i]}"
  cname="${CONTAINER_PREFIX}${dev}"

  if [ "$FORCE" = 1 ]; then
    if [ "$DRY" = 1 ]; then
      say "[dry-run] docker rm -f $cname (if it exists)"
    else
      status="$(docker container inspect --format '{{.State.Status}}' "$cname" 2>/dev/null || true)"
      if [ -n "$status" ]; then
        docker rm -f "$cname" >/dev/null
        say "removed existing $cname (was $status)"
      fi
    fi
  elif [ "$DRY" = 0 ]; then
    status="$(docker container inspect --format '{{.State.Status}}' "$cname" 2>/dev/null || true)"
    if [ -n "$status" ]; then
      say "⚠ $cname already exists ($status) — skipping (use --force to recreate)"
      continue
    fi
  fi

  cmd=(docker compose -f docker-compose.aws.yml --env-file .env.development run -d
       --name "$cname"
       -e "PATIENT_ID=${W_PAT[$i]}"
       -e "DEVICE_ID=$dev"
       -e "CSV_PATH=${RES_CSV[$i]}"
       -e "LOOP_CSV=${W_LOOP[$i]}")
  if [ -n "${W_INT[$i]}" ]; then
    cmd+=(-e "PUBLISH_INTERVAL=${W_INT[$i]}")
  fi
  if [ -n "${RES_MOUNT[$i]}" ]; then
    cmd+=(-v "${RES_MOUNT[$i]}")
  fi
  cmd+=(publisher)

  if [ "$DRY" = 1 ]; then
    say "[dry-run] ${cmd[*]}"
  else
    say "── starting $cname ($dev → ${W_CSV[$i]}, loop=${W_LOOP[$i]})"
    "${cmd[@]}" >/dev/null || die "docker compose run failed for $cname"
    say "✔ $cname started"
  fi
done
