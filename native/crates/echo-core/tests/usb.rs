use echo_core::usb;
use std::{
    env, fs,
    os::unix::fs::{PermissionsExt, symlink},
    process::Command,
};

#[test]
fn simulated_usb() {
    let dir = tempfile::tempdir().unwrap();
    let adb = dir.path().join("adb");
    fs::write(&adb,r#"#!/bin/bash
set -eu
if [[ $1 == devices ]]; then
  cat "$ROOT/devices"
  exit
fi
[[ $1 == -t && $2 == 42 ]] || exit 1
case $3 in
  shell) bash -c "${5//\/sdcard/$ROOT/sdcard}" ;;
  push) cp "$4" "${5/#\/sdcard/$ROOT/sdcard}" ;;
  pull) cp "${4/#\/sdcard/$ROOT/sdcard}" "$5"; if [[ -f $ROOT/corrupt ]]; then echo bad >> "$5"; fi ;;
  *) exit 1 ;;
esac
"#).unwrap();
    fs::set_permissions(&adb, fs::Permissions::from_mode(0o700)).unwrap();
    let result = Command::new(env::current_exe().unwrap())
        .args(["--ignored", "--exact", "transfer_child"])
        .current_dir(dir.path())
        .env("ROOT", dir.path())
        .env("PATH", format!("{}:/usr/bin:/bin", dir.path().display()))
        .status()
        .unwrap();
    assert!(result.success());
}

#[test]
#[ignore = "invoked by simulated_usb with an isolated fake adb"]
fn transfer_child() {
    let dir = env::current_dir().unwrap();
    assert_eq!(env::var_os("ROOT").unwrap(), dir);
    let devices = "test device usb:1 model:Test transport_id:42";
    fs::write("devices", devices).unwrap();
    let phone = usb::detect().unwrap();
    let file = dir.join("l'été $(false).txt");
    fs::write(&file, "test").unwrap();
    phone.send(&file).unwrap();
    assert!(phone.send(&file).is_err());
    let entries = phone.files().unwrap();
    assert_eq!(entries.len(), 1);
    let name = &entries[0].name;
    assert_eq!(name, "l'été $(false).txt");
    assert_eq!(entries[0].size, 4);
    let out = dir.join("received");
    phone.receive(name, &out).unwrap();
    assert_eq!(fs::read(&out).unwrap(), b"test");
    assert!(phone.receive(name, &out).is_err());
    fs::write("corrupt", "").unwrap();
    let bad = dir.join("bad");
    assert!(phone.receive(name, &bad).is_err());
    assert!(!bad.exists());
    symlink(&file, dir.join("link")).unwrap();
    assert!(phone.send(&dir.join("link")).is_err());
    fs::write("devices", devices.replace("42", "43")).unwrap();
    assert!(phone.files().is_err());
    fs::write("devices", "").unwrap();
    assert!(phone.files().is_err());
}
