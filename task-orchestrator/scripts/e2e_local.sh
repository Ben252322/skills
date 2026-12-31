#!/bin/bash
# e2e_local.sh — local E2E self-bootstrap for task-orchestrator worktrees.
#
# Starts backend & frontend in the background, waits for TCP/HTTP readiness,
# runs the playwright command bare (playwright's reuseExistingServer sees the
# already-running dev server and skips its webServer bootstrap — this bypasses
# the start_local_env.sh / env-prefix permission traps), then kills only the
# servers it started itself. Servers already up before launch are left alone.
#
# Usage:
#   e2e_local.sh --repo-dir <dir> [--spec "e2e/a.spec.ts e2e/b.spec.ts"]
#                [--workers 1] [--timeout 240]
#                [--backend-cmd CMD] [--frontend-cmd CMD]
#                [--probe HOST:PORT[/PATH]]...      # repeatable, order matters
#                [--test-cmd TEMPLATE]              # {specs} {workers} placeholders
#                [--log-dir DIR]
# Defaults follow the fufu-wms appendix (mvn spring-boot:run local profile,
# pnpm dev, probes 127.0.0.1:9000/v3/api-docs and 127.0.0.1:5173).
set -u

usage() { grep '^#' "$0" | head -20; exit 5; }

REPO_DIR="" SPEC="" WORKERS=1 TIMEOUT=240 LOG_DIR=""
BACKEND_DIR="" FRONTEND_DIR="" TEST_DIR=""
BACKEND_CMD="mvn spring-boot:run -Dspring-boot.run.profiles=local"
FRONTEND_CMD="pnpm run dev"
PROBES=("127.0.0.1:9000/v3/api-docs" "127.0.0.1:5173")
PROBES_SET=0
TEST_CMD='pnpm run test:e2e {specs} --workers={workers}'

while [ $# -gt 0 ]; do
  case "$1" in
    --repo-dir) REPO_DIR="$2"; shift 2;;
    --spec) SPEC="$2"; shift 2;;
    --workers) WORKERS="$2"; shift 2;;
    --timeout) TIMEOUT="$2"; shift 2;;
    --backend-dir) BACKEND_DIR="$2"; shift 2;;
    --frontend-dir) FRONTEND_DIR="$2"; shift 2;;
    --test-dir) TEST_DIR="$2"; shift 2;;
    --backend-cmd) BACKEND_CMD="$2"; shift 2;;
    --frontend-cmd) FRONTEND_CMD="$2"; shift 2;;
    --probe) if [ "$PROBES_SET" -eq 0 ]; then PROBES=(); PROBES_SET=1; fi; PROBES+=("$2"); shift 2;;
    --test-cmd) TEST_CMD="$2"; shift 2;;
    --log-dir) LOG_DIR="$2"; shift 2;;
    -h|--help) usage;;
    *) echo "unknown arg: $1" >&2; usage;;
  esac
