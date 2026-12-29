#!/usr/bin/env bash
# Tests sans application officielle, téléphone ni téléchargement.
set -euo pipefail
cd "$(dirname "$0")/.."
for tool in node python3 timeout gpg /usr/bin/gpgv gpgconf gpg-agent; do
  command -v "$tool" >/dev/null || { echo "check-local: $tool introuvable" >&2; exit 1; }
done
python3 -c 'import sys, cryptography; assert sys.version_info >= (3, 10)' || {
  echo 'check-local: Python >= 3.10 et cryptography requis' >&2; exit 1;
}
work=$(mktemp -d /tmp/oc-ci.XXXXXXXX)
trap 'rm -rf "$work"' EXIT
export HOME="$work" XDG_CONFIG_HOME="$work/config" XDG_STATE_HOME="$work/state" XDG_CACHE_HOME="$work/cache"
export PYTHONDONTWRITEBYTECODE=1 OC_GST_SYSTEM=1
unset DISPLAY WAYLAND_DISPLAY DBUS_SESSION_BUS_ADDRESS
for script in scripts/*.sh packaging/*.sh packaging/bin/oconnect; do bash -n "$script"; done
run() {
  echo "== $* =="
  timeout -k 5s 120s "$@"
}
run node harness/shims/neon-bridge/selftest.js
run node harness/shims/neon-bridge/selftest-usb-transfer.js
run node harness/shims/neon-bridge/selftest-usb-menu.js
run node harness/shims/desktop/selftest-actions.js
run node harness/shims/desktop/selftest-mirror.js
run node harness/shims/desktop/selftest-android-wifi.js
run node harness/shims/desktop/selftest-android-notifications.js
run node harness/shims/desktop/selftest-preferences.js
run node harness/shims/desktop/selftest-services.js
run node harness/shims/desktop/selftest-wifi-mirror.js
run python3 scripts/selftest-update.py
run python3 scripts/selftest-consent.py
run python3 src/rc-service/selftest.py
(
  cd src/cast-service
  run python3 ipc/selftest.py
  run python3 odmf/selftest.py
  run python3 selftest_emulator_trigger.py
)
(
  cd src/dsp-service
  run python3 selftest.py
  run python3 -m engine.selftest
  run python3 selftest_filetransfer.py
)
echo 'SELF-CHECK LOCAL OK'
