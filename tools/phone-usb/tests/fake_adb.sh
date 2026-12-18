#!/usr/bin/env bash
# Faux adb pour les autotests tools/phone-usb (aucun téléphone réel n'est contacté).
# Env : FAKE_ADB_LOG, FAKE_ADB_TAPS, FAKE_ADB_STATE, FAKE_ADB_FIXTURES,
#       FAKE_UI_FAIL, FAKE_SCREENCAP_FAIL, FAKE_DETAIL_MODE,
#       FAKE_LOGCAT, FAKE_LOGCAT_NEW, FAKE_LOGCAT_SLEEP
set -u
[ -n "${FAKE_ADB_LOG:-}" ] && printf '%s\n' "$*" >>"$FAKE_ADB_LOG"
if [ "${1:-}" = "-s" ]; then shift 2; fi
cmd="${1:-}"
shift || true

state() { cat "$FAKE_ADB_STATE" 2>/dev/null || echo devices; }

case "$cmd" in
  get-state)
    echo device
    ;;
  exec-out)
    case "${1:-}" in
      cat)
        if [ "${FAKE_UI_FAIL:-0}" = 1 ]; then exit 1; fi
        case "$(state)" in
          devices) cat "$FAKE_ADB_FIXTURES/ui_devices.xml" ;;
          instructions) cat "$FAKE_ADB_FIXTURES/ui_instructions.xml" ;;
          detail|connected) cat "$FAKE_ADB_FIXTURES/ui_detail.xml" ;;
        esac
        ;;
      screencap)
        if [ "${FAKE_SCREENCAP_FAIL:-0}" = 1 ]; then exit 1; fi
        printf '\211PNG\r\n\032\nfake-screencap\n'
        ;;
    esac
    ;;
  logcat)
    is_dump=0
    for arg in "$@"; do
      [ "$arg" = "-d" ] && is_dump=1
    done
    if [ "$is_dump" = 1 ]; then
      if [ -n "${FAKE_LOGCAT:-}" ] && [ -f "$FAKE_LOGCAT" ]; then cat "$FAKE_LOGCAT"; fi
    else
      if [ -n "${FAKE_LOGCAT_NEW:-}" ] && [ -f "$FAKE_LOGCAT_NEW" ]; then cat "$FAKE_LOGCAT_NEW"; fi
      sleep "${FAKE_LOGCAT_SLEEP:-0}"
    fi
    ;;
  shell)
    case "${1:-}" in
      input)
        if [ "${2:-}" = "tap" ]; then
          [ -n "${FAKE_ADB_TAPS:-}" ] && printf '%s\n' "$*" >>"$FAKE_ADB_TAPS"
          if [ "${3:-}" = "980" ] && [ "${4:-}" = "795" ]; then
            if [ "$(state)" = "devices" ]; then
              if [ "${FAKE_DETAIL_MODE:-detail}" = "instructions" ]; then
                echo instructions >"$FAKE_ADB_STATE"
              else
                echo detail >"$FAKE_ADB_STATE"
              fi
            fi
          fi
          if [ "${3:-}" = "1046" ] && [ "${4:-}" = "1992" ]; then
            echo connected >"$FAKE_ADB_STATE"
          fi
        fi
        ;;
      uiautomator)
        [ "${FAKE_UI_FAIL:-0}" = 1 ] && exit 1
        echo "UI hierchary dumped to: ${2:-/data/local/tmp/phone_usb_ui.xml}"
        ;;
      dumpsys)
        case "${2:-}" in
          window)
            case "$(state)" in
              devices)
                echo "  mCurrentFocus=Window{1 u0 com.heytap.mydevices/com.oplus.mydevices.deviceui.devicecard.DeviceCardHomeActivity}"
                ;;
              *)
                echo "  mCurrentFocus=Window{2 u0 com.oplus.linker/com.oplus.linker.synergy.ui.UnifyPanelActivity}"
                ;;
            esac
            ;;
          activity)
            case "$(state)" in
              devices)
                echo "  mResumedActivity: ActivityRecord{1 u0 com.heytap.mydevices/com.oplus.mydevices.deviceui.devicecard.DeviceCardHomeActivity t1}"
                ;;
              *)
                echo "  mResumedActivity: ActivityRecord{2 u0 com.oplus.linker/com.oplus.linker.synergy.ui.UnifyPanelActivity t2}"
                ;;
            esac
            ;;
        esac
        ;;
      am|wm|monkey|svc|settings) ;;
    esac
    ;;
esac
exit 0
