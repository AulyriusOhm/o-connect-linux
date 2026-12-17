#!/usr/bin/env bash
# Installe sans root les typelibs GI et plugins GStreamer manquants du plan média
# dans un prefix local ($OC_GST_PREFIX, par défaut ~/.local/share/oconnect/gst-sysroot).
# Idempotent : ne télécharge que ce qui manque. Usage : tools/oc_gst_bootstrap.sh

set -euo pipefail

PREFIX="${OC_GST_PREFIX:-$HOME/.local/share/oconnect/gst-sysroot}"
MULTIARCH="${OC_GST_MULTIARCH:-$(dpkg-architecture -qDEB_HOST_MULTIARCH 2>/dev/null || gcc -dumpmachine 2>/dev/null || echo x86_64-linux-gnu)}"
GIREPO="$PREFIX/usr/lib/$MULTIARCH/girepository-1.0"
PLUGINS="$PREFIX/usr/lib/$MULTIARCH/gstreamer-1.0"
CACHE="$PREFIX/debs"

# Typelibs du plan média : paquet fournisseur -> fichier témoin
TYPELIB_PACKAGES=(
  "gir1.2-gstreamer-1.0:Gst-1.0.typelib"
  "gir1.2-gst-plugins-base-1.0:GstSdp-1.0.typelib"
  "gir1.2-gst-plugins-bad-1.0:GstWebRTC-1.0.typelib"
)

# éléments requis : élément -> paquet fournisseur (téléchargé seulement s'il manque)
ELEMENT_PACKAGES=(
  "rtph265depay:gstreamer1.0-plugins-good"
  "rtph265pay:gstreamer1.0-plugins-good"
  "rtph264depay:gstreamer1.0-plugins-good"
  "rtpvp8depay:gstreamer1.0-plugins-good"
  "rtpvp9depay:gstreamer1.0-plugins-good"
  "rtpopusdepay:gstreamer1.0-plugins-good"
  "rtpopuspay:gstreamer1.0-plugins-good"
  "h265parse:gstreamer1.0-plugins-bad"
  "h264parse:gstreamer1.0-plugins-bad"
  "libde265dec:gstreamer1.0-plugins-bad"
  "openh264dec:gstreamer1.0-plugins-bad"
  "webrtcbin:gstreamer1.0-plugins-bad"
  "waylandsink:gstreamer1.0-plugins-bad"
  "vp8dec:gstreamer1.0-plugins-good"
  "vp9dec:gstreamer1.0-plugins-good"
  "qtdemux:gstreamer1.0-plugins-good"
  "autoaudiosink:gstreamer1.0-plugins-good"
  "opusdec:gstreamer1.0-plugins-base"
  "opusenc:gstreamer1.0-plugins-base"
  "audioconvert:gstreamer1.0-plugins-base"
  "audioresample:gstreamer1.0-plugins-base"
  "audiotestsrc:gstreamer1.0-plugins-base"
  "glupload:gstreamer1.0-gl"
  "glcolorconvert:gstreamer1.0-gl"
  "glimagesink:gstreamer1.0-gl"
  "nicesrc:gstreamer1.0-nice"
)

mkdir -p "$GIREPO" "$PLUGINS" "$CACHE"

need_packages=()
for entry in "${TYPELIB_PACKAGES[@]}"; do
  pkg=${entry%%:*}
  typelib=${entry##*:}
  [ -f "$GIREPO/$typelib" ] || [ -f "/usr/lib/$MULTIARCH/girepository-1.0/$typelib" ] \
    || need_packages+=("$pkg")
done

have_element() {
  gst-inspect-1.0 "$1" >/dev/null 2>&1 \
    || GST_PLUGIN_PATH="$PLUGINS${GST_PLUGIN_PATH:+:$GST_PLUGIN_PATH}" gst-inspect-1.0 "$1" >/dev/null 2>&1
}
for entry in "${ELEMENT_PACKAGES[@]}"; do
  element=${entry%%:*}
  pkg=${entry##*:}
  have_element "$element" || need_packages+=("$pkg")
done

if [ ${#need_packages[@]} -eq 0 ]; then
  echo "oc_gst: prefix complet ($PREFIX)"
  exit 0
fi

mapfile -t need_packages < <(printf '%s\n' "${need_packages[@]}" | sort -u)
echo "oc_gst: téléchargement de ${need_packages[*]} dans $PREFIX" >&2

work=$(mktemp -d)
trap 'rm -rf "$work"' EXIT
for pkg in "${need_packages[@]}"; do
  (cd "$work" && apt-get download "$pkg") || {
    echo "oc_gst: échec du téléchargement de $pkg (apt-get download indisponible ?)" >&2
    exit 1
  }
done
for deb in "$work"/*.deb; do
  dpkg-deb -x "$deb" "$PREFIX"
  cp -f "$deb" "$CACHE/"
done

echo "oc_gst: prefix prêt ($PREFIX)" >&2
