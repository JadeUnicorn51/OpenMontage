#!/usr/bin/env bash
set -Eeuo pipefail

ROOT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
APP_DIR="${ROOT_DIR}/atlascloud-studio"
STATE_DIR="${STUDIO_STATE_DIR:-${ROOT_DIR}/.atlascloud-studio}"
PID_FILE="${STATE_DIR}/server.pid"
LOG_FILE="${STUDIO_LOG_FILE:-${STATE_DIR}/server.log}"
HOST="${STUDIO_HOST:-127.0.0.1}"
PORT="${STUDIO_PORT:-4760}"
MANAGE_BACKLOT="${STUDIO_MANAGE_BACKLOT:-true}"

if [[ -n "${STUDIO_PYTHON:-}" ]]; then
  PYTHON_BIN="${STUDIO_PYTHON}"
elif [[ -x "${ROOT_DIR}/.venv-wsl/bin/python" ]]; then
  PYTHON_BIN="${ROOT_DIR}/.venv-wsl/bin/python"
elif [[ -x "${ROOT_DIR}/.venv/bin/python" ]]; then
  PYTHON_BIN="${ROOT_DIR}/.venv/bin/python"
else
  PYTHON_BIN="$(command -v python3 || true)"
fi

if [[ -z "${PYTHON_BIN}" || ! -x "${PYTHON_BIN}" ]]; then
  echo "studio: Python not found. Set STUDIO_PYTHON or create a virtual environment." >&2
  exit 1
fi

mkdir -p "${STATE_DIR}" "$(dirname "${LOG_FILE}")"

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
  [[ "${cwd}" == "${APP_DIR}" ]] && [[ "${command_line}" == *"app:app"* ]]
}

probe_host() {
  if [[ "${HOST}" == "0.0.0.0" || "${HOST}" == "::" ]]; then
    printf '127.0.0.1'
  else
    printf '%s' "${HOST}"
  fi
}

health_check() {
  "${PYTHON_BIN}" -c \
    "import urllib.request; urllib.request.urlopen('http://$(probe_host):${PORT}/api/health', timeout=1).read()" \
    >/dev/null 2>&1
}

manage_backlot() {
  local action="$1"
  if [[ "${MANAGE_BACKLOT}" == "true" ]]; then
    BACKLOT_PYTHON="${PYTHON_BIN}" bash "${ROOT_DIR}/scripts/backlot_server.sh" "${action}"
  fi
}

start_server() {
  local pid
  if is_running; then
    echo "studio: already running (pid=$(read_pid), http://$(probe_host):${PORT})"
    return 0
  fi

  manage_backlot start
  rm -f -- "${PID_FILE}"
  cd "${APP_DIR}"
  nohup "${PYTHON_BIN}" -m uvicorn app:app \
    --host "${HOST}" \
    --port "${PORT}" \
    --workers 1 \
    >>"${LOG_FILE}" 2>&1 &
  pid="$!"
  printf '%s\n' "${pid}" > "${PID_FILE}"

  for _ in {1..30}; do
    if health_check; then
      echo "studio: started (pid=${pid}, http://$(probe_host):${PORT})"
      echo "studio: Backlot http://127.0.0.1:${BACKLOT_PORT:-4750}"
      echo "studio: log ${LOG_FILE}"
      return 0
    fi
    if ! kill -0 "${pid}" 2>/dev/null; then
      echo "studio: failed to start; inspect ${LOG_FILE}" >&2
      rm -f -- "${PID_FILE}"
      return 1
    fi
    sleep 0.5
  done
  echo "studio: start timed out; inspect ${LOG_FILE}" >&2
  return 1
}

stop_server() {
  local pid
  pid="$(read_pid)"
  if [[ -z "${pid}" ]]; then
    echo "studio: not running"
    return 0
  fi
  if ! kill -0 "${pid}" 2>/dev/null; then
    rm -f -- "${PID_FILE}"
    echo "studio: removed stale pid file"
    return 0
  fi
  if ! is_our_process "${pid}"; then
    echo "studio: refusing to stop pid ${pid}; process does not belong to this checkout" >&2
    return 1
  fi

  kill "${pid}"
  for _ in {1..20}; do
    if ! kill -0 "${pid}" 2>/dev/null; then
      rm -f -- "${PID_FILE}"
      echo "studio: stopped"
      return 0
    fi
    sleep 0.5
  done
  echo "studio: graceful stop timed out; sending SIGKILL" >&2
  kill -KILL "${pid}"
  rm -f -- "${PID_FILE}"
  echo "studio: stopped"
}

show_status() {
  if is_running && health_check; then
    echo "studio: running and healthy (pid=$(read_pid), http://$(probe_host):${PORT})"
    return 0
  fi
  echo "studio: stopped or unhealthy"
  return 1
}

show_logs() {
  touch "${LOG_FILE}"
  tail -n "${STUDIO_LOG_LINES:-120}" -f "${LOG_FILE}"
}

usage() {
  cat <<'EOF'
Usage: atlascloud-studio/server.sh {start|stop|restart|status|logs}

The script starts Studio on 127.0.0.1:4760 and Backlot on 127.0.0.1:4750.
Set STUDIO_MANAGE_BACKLOT=false to manage Backlot separately.
EOF
}

case "${1:-}" in
  start) start_server ;;
  stop) stop_server ;;
  restart)
    stop_server
    manage_backlot restart
    start_server
    ;;
  status) show_status ;;
  logs) show_logs ;;
  *) usage; exit 2 ;;
esac
