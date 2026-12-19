"""Capture des événements de la fenêtre miroir (X11) vers le contrôle PC -> tél.

La fenêtre miroir 17.x est une fenêtre X11 créée par `glimagesink` (titre
« OpenGL renderer », ou « O+ Connect mirror » si un conteneur Gtk est utilisé).
Ce module l'attache **sans la modifier** : il interroge X11 (curseur, focus,
touches) et traduit les gestes en commandes `KmsInputServer` via le moteur
(`kms_move` / `kms_click` / `kms_input_text` / `kms_key` / `kms_scroll`).

Sans `DISPLAY` (tests headless, serveur) ou avec `DSP_MIRROR_INPUT=0`, la
capture est un no-op silencieux. Titre surveillé surchargeable par
`DSP_MIRROR_INPUT_TITLE` (expression régulière) ; cadence `DSP_MIRROR_INPUT_FPS`
(défaut 60). Répétition automatique : `DSP_MIRROR_REPEAT_DELAY` (défaut 0.5 s)
et `DSP_MIRROR_REPEAT_INTERVAL` (défaut 0.05 s).
"""

from __future__ import annotations

import asyncio
import ctypes
import ctypes.util
import os
import re
import threading
import time
from typing import Any, Callable, Optional

from . import kms

X11_BUTTON1_MASK = 1 << 8
X11_BUTTON2_MASK = 1 << 9
X11_BUTTON3_MASK = 1 << 10
X11_SHIFT_MASK = 1

# X11 keysyms -> noms de touches KMS (`vk_code` / `WINDOWS_VK`).
KEYSYM_NAMES = {
    0xFF08: "backspace",
    0xFF09: "tab",
    0xFF0D: "enter",
    0xFF1B: "escape",
    0xFFFF: "delete",
    0xFF50: "home",
    0xFF57: "end",
    0xFF55: "pageup",
    0xFF56: "pagedown",
    0xFF51: "left",
    0xFF52: "up",
    0xFF53: "right",
    0xFF54: "down",
}
KEYSYM_MODIFIERS = {
    0xFFE1: "shift", 0xFFE2: "shift", 0xFFE3: "ctrl", 0xFFE4: "ctrl",
    0xFFE9: "alt", 0xFFEA: "alt", 0xFFEB: "meta", 0xFFEC: "meta",
}


class MirrorInputMapper:
    """Conversion pure géométrie fenêtre X11 -> repère téléphone (testable sans X11)."""

    def __init__(self, phone_width: int = 1272, phone_height: int = 2772) -> None:
        self.phone_width = int(phone_width)
        self.phone_height = int(phone_height)

    def fraction(self, x: float, y: float, win_w: float, win_h: float) -> tuple[float, float]:
        if win_w <= 0 or win_h <= 0:
            return 0.0, 0.0
        return (min(max(float(x) / float(win_w), 0.0), 1.0),
                min(max(float(y) / float(win_h), 0.0), 1.0))

    def point(self, x: float, y: float, win_w: float, win_h: float) -> tuple[float, float]:
        fx, fy = self.fraction(x, y, win_w, win_h)
        return self.phone_width * fx, self.phone_height * fy

    @staticmethod
    def buttons_from_mask(mask: int) -> tuple[bool, bool, bool]:
        return (bool(mask & X11_BUTTON1_MASK),
                bool(mask & X11_BUTTON2_MASK),
                bool(mask & X11_BUTTON3_MASK))

    @staticmethod
    def key_edges(previous: bytes, current: bytes) -> list[tuple[int, bool]]:
        """Différence de deux cartes clavier (`XQueryKeymap`, 32 octets)."""
        edges: list[tuple[int, bool]] = []
        size = min(len(previous), len(current), 32)
        for byte_index in range(size):
            changed = previous[byte_index] ^ current[byte_index]
            if not changed:
                continue
            for bit in range(8):
                if changed & (1 << bit):
                    keycode = byte_index * 8 + bit
                    edges.append((keycode, bool(current[byte_index] & (1 << bit))))
        return edges


