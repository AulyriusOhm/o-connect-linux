"""Fenêtre du miroir portrait, redimensionnable (X11/Gtk3).

`glimagesink` crée sinon sa propre fenêtre X11 « OpenGL renderer » que le WM
maximise (1920x1134 pour un flux 1272x2772) : le flux reste letterboxé dans une
fenêtre paysage immense. Ici on fournit au sink un XID de fenêtre Gtk dédiée
(`GstVideoOverlay.set_window_handle`) calée sur le ratio de la vidéo, avec des
hints `WM_NORMAL_HINTS` aspect min=max (redimensionnement proportionnel par le
WM) et `force-aspect-ratio=true` côté sink (jamais étirée si le WM ignore
l'aspect).
"""

from __future__ import annotations

import logging
import os
import threading
from typing import Callable, Optional

log = logging.getLogger(__name__)

MIRROR_TITLE = "O+ Connect mirror"
DEFAULT_VIDEO_SIZE = (1272, 2772)
INITIAL_HEIGHT = 720
MIN_WIDTH = 160
MIN_HEIGHT = 90


def fit_size(video_width: int, video_height: int, max_width: int, max_height: int,
             initial_height: int = INITIAL_HEIGHT) -> tuple[int, int]:
    """Taille initiale portrait/landscape qui tient dans `max_width`x`max_height`."""
    if video_width <= 0 or video_height <= 0:
        raise ValueError("dimensions vidéo invalides")
    ratio = video_width / float(video_height)
    height = min(int(initial_height), max(MIN_HEIGHT, int(max_height)))
    width = int(round(height * ratio))
    if width > max_width:
        width = max(MIN_WIDTH, int(max_width))
        height = max(MIN_HEIGHT, int(round(width / ratio)))
    elif width < MIN_WIDTH:
        width = MIN_WIDTH
        height = max(MIN_HEIGHT, int(round(width / ratio)))
    return max(MIN_WIDTH, width), max(MIN_HEIGHT, height)


class MirrorWindow:
    """Fenêtre Gtk3 sur son propre thread (boucle Gtk), XID stable."""

    def __init__(self, width: int, height: int, *,
                 title: str = MIRROR_TITLE,
                 initial_height: int = INITIAL_HEIGHT,
                 log: Callable[[str], None] = log.info) -> None:
        self.video_size = (int(width), int(height))
        self.title = title
        self.initial_height = int(initial_height)
        self.log = log
        self.xid: Optional[int] = None
        self.error: Optional[Exception] = None
        self._window = None
        self._quit = None
        self._ready = threading.Event()
        self._thread = threading.Thread(target=self._run, name="mirror-window",
                                        daemon=True)

    def start(self) -> Optional[int]:
        self._thread.start()
        if not self._ready.wait(5.0):
            self.error = RuntimeError("délai dépassé (Gtk)")
            return None
        return None if self.error is not None else self.xid

    def close(self) -> None:
        if self._quit is not None:
            from gi.repository import GLib
            GLib.idle_add(self._quit)
        if self._thread.is_alive() and self._thread is not threading.current_thread():
            self._thread.join(2.0)

    def set_video_size(self, width: int, height: int) -> None:
        """Met à jour le ratio quand les dimensions réelles décodées changent."""
        if width <= 0 or height <= 0:
            return
        new = (int(width), int(height))
        if new == self.video_size:
            return
        old_ratio = self.video_size[0] / float(self.video_size[1])
        new_ratio = new[0] / float(new[1])
        self.video_size = new
        if abs(new_ratio - old_ratio) > 1e-4 and self._quit is not None:
            from gi.repository import GLib
            GLib.idle_add(self._apply_aspect)

    def _apply_aspect(self) -> bool:
        window = self._window
        if window is None:
            return False
        from gi.repository import Gdk
        width, height = self.video_size
        ratio = width / float(height)
        geometry = Gdk.Geometry()
        geometry.min_aspect = ratio
        geometry.max_aspect = ratio
        geometry.min_width = MIN_WIDTH
        geometry.min_height = max(MIN_HEIGHT, int(round(MIN_WIDTH / ratio)))
        window.set_geometry_hints(window, geometry,
                                  Gdk.WindowHints.ASPECT | Gdk.WindowHints.MIN_SIZE)
        display = Gdk.Display.get_default()
        monitor = display.get_primary_monitor() if display else None
        if monitor is None and display is not None:
            monitor = display.get_monitor(0)
        if monitor is not None:
            area = monitor.get_workarea()
            max_width = max(MIN_WIDTH, int(area.width * 0.8))
            max_height = max(MIN_HEIGHT, int(area.height * 0.8))
        else:
            max_width, max_height = 1920, 1080
        new_width, new_height = fit_size(width, height, max_width, max_height,
                                         self.initial_height)
        window.resize(new_width, new_height)
        return False

    def _run(self) -> None:
        try:
            os.environ["GDK_BACKEND"] = "x11"
            import gi
            gi.require_version("Gtk", "3.0")
            gi.require_version("Gdk", "3.0")
            from gi.repository import Gdk, Gtk

            window = Gtk.Window(type=Gtk.WindowType.TOPLEVEL)
            window.set_title(self.title)
            window.set_wmclass("oplus-cast-mirror", "O+ Connect")
            window.set_decorated(True)
            window.set_resizable(True)
            window.set_position(Gtk.WindowPosition.CENTER)
            window.connect("delete-event", self._on_delete)
            self._window = window
            self._apply_aspect()
            window.show_all()
            display = Gdk.Display.get_default()
            if display is not None:
                display.sync()
            self.xid = window.get_window().get_xid()

            def stop() -> bool:
                self._quit = None
                self.xid = None
                window.destroy()
                Gtk.main_quit()
                return False

            self._quit = stop
            self._ready.set()
            Gtk.main()
        except Exception as exc:                       # noqa: BLE001
            self.error = exc
            if self._window is not None:
                try:
                    self._window.destroy()
                except Exception:                      # noqa: BLE001
                    pass
                self._window = None
            self._quit = None
            self._ready.set()

    def _on_delete(self, *_args) -> bool:
        if self._quit is not None:
            self._quit()
        return True