done
[ -n "$REPO_DIR" ] || { echo "--repo-dir required" >&2; exit 5; }
# 先解析到临时变量再赋回，失败分支里 REPO_DIR 仍持原始输入（报错不丢原值）
REPO_DIR_ABS=$(cd "$REPO_DIR" && pwd) || { echo "--repo-dir not reachable: $REPO_DIR" >&2; exit 5; }
REPO_DIR="$REPO_DIR_ABS"
# 相对 --backend-dir/--frontend-dir/--test-dir 锚定 REPO_DIR（caller cwd≠worktree，issue #45）
for d in BACKEND_DIR FRONTEND_DIR TEST_DIR; do
  case "${!d}" in
    /*|"") ;;
    *) eval "$d=\$REPO_DIR/\${!d}" ;;
  esac
done
BACKEND_DIR=$(cd "${BACKEND_DIR:-$REPO_DIR}" && pwd) || { echo "--backend-dir not reachable" >&2; exit 5; }
FRONTEND_DIR=$(cd "${FRONTEND_DIR:-$REPO_DIR}" && pwd) || { echo "--frontend-dir not reachable" >&2; exit 5; }
TEST_DIR=$(cd "${TEST_DIR:-$REPO_DIR}" && pwd) || { echo "--test-dir not reachable" >&2; exit 5; }
LOG_DIR="${LOG_DIR:-$(dirname "$REPO_DIR")/e2e-local-logs}"
mkdir -p "$LOG_DIR"

probe_up() { # host:port[/path] -> 0 if reachable, quiet on refusal
  python3 - "$1" <<'PY' 2>/dev/null
import socket, subprocess, sys
target = sys.argv[1]
host, rest = target.split(":", 1)
port, _, path = rest.partition("/")
s = socket.socket(); s.settimeout(2)
try:
    s.connect((host, int(port)))
finally:
    s.close()
if path:
    code = subprocess.run(["curl", "-s", "-o", "/dev/null", "-w", "%{http_code}",
                           f"http://{host}:{port}{path}"], capture_output=True, text=True, timeout=10).stdout
    sys.exit(0 if code.startswith("2") else 3)
sys.exit(0)
PY
}

wait_probe() { # probe (uses global TIMEOUT)
  local probe="$1" deadline=$((SECONDS + TIMEOUT))
  while [ $SECONDS -lt $deadline ]; do
    if probe_up "$probe"; then return 0; fi
    sleep 2
  done
  echo "TIMEOUT waiting for $probe after ${TIMEOUT}s" >&2
  return 1
}

declare -a STARTED_PIDS=()
declare -a STARTED_PROBES=()

listening_pids() { # port — only LISTEN sockets: a browser connection to the
                   # port must never be killed (review 2026-12-28 MINOR)
  lsof -ti tcp:"$1" -sTCP:LISTEN 2>/dev/null | sort -u
}

rescue_port() { # probe — deterministic teardown for re-exec'd wrappers whose
                # recorded pid died but whose real child (e.g. the macOS
                # framework python Python.app shim) still serves the port
  local probe="$1" port pids tries
  port=$(python3 -c "print('''$probe'''.split(':',1)[1].split('/')[0])")
  for tries in 1 2 3 4 5; do
    probe_up "$probe" 2>/dev/null || return 0
    sleep 1
  done
  pids=$(listening_pids "$port")
  [ -n "$pids" ] && kill $pids 2>/dev/null || true
  for tries in 1 2 3; do
    probe_up "$probe" 2>/dev/null || return 0
    sleep 1
  done
  pids=$(listening_pids "$port")
  [ -n "$pids" ] && kill -9 $pids 2>/dev/null || true
  sleep 1
  probe_up "$probe" 2>/dev/null && \
    echo "NOTE: $probe still responding after cleanup — residual process needs manual kill" >&2
}

cleanup() {
  local pid probe
  for pid in "${STARTED_PIDS[@]:-}"; do
    kill "$pid" 2>/dev/null || true
  done
  for probe in "${STARTED_PROBES[@]:-}"; do
    [ -n "$probe" ] && rescue_port "$probe"
  done
}
trap cleanup EXIT

# start servers that are not already up
start_server() { # name cmd dir probe — cmd/dir 原样传参，可含冒号与空格（冒号 pair 编码会把 spring-boot:run 类命令截断，issue #45）
  local name="$1" cmd="$2" dir="$3" probe="$4"
  if probe_up "$probe" 2>/dev/null; then
    echo "$name already up at $probe — reusing (not started by us)"
  else
    echo "starting $name in $dir: $cmd (log: $LOG_DIR/$name.log)"
    (cd "$dir" && nohup bash -c "exec $cmd" >"$LOG_DIR/$name.log" 2>&1 & echo $! >"$LOG_DIR/$name.pid")
    STARTED_PIDS+=("$(cat "$LOG_DIR/$name.pid")")
    STARTED_PROBES+=("$probe")
  fi
}
BACKEND_PROBE="${PROBES[0]}"
FRONTEND_PROBE="${PROBES[${#PROBES[@]}-1]}"
start_server backend "$BACKEND_CMD" "$BACKEND_DIR" "$BACKEND_PROBE"
start_server frontend "$FRONTEND_CMD" "$FRONTEND_DIR" "$FRONTEND_PROBE"

for probe in "${PROBES[@]}"; do
  wait_probe "$probe" || exit 4
done
echo "servers ready: ${PROBES[*]}"

RUN_CMD="${TEST_CMD//\{specs\}/$SPEC}"
RUN_CMD="${RUN_CMD//\{workers\}/$WORKERS}"
echo "running in $TEST_DIR: $RUN_CMD"
(cd "$TEST_DIR" && eval "$RUN_CMD")
RC=$?
echo "tests exit: $RC"
exit $RC
