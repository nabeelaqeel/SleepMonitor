#!/usr/bin/env bash
# Prepare the host checkout for the Garmin queued worker: .venv-dev (python + pip +
# api/requirements.txt + publisher/requirements.txt) and the per-user crontab entries.
set -euo pipefail

ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
cd "$ROOT"

DRY_RUN=0
usage() {
  cat <<'EOF'
Usage: deploy/garmin-worker-setup.sh [--dry-run] [--help]

Ensures .venv-dev has python, pip and api+publisher requirements installed, then
idempotently installs the managed Garmin patient_job cron entries for the
current user.

  --dry-run   show planned venv/deps/cron actions without changing anything
  -h, --help  show this help
EOF
}

while [ $# -gt 0 ]; do
  case "$1" in
    --dry-run) DRY_RUN=1 ;;
    -h|--help) usage; exit 0 ;;
    *) echo "unknown flag: $1 (see --help)" >&2; exit 2 ;;
  esac
  shift
done

say() { printf '%s\n' "$*"; }
die() { printf '✗ %s\n' "$*" >&2; exit 1; }

VENV="$ROOT/.venv-dev"
PY="$VENV/bin/python"
MARKER="$VENV/.garmin-worker-reqs.sha256"
REQS_API="$ROOT/api/requirements.txt"
REQS_PUB="$ROOT/publisher/requirements.txt"
LOGS="$ROOT/logs"

CRON_COMMENT='# SleepMonitor Garmin worker — managed by deploy/garmin-worker-setup.sh'
CRON_QUEUED_TMPL='* * * * * cd @ROOT@ && flock -n /tmp/garmin-job.lock .venv-dev/bin/python -m garmin.patient_job --queued --date "$(TZ=Asia/Kuala_Lumpur date +\%F)" >> logs/garmin-worker.log 2>&1'
CRON_ALL_TMPL='17 @HOURS@ * * * cd @ROOT@ && flock -n /tmp/garmin-job.lock .venv-dev/bin/python -m garmin.patient_job --all --date "$(TZ=Asia/Kuala_Lumpur date +\%F)" >> logs/garmin-worker.log 2>&1'

# Garmin cloud data can still be syncing at the first MYT morning attempt;
# --all skips patients already ok for the date and retries the rest.
MYT_UTC_OFFSET_HOURS=8
MYT_ALL_HOURS=(7 9 12)

