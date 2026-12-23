#!/usr/bin/env bash
# Stops and removes watch publisher containers started by deploy/watch-up.sh.
# Only containers named sleep-pub-* are touched; the stack's base publisher
# container (sleep-publisher) never matches the prefix.
set -euo pipefail

CONTAINER_PREFIX="sleep-pub-"
DEVICE_RE='^[A-Za-z0-9][A-Za-z0-9._-]*$'

DRY=0
ALL=0
DEVICE=""

usage() {
  cat <<'EOF'
Sleep Monitor — stop/remove watch publisher container(s)

Usage:
  ./deploy/watch-down.sh [--dry-run] <device_id>
  ./deploy/watch-down.sh [--dry-run] --all

Stops and removes the sleep-pub-<device_id> container (docker rm -f). Errors
if the named container does not exist; a stopped container (e.g. a LOOP_CSV=false
replay that finished) is still removed.

Options:
  --all      stop/remove every sleep-pub-* container (a no-op exit 0 if none)
  --dry-run  print the docker commands without removing anything
  -h, --help show this help
EOF
}

say() { printf '%s\n' "$*"; }
die() { printf '\n✗ %s\n' "$*" >&2; exit 1; }

while [ $# -gt 0 ]; do
  case "$1" in
    --dry-run) DRY=1 ;;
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

if [ "$DRY" = 0 ]; then
  docker info >/dev/null 2>&1 || die "docker daemon is not reachable"
fi

if [ "$ALL" = 0 ]; then
  if ! [[ "$DEVICE" =~ $DEVICE_RE ]]; then
    printf 'invalid device_id: %s (letters, digits, . _ -, starting with a letter or digit)\n' "$DEVICE" >&2
    exit 2
  fi
  cname="${CONTAINER_PREFIX}${DEVICE}"
  if [ "$DRY" = 1 ]; then
    say "[dry-run] docker rm -f $cname"
    exit 0
  fi
  status="$(docker container inspect --format '{{.State.Status}}' "$cname" 2>/dev/null || true)"
  if [ -z "$status" ]; then
    die "no container named $cname — watch '$DEVICE' is not running (list with: docker ps -a --filter name=^sleep-pub-)"
  fi
  docker rm -f "$cname" >/dev/null
  say "✔ removed $cname (was $status)"
  exit 0
fi

mapfile -t names < <(docker ps -a --format '{{.Names}}' 2>/dev/null \
  | grep -E "^${CONTAINER_PREFIX}[A-Za-z0-9][A-Za-z0-9._-]*$" || true)

if [ "${#names[@]}" -eq 0 ]; then
  if [ "$DRY" = 1 ]; then
    say "[dry-run] no sleep-pub-* containers found"
  else
    say "no sleep-pub-* containers found — nothing to stop"
  fi
  exit 0
fi

for name in "${names[@]}"; do
  if [ "$DRY" = 1 ]; then
    say "[dry-run] docker rm -f $name"
  else
    status="$(docker container inspect --format '{{.State.Status}}' "$name" 2>/dev/null || true)"
    docker rm -f "$name" >/dev/null
    say "✔ removed $name (was ${status:-unknown})"
  fi
done
