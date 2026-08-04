#!/usr/bin/env bash
set -Eeuo pipefail

# Lightweight Backlot process manager for a pre-provisioned Linux server.
# Dependencies and .env setup are intentionally out of scope.

ROOT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
STATE_DIR="${BACKLOT_STATE_DIR:-${ROOT_DIR}/.backlot}"
PID_FILE="${STATE_DIR}/server.pid"
LOG_FILE="${BACKLOT_LOG_FILE:-${STATE_DIR}/server.log}"
HOST="${BACKLOT_HOST:-127.0.0.1}"
PORT="${BACKLOT_PORT:-4750}"

if [[ -n "${BACKLOT_PYTHON:-}" ]]; then
  PYTHON_BIN="${BACKLOT_PYTHON}"
elif [[ -x "${ROOT_DIR}/.venv/bin/python" ]]; then
  PYTHON_BIN="${ROOT_DIR}/.venv/bin/python"
else
  PYTHON_BIN="$(command -v python3 || true)"
fi

if [[ -z "${PYTHON_BIN}" || ! -x "${PYTHON_BIN}" ]]; then
  echo "backlot: Python not found. Set BACKLOT_PYTHON or create .venv." >&2
  exit 1
fi

mkdir -p "${STATE_DIR}"

read_pid() {
  if [[ -f "${PID_FILE}" ]]; then
    tr -dc '0-9' < "${PID_FILE}"
  fi
}

is_running() {
  local pid
  pid="$(read_pid)"
  [[ -n "${pid}" ]] && kill -0 "${pid}" 2>/dev/null
}

is_our_process() {
  local pid="$1"
  local cwd=""
  local command_line=""

  [[ -r "/proc/${pid}/cmdline" ]] || return 1
  cwd="$(readlink -f "/proc/${pid}/cwd" 2>/dev/null || true)"
  command_line="$(tr '\0' ' ' < "/proc/${pid}/cmdline" 2>/dev/null || true)"

  [[ "${cwd}" == "${ROOT_DIR}" ]] && [[ "${command_line}" == *"backlot.server:app"* ]]
}

probe_host() {
  if [[ "${HOST}" == "0.0.0.0" || "${HOST}" == "::" ]]; then
    printf '127.0.0.1'
  else
    printf '%s' "${HOST}"
  fi
}

health_check() {
  local target_host
  target_host="$(probe_host)"
  "${PYTHON_BIN}" -c \
    "import urllib.request; urllib.request.urlopen('http://${target_host}:${PORT}/api/health', timeout=1).read()" \
    >/dev/null 2>&1
}

start_server() {
  local pid

  if is_running; then
    pid="$(read_pid)"
    echo "backlot: already running (pid=${pid}, http://$(probe_host):${PORT})"
    return 0
  fi

  rm -f -- "${PID_FILE}"
  cd "${ROOT_DIR}"
  nohup "${PYTHON_BIN}" -m uvicorn backlot.server:app \
    --host "${HOST}" \
    --port "${PORT}" \
    --workers 1 \
    >>"${LOG_FILE}" 2>&1 &
  pid="$!"
  printf '%s\n' "${pid}" > "${PID_FILE}"

  for _ in {1..30}; do
    if health_check; then
      echo "backlot: started (pid=${pid}, http://$(probe_host):${PORT})"
      echo "backlot: log ${LOG_FILE}"
      return 0
    fi
    if ! kill -0 "${pid}" 2>/dev/null; then
      echo "backlot: failed to start; inspect ${LOG_FILE}" >&2
      rm -f -- "${PID_FILE}"
      return 1
    fi
    sleep 0.5
  done

  echo "backlot: start timed out; inspect ${LOG_FILE}" >&2
  return 1
}

stop_server() {
  local pid
  pid="$(read_pid)"

  if [[ -z "${pid}" ]]; then
    echo "backlot: not running"
    return 0
  fi
  if ! kill -0 "${pid}" 2>/dev/null; then
    rm -f -- "${PID_FILE}"
    echo "backlot: removed stale pid file"
    return 0
  fi
  if ! is_our_process "${pid}"; then
    echo "backlot: refusing to stop pid ${pid}; it is not this checkout's Backlot process" >&2
    return 1
  fi

  kill "${pid}"
  for _ in {1..20}; do
    if ! kill -0 "${pid}" 2>/dev/null; then
      rm -f -- "${PID_FILE}"
      echo "backlot: stopped"
      return 0
    fi
    sleep 0.5
  done

  echo "backlot: graceful stop timed out; sending SIGKILL" >&2
  kill -KILL "${pid}"
  rm -f -- "${PID_FILE}"
  echo "backlot: stopped"
}

show_status() {
  local pid
  if is_running; then
    pid="$(read_pid)"
    if health_check; then
      echo "backlot: running and healthy (pid=${pid}, http://$(probe_host):${PORT})"
    else
      echo "backlot: process is running but health check failed (pid=${pid})" >&2
      return 1
    fi
  else
    echo "backlot: stopped"
    return 1
  fi
}

show_logs() {
  touch "${LOG_FILE}"
  tail -n "${BACKLOT_LOG_LINES:-100}" -f "${LOG_FILE}"
}

usage() {
  cat <<'EOF'
Usage: scripts/backlot_server.sh {start|stop|restart|status|logs}

Optional environment variables:
  BACKLOT_HOST        Bind address (default: 127.0.0.1)
  BACKLOT_PORT        Port (default: 4750)
  BACKLOT_PYTHON      Python executable (default: .venv/bin/python or python3)
  BACKLOT_LOG_FILE    Log file path (default: .backlot/server.log)
  BACKLOT_LOG_LINES   Initial lines shown by logs (default: 100)
EOF
}

case "${1:-}" in
  start)
    start_server
    ;;
  stop)
    stop_server
    ;;
  restart)
    stop_server
    start_server
    ;;
  status)
    show_status
    ;;
  logs)
    show_logs
    ;;
  *)
    usage
    exit 2
    ;;
esac