server_utc_offset_hours() {
  local raw="${1:-$(date +%z)}"
  raw="${raw//:/}"
  [[ "$raw" =~ ^([+-])([0-9]{2})([0-9]{2})$ ]] || return 1
  local sign="${BASH_REMATCH[1]}"
  local hh=$((10#${BASH_REMATCH[2]}))
  local mm=$((10#${BASH_REMATCH[3]}))
  # Cron hour lists cannot represent a fractional-hour server offset.
  [ "$mm" -eq 0 ] || return 1
  if [ "$sign" = "-" ]; then
    printf '%s\n' "$((-hh))"
  else
    printf '%s\n' "$hh"
  fi
}

cron_all_hours() {
  local server_offset_hours="$1"
  local out="" target hour
  for target in "${MYT_ALL_HOURS[@]}"; do
    hour=$(( ((target - MYT_UTC_OFFSET_HOURS + server_offset_hours) % 24 + 24) % 24 ))
    out="${out:+$out,}$hour"
  done
  printf '%s\n' "$out"
}

SERVER_UTC_OFFSET_HOURS="$(server_utc_offset_hours)" || die "unsupported server timezone offset from 'date +%z' — whole-hour offsets only"
CRON_ALL_HOURS="$(cron_all_hours "$SERVER_UTC_OFFSET_HOURS")"

render_cron_block() {
  local root="$1" all_line
  all_line="${CRON_ALL_TMPL//@HOURS@/$CRON_ALL_HOURS}"
  printf '%s\n' "$CRON_COMMENT"
  printf '%s\n' "${CRON_QUEUED_TMPL//@ROOT@/$root}"
  printf '%s\n' "${all_line//@ROOT@/$root}"
}

die_pip() {
  die "pip bootstrap failed in .venv-dev — install venv support with: sudo apt-get install -y python3-venv (check network too), then re-run $0"
}

[ -f "$REQS_API" ] || die "missing $REQS_API — run this from a SleepMonitor checkout"
[ -f "$REQS_PUB" ] || die "missing $REQS_PUB — run this from a SleepMonitor checkout"
command -v crontab >/dev/null 2>&1 || die "crontab command not found — install cron (e.g. sudo apt-get install -y cron) before re-running $0"
command -v sha256sum >/dev/null 2>&1 || die "sha256sum not found — install coreutils before re-running $0"
# Hash the ordered per-file content digests so both files are covered and paths don't leak in.
REQ_SHA="$(sha256sum "$REQS_API" "$REQS_PUB" | awk '{print $1}' | sha256sum | awk '{print $1}')"

TMP_DIR=""
GET_PIP=""
cleanup() {
  if [ -n "${TMP_DIR:-}" ]; then rm -rf "$TMP_DIR"; fi
  if [ -n "${GET_PIP:-}" ]; then rm -f "$GET_PIP"; fi
  return 0
}
trap cleanup EXIT

fetch_get_pip() {
  local out="$1"
  if command -v curl >/dev/null 2>&1; then
    if curl -fsSL https://bootstrap.pypa.io/get-pip.py -o "$out"; then
      return 0
    fi
    say "venv: curl download failed — trying python urllib fallback"
    rm -f "$out"
  fi
  "$PY" - "$out" <<'PY'
import sys
import urllib.request

urllib.request.urlretrieve("https://bootstrap.pypa.io/get-pip.py", sys.argv[1])
PY
}

bootstrap_pip() {
  say "venv: pip missing — bootstrapping via get-pip.py"
  GET_PIP="$(mktemp "${TMPDIR:-/tmp}/get-pip.XXXXXX")"
  if ! fetch_get_pip "$GET_PIP"; then
    die_pip
  fi
  if ! "$PY" "$GET_PIP"; then
    die_pip
  fi
  rm -f "$GET_PIP"
  GET_PIP=""
  if ! "$PY" -B -m pip --version >/dev/null 2>&1; then
    die_pip
  fi
  pip_ver="$("$PY" -B -m pip --version | awk '{print $1, $2}')"
  say "venv: pip bootstrapped ($pip_ver)"
}

PY_READY=0
if [ -x "$PY" ]; then
  PY_READY=1
  say "venv: .venv-dev/bin/python present"
elif [ "$DRY_RUN" = 1 ]; then
  say "[dry-run] venv: .venv-dev/bin/python missing — would run 'python3 -m venv .venv-dev' and bootstrap pip only if needed"
else
  command -v python3 >/dev/null 2>&1 || die "python3 not found — install python3 and venv support: sudo apt-get install -y python3 python3-venv"
  python3 -m venv "$VENV" || true
  if [ ! -x "$PY" ]; then
    die ".venv-dev/bin/python is still missing after 'python3 -m venv .venv-dev' — install venv support with: sudo apt-get install -y python3-venv"
  fi
  PY_READY=1
  say "venv: created .venv-dev"
fi

if [ "$PY_READY" = 1 ]; then
  if "$PY" -B -m pip --version >/dev/null 2>&1; then
    pip_ver="$("$PY" -B -m pip --version | awk '{print $1, $2}')"
    say "venv: pip present ($pip_ver)"
  elif [ "$DRY_RUN" = 1 ]; then
    say "[dry-run] venv: pip missing — would install pip from https://bootstrap.pypa.io/get-pip.py (curl, python urllib fallback)"
  else
    bootstrap_pip
  fi
fi

imports_ok=0
if [ "$PY_READY" = 1 ] && "$PY" -B -c "import psycopg2, cryptography, paho.mqtt.client, pandas, numpy, dotenv" >/dev/null 2>&1; then
  imports_ok=1
fi
marker_ok=0
if [ -f "$MARKER" ] && [ "$(cat "$MARKER" 2>/dev/null || true)" = "$REQ_SHA" ]; then
  marker_ok=1
fi

if [ "$PY_READY" = 0 ]; then
  if [ "$DRY_RUN" = 1 ]; then
    say "[dry-run] deps: cannot inspect imports without .venv-dev/bin/python — would install api+publisher requirements if imports or the requirements sha256 marker differ, then write .venv-dev/.garmin-worker-reqs.sha256"
  fi
elif [ "$imports_ok" = 1 ] && [ "$marker_ok" = 1 ]; then
  say "deps: api+publisher requirements present; requirements marker current"
else
  reason=""
  [ "$imports_ok" = 1 ] || reason="api+publisher imports not satisfied (psycopg2/cryptography/paho.mqtt.client/pandas/numpy/dotenv)"
  [ "$marker_ok" = 1 ] || reason="${reason:+$reason; }requirements sha256 marker missing/stale"
  if [ "$DRY_RUN" = 1 ]; then
    say "[dry-run] deps: $reason — would run '.venv-dev/bin/python -m pip install -q -r api/requirements.txt -r publisher/requirements.txt' and write .venv-dev/.garmin-worker-reqs.sha256"
  else
    say "deps: installing api+publisher requirements ($reason)"
    "$PY" -m pip install -q -r "$REQS_API" -r "$REQS_PUB"
    "$PY" -B -c "import psycopg2, cryptography, paho.mqtt.client, pandas, numpy, dotenv" >/dev/null 2>&1 || die "api+publisher imports still not importable after pip install -r api/requirements.txt -r publisher/requirements.txt — check network/requirements"
    printf '%s\n' "$REQ_SHA" > "$MARKER"
    say "deps: installed api+publisher requirements; requirements sha256 marker updated"
  fi
fi

if [ "$DRY_RUN" = 1 ]; then
  say "[dry-run] logs: would ensure $LOGS exists (mkdir -p)"
  say "[dry-run] crontab: would remove prior lines containing garmin.patient_job or the managed comment, then install:"
  render_cron_block "$ROOT"
else
  if [ -d "$LOGS" ]; then
    say "logs: $LOGS already exists"
  else
    mkdir -p "$LOGS"
    say "logs: created $LOGS"
  fi

  TMP_DIR="$(mktemp -d "${TMPDIR:-/tmp}/garmin-worker-setup.XXXXXX")"
  current="$TMP_DIR/current"
  desired="$TMP_DIR/desired"
  crontab -l > "$current" 2>/dev/null || true
  awk -v marker="$CRON_COMMENT" '
    index($0, "garmin.patient_job") { next }
    index($0, marker) { next }
    { print }
  ' "$current" > "$desired"
  render_cron_block "$ROOT" >> "$desired"
  if cmp -s "$current" "$desired"; then
    say "crontab: already up to date"
  else
    crontab "$desired"
    say "crontab: installed managed Garmin worker entries"
  fi
fi
