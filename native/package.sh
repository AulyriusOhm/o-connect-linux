#!/usr/bin/env bash
set -euo pipefail
cd "$(dirname "$0")"
[[ $(uname -m) == x86_64 ]] || { echo 'Paquets prévus pour x86_64' >&2; exit 1; }
profile=${1:-release}
case $profile in
  debug) flags=() ;;
  release) flags=(--release) ;;
  *) echo 'Usage : ./package.sh [debug|release]' >&2; exit 2 ;;
esac
cargo build --locked --workspace "${flags[@]}"
version=$(awk -F '"' '/^version = / {print $2; exit}' Cargo.toml)
name=echo-native
out="$PWD/target/packages/$profile"
mkdir -p "$out"
work=$(mktemp -d)
trap 'rm -rf "$work"' EXIT
root="$work/root"
install -Dm644 crates/echo-oshare/LICENSE-YuKongA "$root/usr/share/licenses/$name/LICENSE-YuKongA"
for bin in echo-ui echo-rc echo-oshare; do
  install -Ds "target/$profile/$bin" "$root/usr/bin/$bin"
done
install -Dm644 crates/echo-ui/src/logo.png "$root/usr/share/pixmaps/$name.png"
mkdir -p "$root/usr/share/applications"
cat > "$root/usr/share/applications/$name.desktop" <<EOF
[Desktop Entry]
Type=Application
Name=Écho
Exec=/usr/bin/echo-ui
Icon=$name
Categories=Utility;
Terminal=false
EOF
glibc=$(readelf --version-info "$root"/usr/bin/* | grep -oE 'GLIBC_[0-9.]+' | sort -Vu | tail -1)
mkdir -p "$work/control"
cat > "$work/control/control" <<EOF
Package: $name
Version: $version-1
Architecture: amd64
Maintainer: Écho <echo@localhost>
Depends: libc6 (>= ${glibc#GLIBC_}), libgcc-s1, libstdc++6, libxkbcommon0, libwayland-client0, libfontconfig1, libvulkan1, libopus0, libpulse0, libyuv0
Recommends: adb, scrcpy, zenity, coreutils
Description: Bureau Écho Wayland et contrôle local Rust
 Miroir et transferts Wi-Fi sur une connexion OPPO commune.
EOF
(
  cd "$work"
  printf '2.0\n' > debian-binary
  tar --owner=0 --group=0 -czf control.tar.gz -C control .
  tar --owner=0 --group=0 -czf data.tar.gz -C root .
  ar rcs package.deb debian-binary control.tar.gz data.tar.gz
  mv package.deb "$out/${name}_${version}-1_amd64.deb"
)
cat > "$work/package.spec" <<EOF
Name: $name
Version: $version
Release: 1
Summary: Bureau Écho Wayland et contrôle local Rust
License: LicenseRef-Proprietary AND MIT
Requires: libxkbcommon, wayland-libs, fontconfig, vulkan-loader
Requires: opus, pulseaudio-libs, libyuv
Recommends: android-tools, scrcpy, zenity, coreutils
%global debug_package %{nil}
%description
Miroir et transferts Wi-Fi sur une connexion OPPO commune.
%install
mkdir -p %{buildroot}
cp -a $root/usr %{buildroot}/
%files
/usr/bin/echo-ui
/usr/bin/echo-rc
/usr/bin/echo-oshare
%license /usr/share/licenses/$name/LICENSE-YuKongA
/usr/share/applications/$name.desktop
/usr/share/pixmaps/$name.png
EOF
rpmbuild -bb --define "_topdir $work/rpm" "$work/package.spec"
cp "$work/rpm/RPMS/x86_64/"*.rpm "$out/"
(cd "$out" && sha256sum "${name}_${version}-1_amd64.deb" "${name}-${version}-1.x86_64.rpm" > SHA256SUMS)
printf 'Paquets : %s\n' "$out"
