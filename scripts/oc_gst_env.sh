# Environnement GStreamer du plan média de cast-service, sans root.
# À sourcer : source scripts/oc_gst_env.sh
# Installe le prefix au premier usage (tools/oc_gst_bootstrap.sh) puis exporte
# GI_TYPELIB_PATH (GstWebRTC/GstSdp), GST_PLUGIN_PATH (libgstnice) et LD_LIBRARY_PATH.

# Mode installé (paquet système) : les typelibs/plugins viennent des paquets
# gir1.2-gst-* / gstreamer1.0-*, aucun préfixe local ni bootstrap.
if [ "${OC_GST_SYSTEM:-0}" = 1 ]; then
  return 0 2>/dev/null || exit 0
fi

_oc_gst_here="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
_oc_gst_root="$(cd "$_oc_gst_here/.." && pwd)"

export OC_GST_PREFIX="${OC_GST_PREFIX:-$HOME/.local/share/oconnect/gst-sysroot}"
_oc_gst_multiarch="${OC_GST_MULTIARCH:-$(dpkg-architecture -qDEB_HOST_MULTIARCH 2>/dev/null || gcc -dumpmachine 2>/dev/null || echo x86_64-linux-gnu)}"
_oc_gst_girepo="$OC_GST_PREFIX/usr/lib/$_oc_gst_multiarch/girepository-1.0"
_oc_gst_plugins="$OC_GST_PREFIX/usr/lib/$_oc_gst_multiarch/gstreamer-1.0"

if [ ! -f "$_oc_gst_girepo/GstWebRTC-1.0.typelib" ]; then
  if [ -f "$_oc_gst_root/tools/oc_gst_bootstrap.sh" ]; then
    bash "$_oc_gst_root/tools/oc_gst_bootstrap.sh"
  else
    # Arborescence sans sources du bootstrap (paquet / /opt incomplet) :
    # on utilise les typelibs/plugins GStreamer installés par le système.
    OC_GST_SYSTEM=1
  fi
fi

if [ "${OC_GST_SYSTEM:-0}" = 1 ]; then
  unset _oc_gst_here _oc_gst_root _oc_gst_multiarch _oc_gst_girepo _oc_gst_plugins
  return 0 2>/dev/null || exit 0
fi

export GI_TYPELIB_PATH="$_oc_gst_girepo${GI_TYPELIB_PATH:+:$GI_TYPELIB_PATH}"
export LD_LIBRARY_PATH="$OC_GST_PREFIX/usr/lib/$_oc_gst_multiarch:$OC_GST_PREFIX/usr/lib${LD_LIBRARY_PATH:+:$LD_LIBRARY_PATH}"
export GST_PLUGIN_PATH="$_oc_gst_plugins${GST_PLUGIN_PATH:+:$GST_PLUGIN_PATH}"

unset _oc_gst_here _oc_gst_root _oc_gst_multiarch _oc_gst_girepo _oc_gst_plugins