def keysym_event(keysym: int) -> Optional[tuple[str, Any]]:
    """Classe un keysym X11 : `("key", nom)` pour une touche spéciale,
    `("text", caractère)` pour un caractère imprimable, `("mod", nom)` pour un
    modificateur, None si non géré."""
    if keysym in KEYSYM_MODIFIERS:
        return ("mod", KEYSYM_MODIFIERS[keysym])
    if keysym in KEYSYM_NAMES:
        return ("key", KEYSYM_NAMES[keysym])
    if 0x20 <= keysym <= 0x7E:
        return ("text", chr(keysym))
    if 0xA0 <= keysym <= 0xFF:
        return ("text", chr(keysym))
    return None


class KeyRepeater:
    """Répétition automatique d'une touche tenue (pure, testable sans X11).

    L'état est indexé par keycode X11 : un changement de Shift entre l'appui et
    le relâchement ne casse pas l'arrêt de la répétition.
    """

    def __init__(self, delay: Optional[float] = None,
                 interval: Optional[float] = None) -> None:
        self.delay = (self._env_seconds("DSP_MIRROR_REPEAT_DELAY", 0.5)
                      if delay is None else max(0.0, float(delay)))
        self.interval = (self._env_seconds("DSP_MIRROR_REPEAT_INTERVAL", 0.05, 0.001)
                         if interval is None else max(0.001, float(interval)))
        self._keycode: Optional[int] = None
        self._kind: Optional[str] = None
        self._value: Optional[str] = None
        self._shift = False
        self._next: Optional[float] = None

    @staticmethod
    def _env_seconds(name: str, default: float, minimum: float = 0.0) -> float:
        try:
            return max(minimum, float(os.environ.get(name, default)))
        except ValueError:
            return default

    def press(self, keycode: int, kind: str, value: str, now: float,
              shift: bool = False) -> None:
        if kind == "mod" or (kind == "key" and value in ("ctrl", "alt", "meta", "shift")):
            return
        if kind not in ("text", "key"):
            return
        self._keycode = int(keycode)
        self._kind = kind
        self._value = str(value)
        self._shift = bool(shift)
        self._next = float(now) + self.delay

    def release(self, keycode: int) -> None:
        if self._keycode == int(keycode):
            self.reset()

    def reset(self) -> None:
        self._keycode = None
        self._kind = None
        self._value = None
        self._shift = False
        self._next = None

    def due(self, now: float) -> Optional[dict]:
        if self._keycode is None or self._next is None or float(now) < self._next:
            return None
        self._next = float(now) + self.interval
        if self._kind == "text":
            event = {"kind": "text", "text": self._value, "repeat": True}
            if self._shift:
                event["shift"] = True
            return event
        return {"kind": "key", "name": self._value, "pressed": True, "repeat": True}


def press_held_modifier(held: dict[str, set[int]], name: str,
                        keycode: int) -> dict:
    """Mémorise le keycode du modificateur et renvoie l'événement d'appui."""
    held.setdefault(name, set()).add(int(keycode))
    return {"kind": "key", "name": name, "pressed": True}


def release_held_modifier(held: dict[str, set[int]], name: str,
                          keycode: int) -> Optional[dict]:
    """Retire le keycode ; ne renvoie le relâchement qu'au dernier keycode tenu."""
    codes = held.get(name)
    if codes is None:
        return None
    codes.discard(int(keycode))
    if codes:
        return None
    held.pop(name, None)
    return {"kind": "key", "name": name, "pressed": False}


def release_held_modifiers(held: dict[str, set[int]]) -> list[dict]:
    """Vide `held` et renvoie les événements de relâchement des modificateurs."""
    events = [{"kind": "key", "name": name, "pressed": False}
              for name in sorted(held)]
    held.clear()
    return events


