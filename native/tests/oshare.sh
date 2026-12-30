#!/usr/bin/env bash
set -euo pipefail
cd "$(dirname "$0")/.."
sandbox=$(mktemp -d)
trap 'rm -rf "$sandbox"' EXIT
export HOME="$sandbox"
export WAYLAND_DISPLAY=/dev/null
unset OPLUS_AUTO_ACCEPT XDG_CONFIG_HOME
unshare -Urn timeout 20 bash -eu <<'SH'
ip link set lo up
ip link add test0 type dummy
ip addr add 192.168.77.1/24 dev test0
ip link set test0 up
bin=./target/debug/echo-oshare
pair=$HOME/.config/oppo-connect/echo-pairing.bin
mkdir -m700 -p "$(dirname "$pair")"
printf '0123456789AB0123456789abcdef' > "$pair"
printf Test >> "$pair"
chmod 600 "$pair"
for attempt in 1 2; do
  coproc SERVICE { exec "$bin"; }
  pid=$SERVICE_PID
  input=${SERVICE[1]}
  output=${SERVICE[0]}
  read -r status <&"$output"
  jq -e '.count == 0 and .device == null and .pairing.matched == false' <<< "$status"
  if conflict=$("$bin" </dev/null); then exit 1; fi
  jq -e '.error | contains("10150")' <<< "$conflict"
  request() {
    echo "$1" >&"$input"
    read -r response <&"$output"
    jq -e "$2" <<< "$response"
  }
  request '{"ip":"127.0.0.1","id":"stale","accept":true}' '.error | contains("expirée")'
  request '{"mirror":true,"device":"0123456789AB","session":1}' '.mirror == "expired"'
  request '{"clipboard":"test","device":"0123456789AB","session":1}' '.session == 1 and .device == "0123456789AB" and (.clipboard_result | length > 0)'
  if ((attempt == 1)); then
    jq -e '.pairing.saved == "Test"' <<< "$status"
    request '{"forget":true}' '.forgotten == true'
    test ! -e "$pair"
  else
    jq -e '.pairing.saved == null' <<< "$status"
    exec {input}>&-
  fi
  wait "$pid"
done
SH
