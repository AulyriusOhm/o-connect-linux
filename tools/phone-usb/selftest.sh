#!/usr/bin/env bash
# Autotest tools/phone-usb : aucun adb réel, aucun run-lan.sh lancé.
set -u

HERE=$(cd "$(dirname "$0")" && pwd)
fail=0

step() { printf '\n== %s ==\n' "$*"; }

step "syntaxe bash -n"
for f in "$HERE/lib.sh" "$HERE/lib/adb.sh" "$HERE/connect_pc.sh" "$HERE/pc_stack_wifi.sh" "$HERE/watch_scp.sh" \
  "$HERE/tests/fake_adb.sh" "$HERE/tests/test_connect_pc.sh" "$HERE/tests/test_lib.sh" \
  "$HERE/tests/test_watch_scp.sh" "$HERE/selftest.sh"; do
  if bash -n "$f"; then echo "  ok   ${f#"$HERE"/}"; else echo "  FAIL ${f#"$HERE"/}"; fail=1; fi
done

step "syntaxe Python"
for f in "$HERE/lib/uiauto.py" "$HERE/tests/test_uiauto.py"; do
  if python3 -c 'import ast, sys; ast.parse(open(sys.argv[1], encoding="utf-8").read())' "$f"; then
    echo "  ok   ${f#"$HERE"/}"
  else
    echo "  FAIL ${f#"$HERE"/}"
    fail=1
  fi
done

step "test unitaire uiautomator (XML factices)"
python3 -B "$HERE/tests/test_uiauto.py" || fail=1

step "test lib phone_* (faux adb)"
bash "$HERE/tests/test_lib.sh" || fail=1

step "test connect_pc.sh (faux adb)"
bash "$HERE/tests/test_connect_pc.sh" || fail=1

step "test watch_scp.sh (log synthétique + faux adb)"
bash "$HERE/tests/test_watch_scp.sh" || fail=1

step "aides CLI (sans adb)"
for script in connect_pc.sh pc_stack_wifi.sh watch_scp.sh; do
  if env ADB=/nonexistent/adb "$HERE/$script" --help >/dev/null 2>&1; then
    echo "  ok   $script --help"
  else
    echo "  FAIL $script --help"
    fail=1
  fi
done

if [ "$fail" = 0 ]; then
  printf '\nselftest tools/phone-usb : OK\n'
else
  printf '\nselftest tools/phone-usb : ECHEC\n'
fi
exit "$fail"
