#!/usr/bin/env bash
# HARNESS ONLY - one bounded, non-blocking launch of the patched official app (16.0.33).
#   ./harness/run.sh [extra electron args...]
# Env: HARNESS_EXIT_MS (default 25000), HARNESS_HEADLESS=1, HARNESS_TIMEOUT (default 70), RUN_TAG (default run)
#
# Three guards: (1) hard `timeout`, (2) app self-exit timer, (3) kill orphan Electron
# instances and stale service sockets first (the single-instance lock would otherwise make
# the next run exit silently with code 0 and no window).
set -u
cd "$(dirname "$0")/.." || exit 1

TAG="${RUN_TAG:-run}"
OUT="harness/logs/${TAG}.log"
INT="harness/logs/${TAG}-internal.log"
EXIT_MS="${HARNESS_EXIT_MS:-25000}"
HARD="${HARNESS_TIMEOUT:-70}"

ELECTRON="${OC_ELECTRON:-node_modules/.bin/electron}"
read -r -a electron_args <<< "${HARNESS_ELECTRON_ARGS:-}"
if [ "${OC_ELECTRON_NO_SANDBOX:-0}" = 1 ]; then
  electron_args+=(--no-sandbox)
  echo 'ATTENTION : sandbox Chromium désactivée' >&2
fi

# Sockets surchargeables (RUN isolé sans toucher une pile live) : mêmes noms que src/*-service.
DSP_IPC_SOCKET="${DSP_IPC_SOCKET:-/tmp/oplus-dsp-ipc}"
DSP_EVENT_SOCKET="${DSP_EVENT_SOCKET:-/tmp/oplus-dsp-event}"
CAST_IPC_SOCKET="${CAST_IPC_SOCKET:-/tmp/oplus-cast-ipc}"
CAST_EVENT_SOCKET="${CAST_EVENT_SOCKET:-/tmp/oplus-cast-event}"
export DSP_IPC_SOCKET DSP_EVENT_SOCKET CAST_IPC_SOCKET CAST_EVENT_SOCKET

SCOPED_ELECTRONS=""
list_scoped_electrons() {
  SCOPED_ELECTRONS=""
  local pid cwd cmdline
  for pid in $(pgrep -f "[n]ode_modules/electron/dist/electron" 2>/dev/null); do
    cwd=$(readlink "/proc/$pid/cwd" 2>/dev/null)
    cmdline=$(tr '\0' ' ' < "/proc/$pid/cmdline" 2>/dev/null)
    case "$cmdline" in
      *"$PWD/harness/app"*) SCOPED_ELECTRONS="$SCOPED_ELECTRONS $pid" ;;
      *) [ "$cwd" = "$PWD" ] && SCOPED_ELECTRONS="$SCOPED_ELECTRONS $pid" ;;
    esac
  done
}

kill_leftovers() {
  list_scoped_electrons
  [ -n "$SCOPED_ELECTRONS" ] && kill -9 $SCOPED_ELECTRONS 2>/dev/null
  # services spawned by a previous harness run (matched by cwd inside this worktree only)
  for pid in $(pgrep -f "python3 -m main" 2>/dev/null); do
    cwd=$(readlink "/proc/$pid/cwd" 2>/dev/null)
    case "$cwd" in
      "$PWD"/src/cast-service|"$PWD"/src/dsp-service) kill -9 "$pid" 2>/dev/null ;;
    esac
  done
}

kill_leftovers
sleep 1
rm -f "$DSP_IPC_SOCKET" "$DSP_EVENT_SOCKET" "$CAST_IPC_SOCKET" "$CAST_EVENT_SOCKET"
mkdir -p harness/logs
cmp -s harness/harness-main.js harness/app/resources/app/harness-main.js \
  || cp -p harness/harness-main.js harness/app/resources/app/harness-main.js

HARNESS_LOG="$PWD/$INT" HARNESS_EXIT_MS="$EXIT_MS" \
  timeout "$HARD" "$ELECTRON" "${electron_args[@]}" harness/app/resources/app "$@" > "$OUT" 2>&1
RC=$?

# Electron leaves zygote/utility helpers behind once the browser is gone: sweep them, otherwise
# they keep the userData SingletonLock and the next run exits silently with code 0.
kill_leftovers
list_scoped_electrons
LEFT=0
for pid in $SCOPED_ELECTRONS; do LEFT=$((LEFT + 1)); done

echo "EXIT=$RC (124 = hard timeout, 0 = app self-exited) log=$OUT internal=$INT leftover-electron=$LEFT"
grep -E "WINDOW created|did-finish-load|ready-to-show|did-fail-load|SELF-EXIT|UNCAUGHT|REJECTION|APP call" "$INT" 2>/dev/null | tail -20
exit $RC