class X11MirrorCapture:
    """Thread de capture X11 sur la fenêtre miroir, sans modifier cette fenêtre."""

    def __init__(self, on_event: Callable[[dict], None], *,
                 title_pattern: str = r"(OpenGL renderer|O\+ Connect mirror|Lecteur vidéo)",
                 mapper: Optional[MirrorInputMapper] = None,
                 fps: float = 60.0,
                 log: Optional[Callable[[str], None]] = None) -> None:
        self.on_event = on_event
        self.title_pattern = re.compile(title_pattern)
        self.mapper = mapper or MirrorInputMapper()
        self.period = 1.0 / max(5.0, float(fps))
        self.log = log or (lambda _msg: None)
        self._lib = None
        self._dpy = None
        self._root = 0
        self._window = 0
        self._win_rect = (0, 0, 0, 0)
        self._last_scan = 0.0
        self._last_pos: Optional[tuple[int, int]] = None
        self._last_mask = 0
        self._last_buttons = (False, False, False)
        self._last_keymap = bytes(32)
        self._keymap_ready = False
        self._grab_window = 0
        self._held_mods: dict[str, set[int]] = {}
        self.repeater = KeyRepeater()
        raw_xid = os.environ.get("DSP_MIRROR_INPUT_XID", "").strip()
        try:
            self._forced_window = int(raw_xid, 0) if raw_xid else 0
        except ValueError:
            self._forced_window = 0
        self._stop = threading.Event()
        self._thread: Optional[threading.Thread] = None
        self._error_ref = None

    def available(self) -> bool:
        if not os.environ.get("DISPLAY"):
            return False
        try:
            self._load()
        except Exception as exc:  # noqa: BLE001
            self.log(f"capture miroir indisponible : {exc!r}")
            return False
        return self._dpy is not None

    def _load(self) -> None:
        if self._lib is not None:
            return
        lib = ctypes.CDLL(ctypes.util.find_library("X11") or "libX11.so.6")
        lib.XOpenDisplay.restype = ctypes.c_void_p
        lib.XOpenDisplay.argtypes = [ctypes.c_char_p]
        lib.XDefaultRootWindow.restype = ctypes.c_ulong
        lib.XDefaultRootWindow.argtypes = [ctypes.c_void_p]
        lib.XQueryTree.argtypes = [ctypes.c_void_p, ctypes.c_ulong,
                                   ctypes.POINTER(ctypes.c_ulong),
                                   ctypes.POINTER(ctypes.c_ulong),
                                   ctypes.POINTER(ctypes.POINTER(ctypes.c_ulong)),
                                   ctypes.POINTER(ctypes.c_uint)]
        lib.XFetchName.argtypes = [ctypes.c_void_p, ctypes.c_ulong,
                                   ctypes.POINTER(ctypes.c_char_p)]
        lib.XGetWindowAttributes.argtypes = [ctypes.c_void_p, ctypes.c_ulong,
                                             ctypes.POINTER(_XWindowAttributes)]
        lib.XTranslateCoordinates.argtypes = [
            ctypes.c_void_p, ctypes.c_ulong, ctypes.c_ulong,
            ctypes.c_int, ctypes.c_int, ctypes.POINTER(ctypes.c_int),
            ctypes.POINTER(ctypes.c_int), ctypes.POINTER(ctypes.c_ulong)]
        lib.XQueryPointer.argtypes = [
            ctypes.c_void_p, ctypes.c_ulong, ctypes.POINTER(ctypes.c_ulong),
            ctypes.POINTER(ctypes.c_ulong), ctypes.POINTER(ctypes.c_int),
            ctypes.POINTER(ctypes.c_int), ctypes.POINTER(ctypes.c_int),
            ctypes.POINTER(ctypes.c_int), ctypes.POINTER(ctypes.c_uint)]
        lib.XQueryKeymap.argtypes = [ctypes.c_void_p, ctypes.POINTER(ctypes.c_char * 32)]
        lib.XGetInputFocus.argtypes = [ctypes.c_void_p, ctypes.POINTER(ctypes.c_ulong),
                                       ctypes.POINTER(ctypes.c_int)]
        lib.XkbKeycodeToKeysym.restype = ctypes.c_ulong
        lib.XkbKeycodeToKeysym.argtypes = [ctypes.c_void_p, ctypes.c_ubyte,
                                           ctypes.c_int, ctypes.c_int]
        lib.XGrabButton.argtypes = [ctypes.c_void_p, ctypes.c_uint, ctypes.c_uint,
                                    ctypes.c_ulong, ctypes.c_int, ctypes.c_uint,
                                    ctypes.c_int, ctypes.c_int, ctypes.c_ulong,
                                    ctypes.c_ulong]
        lib.XUngrabButton.argtypes = [ctypes.c_void_p, ctypes.c_uint, ctypes.c_uint,
                                      ctypes.c_ulong]
        lib.XPending.argtypes = [ctypes.c_void_p]
        lib.XNextEvent.argtypes = [ctypes.c_void_p, ctypes.POINTER(_XEvent)]
        lib.XSync.argtypes = [ctypes.c_void_p, ctypes.c_int]
        lib.XFree.argtypes = [ctypes.c_void_p]
        lib.XCloseDisplay.argtypes = [ctypes.c_void_p]
        err_type = ctypes.CFUNCTYPE(ctypes.c_int, ctypes.c_void_p, ctypes.c_void_p)
        lib.XSetErrorHandler.restype = ctypes.c_void_p
        lib.XSetErrorHandler.argtypes = [err_type]
        self._error_ref = err_type(lambda _d, _e: 0)
        lib.XSetErrorHandler(self._error_ref)
        self._lib = lib
        dpy = lib.XOpenDisplay(None)
        if not dpy:
            raise RuntimeError("XOpenDisplay a échoué")
        self._dpy = dpy
        self._root = int(lib.XDefaultRootWindow(dpy))

    def start(self) -> bool:
        if self._thread is not None and self._thread.is_alive():
            return True
        if not self.available():
            return False
        self._stop.clear()
        self._thread = threading.Thread(target=self._loop, daemon=True,
                                        name="mirror-input-x11")
        self._thread.start()
        self.log(f"capture miroir X11 démarrage (titre ~ {self.title_pattern.pattern})")
        return True

    def stop(self) -> None:
        self._stop.set()
        thread = self._thread
        if thread is not None and thread.is_alive() and thread is not threading.current_thread():
            thread.join(timeout=1.0)
        self._thread = None
        self._release_window()
        if self._dpy and self._lib is not None:
            try:
                self._lib.XCloseDisplay(self._dpy)
            except Exception:  # noqa: BLE001
                pass
        self._dpy = None

    # ---------------------------------------------------------- fenêtre
    def _window_title(self, window: int) -> str:
        name = ctypes.c_char_p()
        if not self._lib.XFetchName(self._dpy, window, ctypes.byref(name)):
            return ""
        if not name.value:
            return ""
        try:
            return name.value.decode("utf-8", "replace")
        finally:
            self._lib.XFree(name)

    def _collect_windows(self, window: int, depth: int,
                         out: list[tuple[int, int, int]]) -> None:
        """Parcourt l'arbre X11 : sous mutter, le frame et le client Gtk portent
        le même titre ; le client est l'enfant (profondeur > frame)."""
        if depth > 6:
            return
        attrs = _XWindowAttributes()
        if self._lib.XGetWindowAttributes(self._dpy, window, ctypes.byref(attrs)):
            if attrs.map_state == 2 and attrs.width > 0 and attrs.height > 0:
                title = self._window_title(window)
                if title and self.title_pattern.search(title):
                    out.append((depth, attrs.width * attrs.height, window))
        root_ret = ctypes.c_ulong()
        parent = ctypes.c_ulong()
        children = ctypes.POINTER(ctypes.c_ulong)()
        count = ctypes.c_uint()
        if not self._lib.XQueryTree(self._dpy, window, ctypes.byref(root_ret),
                                    ctypes.byref(parent), ctypes.byref(children),
                                    ctypes.byref(count)):
            return
        try:
            for index in range(count.value):
                self._collect_windows(int(children[index]), depth + 1, out)
        finally:
            if children:
                self._lib.XFree(children)

    def _find_window(self) -> int:
        lib = self._lib
        if self._forced_window:
            attrs = _XWindowAttributes()
            if (lib.XGetWindowAttributes(self._dpy, self._forced_window,
                                         ctypes.byref(attrs))
                    and attrs.map_state == 2 and attrs.width > 0
                    and attrs.height > 0):
                return self._forced_window
            return 0
        found: list[tuple[int, int, int]] = []
        self._collect_windows(self._root, 0, found)
        if not found:
            return 0
        # Le client Gtk/GL (profondeur la plus grande) plutôt que le frame
        # mutter qui le contient et porte le même titre.
        found.sort(key=lambda item: (item[0], item[1]))
        return found[-1][2]

    def _window_rect(self, window: int) -> tuple[int, int, int, int]:
        lib = self._lib
        attrs = _XWindowAttributes()
        if not lib.XGetWindowAttributes(self._dpy, window, ctypes.byref(attrs)):
            return (0, 0, 0, 0)
        x = ctypes.c_int()
        y = ctypes.c_int()
        child = ctypes.c_ulong()
        lib.XTranslateCoordinates(self._dpy, window, self._root, 0, 0,
                                  ctypes.byref(x), ctypes.byref(y), ctypes.byref(child))
        return (x.value, y.value, attrs.width, attrs.height)

    def _emit_modifier_releases(self) -> None:
        for event in release_held_modifiers(self._held_mods):
            self.on_event(event)

    def _release_window(self) -> None:
        self._emit_modifier_releases()
        if self._grab_window and self._lib is not None and self._dpy:
            for button in (4, 5):
                try:
                    self._lib.XUngrabButton(self._dpy, button, 0, self._grab_window)
                except Exception:  # noqa: BLE001
                    pass
            try:
                self._lib.XSync(self._dpy, 0)
            except Exception:  # noqa: BLE001
                pass
        self._grab_window = 0
        self._window = 0
        self._win_rect = (0, 0, 0, 0)
        self._last_pos = None
        self._last_mask = 0
        self._last_buttons = (False, False, False)
        self._last_keymap = bytes(32)
        self._keymap_ready = False
        self.repeater.reset()

    def _attach(self, window: int) -> None:
        if window == self._window:
            return
        self._release_window()
        self._window = window
        if window:
            rect = self._window_rect(window)
            self._win_rect = rect
            try:
                for button in (4, 5):
                    self._lib.XGrabButton(self._dpy, button, 0, window, 1,
                                          (1 << 2) | (1 << 3), 1, 1, 0, 0)
                self._lib.XSync(self._dpy, 0)
                self._grab_window = window
            except Exception:  # noqa: BLE001
                self._grab_window = 0
            self.log(f"fenêtre miroir attachée xid=0x{window:x} "
                     f"rect={rect[0]},{rect[1]} {rect[2]}x{rect[3]}")
        else:
            self.log("fenêtre miroir absente (attente)")

    # ------------------------------------------------------------ boucle
    def _loop(self) -> None:
        while not self._stop.is_set():
            now = time.monotonic()
            if now - self._last_scan >= 0.5 or not self._window:
                self._last_scan = now
                self._attach(self._find_window())
            if self._window:
                try:
                    self._poll_window()
                except Exception as exc:  # noqa: BLE001
                    self.log(f"capture miroir erreur : {exc!r}")
                    self._release_window()
            self._stop.wait(self.period)

    def _parent_of(self, window: int) -> int:
        root_ret = ctypes.c_ulong()
        parent = ctypes.c_ulong()
        children = ctypes.POINTER(ctypes.c_ulong)()
        count = ctypes.c_uint()
        if not window or not self._lib.XQueryTree(
                self._dpy, window, ctypes.byref(root_ret), ctypes.byref(parent),
                ctypes.byref(children), ctypes.byref(count)):
            return 0
        if children:
            self._lib.XFree(children)
        return int(parent.value)

    def _is_focused(self, window: int) -> bool:
        focus = ctypes.c_ulong()
        revert = ctypes.c_int()
        self._lib.XGetInputFocus(self._dpy, ctypes.byref(focus), ctypes.byref(revert))
        focused = int(focus.value)
        if not focused or focused == self._root:
            return False
        for start, target in ((focused, window), (window, focused)):
            current = start
            for _ in range(16):
                if current == target:
                    return True
                current = self._parent_of(current)
                if not current:
                    break
        return False

    def _screen_pos(self) -> tuple[int, int, int]:
        root_ret = ctypes.c_ulong()
        child_ret = ctypes.c_ulong()
        rx = ctypes.c_int()
        ry = ctypes.c_int()
        wx = ctypes.c_int()
        wy = ctypes.c_int()
        mask = ctypes.c_uint()
        self._lib.XQueryPointer(self._dpy, self._root, ctypes.byref(root_ret),
                                ctypes.byref(child_ret), ctypes.byref(rx),
                                ctypes.byref(ry), ctypes.byref(wx),
                                ctypes.byref(wy), ctypes.byref(mask))
        return rx.value, ry.value, int(mask.value)

    def _drain_wheel(self) -> None:
        if not self._grab_window:
            return
        event = _XEvent()
        while self._lib.XPending(self._dpy) > 0:
            self._lib.XNextEvent(self._dpy, ctypes.byref(event))
            if event.type != 4:
                continue
            button = int(event.xkey.keycode)
            if button not in (4, 5):
                continue
            if self._window and self._win_rect[2] > 0 and self._win_rect[3] > 0:
                x, y, _ = self._screen_pos()
                rx, ry = self._win_rect[0], self._win_rect[1]
                fx, fy = self.mapper.fraction(x - rx, y - ry,
                                              self._win_rect[2], self._win_rect[3])
            else:
                fx = fy = 0.5
            delta = 30 if button == 4 else -30
            self.on_event({"kind": "scroll", "dx": 0, "dy": delta,
                           "fx": fx, "fy": fy})

    def _refresh_rect(self) -> tuple[int, int, int, int]:
        rect = self._window_rect(self._window)
        if rect != self._win_rect:
            self._win_rect = rect
            self._last_pos = None
        return rect

    def _poll_window(self) -> None:
        wx, wy, ww, wh = self._refresh_rect()
        if ww <= 0 or wh <= 0:
            self._release_window()
            return
        self._drain_wheel()
        x, y, mask = self._screen_pos()
        lx, ly = x - wx, y - wy
        inside = 0 <= lx < ww and 0 <= ly < wh
        buttons = self.mapper.buttons_from_mask(mask)
        if not inside:
            if any(self._last_buttons):
                for index, was in enumerate(self._last_buttons):
                    if was:
                        self.on_event({"kind": "release", "button": index})
                self._last_buttons = (False, False, False)
            self._last_pos = None
            self._last_mask = mask
            self._emit_modifier_releases()
            self.repeater.reset()
            self._keymap_ready = False
            self._last_keymap = bytes(32)
            return
        fx, fy = self.mapper.fraction(lx, ly, ww, wh)
        moved = (lx, ly) != self._last_pos
        if moved:
            self._last_pos = (lx, ly)
            self.on_event({"kind": "move", "fx": fx, "fy": fy,
                           "drag": bool(buttons[0])})
        for index, (was, now) in enumerate(zip(self._last_buttons, buttons)):
            if was == now:
                continue
            if now:
                self.on_event({"kind": "press", "button": index, "fx": fx, "fy": fy})
            else:
                self.on_event({"kind": "release", "button": index})
        self._last_buttons = buttons
        if not self._is_focused(self._window):
            self._keymap_ready = False
            self._last_keymap = bytes(32)
            self._emit_modifier_releases()
            self.repeater.reset()
            return
        current = (ctypes.c_char * 32)()
        self._lib.XQueryKeymap(self._dpy, ctypes.byref(current))
        current_bytes = bytes(current)
        if not self._keymap_ready:
            self._keymap_ready = True
            self._last_keymap = current_bytes
            return
        edges = self.mapper.key_edges(self._last_keymap, current_bytes)
        self._last_keymap = current_bytes
        shift = bool(mask & X11_SHIFT_MASK)
        now = time.monotonic()
        for keycode, pressed in edges:
            keysym = int(self._lib.XkbKeycodeToKeysym(self._dpy, keycode, 0,
                                                       1 if shift else 0))
            mapped = keysym_event(keysym)
            if mapped is None:
                continue
            kind, value = mapped
            if kind == "text":
                if pressed:
                    self.on_event({"kind": "text", "text": value, "shift": shift})
                    self.repeater.press(keycode, kind, value, now, shift)
                else:
                    self.repeater.release(keycode)
            elif kind == "key":
                self.on_event({"kind": "key", "name": value, "pressed": pressed})
                if pressed:
                    self.repeater.press(keycode, kind, value, now)
                else:
                    self.repeater.release(keycode)
            elif kind == "mod" and value != "shift":
                if pressed:
                    self.on_event(press_held_modifier(self._held_mods, value,
                                                      keycode))
                else:
                    released = release_held_modifier(self._held_mods, value,
                                                     keycode)
                    if released is not None:
                        self.on_event(released)
                if pressed:
                    self.repeater.press(keycode, kind, value, now)
                else:
                    self.repeater.release(keycode)
        repeated = self.repeater.due(now)
        if repeated is not None:
            self.on_event(repeated)


