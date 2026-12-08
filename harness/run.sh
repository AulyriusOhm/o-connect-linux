#!/usr/bin/env bash
# HARNESS ONLY - one bounded, non-blocking launch of the patched official app.
#   ./harness/run.sh [extra electron args...]
# Env: HARNESS_EXIT_MS (default 45000), HARNESS_HEADLESS=1, HARNESS_TIMEOUT (default 90), RUN_TAG (default run)
#
# Why every guard below exists: a previous attempt launched Electron at the foreground and the
# bash call never returned (30 min). Three rules: (1) hard `timeout`, (2) app self-exit timer,
# (3) kill orphan instances first, otherwise the single-instance lock makes the new run exit
# silently with code 0 and no window.
set -u
cd "$(dirname "$0")/.." || exit 1

TAG="${RUN_TAG:-run}"
OUT="harness/logs/${TAG}.log"
INT="harness/logs/${TAG}-internal.log"
EXIT_MS="${HARNESS_EXIT_MS:-45000}"
HARD="${HARNESS_TIMEOUT:-90}"

pkill -9 -f "[n]ode_modules/electron/dist/electron" 2>/dev/null
sleep 1
rm -f /tmp/oplus-dsp-ipc
cp -p harness/harness-main.js harness/app/resources/app/harness-main.js

HARNESS_LOG="$PWD/$INT" HARNESS_EXIT_MS="$EXIT_MS" \
  timeout "$HARD" npx electron ${HARNESS_ELECTRON_ARGS:-} harness/app/resources/app "$@" > "$OUT" 2>&1
RC=$?

# Electron leaves zygote/utility helpers behind once the browser is gone: sweep them, otherwise
# they keep ~/.config/O+Connect/SingletonLock and the next run exits silently with code 0.
pkill -9 -f "[n]ode_modules/electron/dist/electron" 2>/dev/null
LEFT=$(pgrep -cf "[n]ode_modules/electron/dist/electron")

echo "EXIT=$RC (124 = hard timeout, 0 = app self-exited) log=$OUT internal=$INT leftover-electron=$LEFT"
grep -E "WINDOW created|did-finish-load|ready-to-show|did-fail-load|SELF-EXIT|UNCAUGHT|REJECTION|APP call" "$INT" 2>/dev/null | tail -20
exit $RC
