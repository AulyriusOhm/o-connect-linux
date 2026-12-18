#!/usr/bin/env bash
# Point d'entrée de la lib tools/phone-usb : source lib/adb.sh (fonctions phone_*).
# Usage : . tools/phone-usb/lib.sh
# shellcheck source=lib/adb.sh
. "$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)/lib/adb.sh"