class _XWindowAttributes(ctypes.Structure):
    _fields_ = [
        ("x", ctypes.c_int), ("y", ctypes.c_int),
        ("width", ctypes.c_int), ("height", ctypes.c_int),
        ("border_width", ctypes.c_int), ("depth", ctypes.c_int),
        ("visual", ctypes.c_void_p), ("root", ctypes.c_ulong),
        ("c_class", ctypes.c_int), ("bit_gravity", ctypes.c_int),
        ("win_gravity", ctypes.c_int), ("backing_store", ctypes.c_int),
        ("backing_planes", ctypes.c_ulong), ("backing_pixel", ctypes.c_ulong),
        ("save_under", ctypes.c_int), ("colormap", ctypes.c_ulong),
        ("map_installed", ctypes.c_int), ("map_state", ctypes.c_int),
        ("all_event_masks", ctypes.c_long), ("your_event_mask", ctypes.c_long),
        ("do_not_propagate_mask", ctypes.c_long),
        ("override_redirect", ctypes.c_int), ("screen", ctypes.c_void_p),
    ]


class _XKeyEvent(ctypes.Structure):
    _fields_ = [
        ("type", ctypes.c_int), ("_pad", ctypes.c_int),
        ("serial", ctypes.c_ulong), ("send_event", ctypes.c_int),
        ("_pad2", ctypes.c_int), ("display", ctypes.c_void_p),
        ("window", ctypes.c_ulong), ("root", ctypes.c_ulong),
        ("subwindow", ctypes.c_ulong), ("time", ctypes.c_ulong),
        ("x", ctypes.c_int), ("y", ctypes.c_int),
        ("x_root", ctypes.c_int), ("y_root", ctypes.c_int),
        ("state", ctypes.c_uint), ("keycode", ctypes.c_uint),
        ("same_screen", ctypes.c_int), ("_pad3", ctypes.c_int),
    ]


class _XEvent(ctypes.Union):
    _fields_ = [("type", ctypes.c_int), ("xkey", _XKeyEvent),
                ("pad", ctypes.c_long * 24)]
