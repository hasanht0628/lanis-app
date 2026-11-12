#!/usr/bin/env bash
# Shared helpers for scripts/*.sh (sourced, not executed).

if [[ -t 1 ]]; then
  _BOLD=$'\033[1m'; _GREEN=$'\033[32m'; _YELLOW=$'\033[33m'; _RED=$'\033[31m'; _RESET=$'\033[0m'
else
  _BOLD=""; _GREEN=""; _YELLOW=""; _RED=""; _RESET=""
fi

step() { echo; echo "${_BOLD}==> $*${_RESET}"; }
ok()   { echo "  ${_GREEN}✓${_RESET} $*"; }
warn() { echo "  ${_YELLOW}!${_RESET} $*"; }
die()  { echo "  ${_RED}✗ $*${_RESET}" >&2; exit 1; }

require_cmd() {
  local cmd="$1" hint="$2"
  command -v "$cmd" >/dev/null 2>&1 || die "'$cmd' not found. $hint"
  ok "$cmd found"
}

# Read KEY from .env (without sourcing the whole file into the shell).
env_value() {
  local key="$1" default="${2:-}"
  local value=""
  [[ -f .env ]] && value="$(grep -E "^${key}=" .env | tail -n1 | cut -d= -f2-)"
  echo "${value:-$default}"
}

# Make sure a Docker engine is reachable; on macOS start Colima if needed.
ensure_docker() {
  if docker info >/dev/null 2>&1; then
    ok "Docker engine is running"
    return
  fi
  if command -v colima >/dev/null 2>&1; then
    local cpu mem disk
    cpu="$(env_value COLIMA_CPU 4)"; mem="$(env_value COLIMA_MEMORY 6)"; disk="$(env_value COLIMA_DISK 20)"
    echo "  Docker engine not running - starting Colima (cpu=$cpu, memory=${mem}GB, disk=${disk}GB)..."
    # Colima's first boot can fail part-way (e.g. "error retrieving current runtime: empty
    # value"), leaving a half-started VM. A forced stop clears that state; then start again.
    local attempt max_attempts=3
    for (( attempt = 1; attempt <= max_attempts; attempt++ )); do
      if colima start --cpu "$cpu" --memory "$mem" --disk "$disk" && docker info >/dev/null 2>&1; then
        ok "Colima started"
        return
      fi
      if (( attempt < max_attempts )); then
        warn "Colima did not start cleanly (attempt $attempt/$max_attempts) - resetting and retrying..."
        colima stop --force >/dev/null 2>&1 || true
        sleep 3
      fi
    done
    die "Colima failed to start after $max_attempts attempts. Check 'colima status' and \
~/.colima/_lima/colima/ha.stderr.log; 'colima delete' resets the VM (deletes local container data)."
  else
    die "Docker engine is not running. Start Docker (macOS: 'colima start') and re-run."
  fi
}

# The containers read scripts from ./deploy via bind mounts. If the Docker VM cannot see this
# directory (Colima shares only $HOME by default), the mounts are silently EMPTY: Postgres would
# initialise its data volume without our databases. Check before anything starts.
check_bind_mounts() {
  # Plain `docker run` (not `compose run`, which would create the data volume as a side effect).
  local image
  image="$(docker compose config --images postgres)"
  if docker run --rm --entrypoint test -v "$PWD/deploy/postgres/init:/probe:ro" "$image" \
      -f /probe/01-create-databases.sh >/dev/null 2>&1; then
    ok "Docker can read the project files"
    return
  fi
  die "Docker cannot see files in $PWD.
    Colima only shares your home directory by default. Either move the repo under $HOME,
    or add this path to 'mounts' in ~/.colima/default/colima.yaml and run 'colima restart'."
}

# wait_for <service> <healthy|completed|running> [timeout_seconds]
wait_for() {
  local svc="$1" want="$2" timeout="${3:-180}" start=$SECONDS cid state
  while :; do
    cid="$(docker compose ps -a -q "$svc" 2>/dev/null | head -n1)"
    if [[ -n "$cid" ]]; then
      case "$want" in
        healthy)
          state="$(docker inspect -f '{{if .State.Health}}{{.State.Health.Status}}{{else}}none{{end}}' "$cid")"
          [[ "$state" == "healthy" ]] && { ok "$svc is healthy"; return 0; } ;;
        running)
          state="$(docker inspect -f '{{.State.Status}}' "$cid")"
          [[ "$state" == "running" ]] && { ok "$svc is running"; return 0; } ;;
        completed)
          state="$(docker inspect -f '{{.State.Status}} {{.State.ExitCode}}' "$cid")"
          [[ "$state" == "exited 0" ]] && { ok "$svc completed"; return 0; }
          if [[ "$state" == exited* ]]; then
            docker compose logs --tail 40 "$svc" >&2
            die "$svc failed ($state) - logs above"
          fi ;;
      esac
    fi
    if (( SECONDS - start > timeout )); then
      docker compose logs --tail 40 "$svc" >&2
      die "timed out after ${timeout}s waiting for $svc to be $want - logs above"
    fi
    sleep 2
  done
}
