"""Leuchtrand: durchsichtige, klickdurchlässige Ebene über dem Bildschirm (wlr-layer-shell), gezeichnet auf der GPU.

Eigener Prozess mit dem System-Python. Der Rand folgt dem fokussierten Fenster, denn dorthin wird eingefügt.
"""
from __future__ import annotations

import json
import math
import os
import socket
import sys
import threading
import time
from pathlib import Path

import gi

for _name, _version in (("Gdk", "4.0"), ("Gsk", "4.0"), ("Graphene", "1.0"), ("Gtk", "4.0")):
    gi.require_version(_name, _version)
gi.require_version("Gtk4LayerShell", "1.0")
from gi.repository import Gdk, GLib, Graphene, Gsk, Gtk, Gtk4LayerShell as Layer  # noqa: E402

sys.path.insert(0, str(Path(__file__).resolve().parent))
import ipc  # noqa: E402

COLORS = {
    "arming": (0.62, 0.64, 0.72),  # Mikrofon wird vorbereitet
    "recording": (0.49, 0.36, 1.00),
    "processing": (1.00, 0.58, 0.16),
    "done": (0.22, 0.84, 0.48),
    "info": (0.62, 0.64, 0.72),
    "error": (1.00, 0.27, 0.27),
}
FLASH_S = {"done": 0.45, "info": 1.0, "error": 1.6}


def hypr(command: str) -> dict:
    path = f"{os.environ['XDG_RUNTIME_DIR']}/hypr/{os.environ['HYPRLAND_INSTANCE_SIGNATURE']}/.socket.sock"
    with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as s:
        s.settimeout(0.5)
        s.connect(path)
        s.sendall(f"j/{command}".encode())
        data = b""
        while chunk := s.recv(65536):
            data += chunk
    return json.loads(data)


class Edge(Gtk.Widget):
    def __init__(self) -> None:
        super().__init__(hexpand=True, vexpand=True, can_target=False)
        self.rect: tuple[float, float, float, float] | None = None  # None = ganzer Bildschirm
        self.radius = 0.0
        self.color = [0.0, 0.0, 0.0]
        self.alpha = 0.0
        self.level = 0.0
        self.pulse = 0.0

    def do_snapshot(self, snap: Gtk.Snapshot) -> None:
        if self.alpha < 0.01:
            return
        x, y, w, h = self.rect or (0, 0, self.get_width(), self.get_height())
        rr = Gsk.RoundedRect()
        rr.init_from_rect(Graphene.Rect().init(x, y, w, h), self.radius)

        def rgba(a: float) -> Gdk.RGBA:
            c = Gdk.RGBA()
            c.red, c.green, c.blue = self.color
            c.alpha = max(0.0, min(1.0, a * self.alpha))
            return c

        strength = 0.45 + 0.15 * self.pulse + 0.40 * self.level
        snap.append_inset_shadow(rr, rgba(strength), 0, 0, 3 + 10 * self.level, 46 + 50 * self.level)
        snap.append_inset_shadow(rr, rgba(strength), 0, 0, 1, 14)
        edge = rgba(0.95)
        snap.append_border(rr, [2.5] * 4, [edge] * 4)


class Glow:
    def __init__(self, app: Gtk.Application) -> None:
        self.state, self.mode, self.strength = "idle", "window", 1.0
        self.flash: tuple[str, float] | None = None
        self.level = 0.0
        self.monitor = ""
        self.last_tick = self.last_geometry = 0.0
        self.ticking = False
        self.win = Gtk.Window(application=app, decorated=False)
        self.win.add_css_class("selfwhisper-glow")
        css = Gtk.CssProvider()
        css.load_from_string("window.selfwhisper-glow { background: transparent; box-shadow: none; }")
        Gtk.StyleContext.add_provider_for_display(Gdk.Display.get_default(), css, 900)
        Layer.init_for_window(self.win)
        Layer.set_namespace(self.win, "selfwhisper-glow")
        Layer.set_layer(self.win, Layer.Layer.OVERLAY)
        for e in (Layer.Edge.TOP, Layer.Edge.BOTTOM, Layer.Edge.LEFT, Layer.Edge.RIGHT):
            Layer.set_anchor(self.win, e, True)
        Layer.set_exclusive_zone(self.win, -1)
        Layer.set_keyboard_mode(self.win, Layer.KeyboardMode.NONE)
        self.edge = Edge()
        self.win.set_child(self.edge)
        self.win.connect("realize", lambda *_: self._click_through())
        threading.Thread(target=self._listen, daemon=True).start()

    def _click_through(self) -> None:
        import cairo

        surface = self.win.get_surface()
        surface.set_input_region(cairo.Region())
        surface.connect("layout", lambda s, *_: s.set_input_region(cairo.Region()))

    def _listen(self) -> None:
        try:
            for ev in ipc.events():
                GLib.idle_add(self.on_event, ev)
        except OSError:
            pass
        GLib.idle_add(lambda: os._exit(0))  # Dienst weg: der Dienst startet den Rand selbst neu

    def on_event(self, ev: dict) -> bool:
        kind = ev["ev"]
        if kind == "state":
            self.state, self.mode, self.strength = ev["state"], ev["glow"], ev["glow_strength"] / 100
            if self.state in ("arming", "recording"):
                self.flash = None
        elif kind == "level":
            self.level = max(self.level * 0.6, ev["v"])
        elif kind == "flash":
            self.flash = (ev["kind"], time.monotonic() + FLASH_S.get(ev["kind"], 1.0))
        if self.target() and not self.ticking:
            self.show()
        return False

    def target(self) -> str | None:
        if self.mode == "off":
            return None
        if self.state in ("arming", "recording"):
            return self.state
        if self.flash and time.monotonic() < self.flash[1]:
            return self.flash[0]
        return "processing" if self.state == "processing" else None

    def show(self) -> None:
        self.geometry(first=True)
        self.edge.color = list(COLORS[self.target() or "info"])
        self.ticking, self.last_tick = True, time.monotonic()
        self.win.present()
        self.edge.add_tick_callback(self.tick)

    def geometry(self, first: bool = False) -> None:
        """Position des fokussierten Fensters relativ zu seinem Monitor; ohne Fenster der ganze Bildschirm."""
        self.last_geometry = time.monotonic()
        try:
            win = hypr("activewindow")
            mons = hypr("monitors")
            mon = next((m for m in mons if (m["id"] == win["monitor"] if win.get("address") else m["focused"])), mons[0])
            if first or mon["name"] != self.monitor:
                self.monitor = mon["name"]
                for m in Gdk.Display.get_default().get_monitors():
                    if m.get_connector() == mon["name"]:
                        Layer.set_monitor(self.win, m)
            if self.mode == "window" and win.get("address"):
                self.edge.rect = (win["at"][0] - mon["x"], win["at"][1] - mon["y"], *win["size"])
                full = win.get("fullscreen")
                self.edge.radius = 0 if full else float(hypr("getoption decoration:rounding").get("int", 0))
            else:
                self.edge.rect, self.edge.radius = None, 0.0
        except (OSError, ValueError, KeyError, IndexError) as e:
            print("Fensterposition nicht abfragbar:", e, file=sys.stderr)
            self.edge.rect, self.edge.radius = None, 0.0

    def tick(self, _w, _clock) -> bool:
        now = time.monotonic()
        dt, self.last_tick = min(0.1, now - self.last_tick), now
        if now - self.last_geometry > 0.15:
            self.geometry()
        name = self.target()
        k = 1 - math.exp(-dt * 12)
        e = self.edge
        if name:
            e.color = [c + (t - c) * k for c, t in zip(e.color, COLORS[name])]
        e.alpha += ((self.strength if name else 0.0) - e.alpha) * k
        self.level *= math.exp(-dt * 5)
        e.level += ((self.level if name == "recording" else 0.0) - e.level) * k
        e.pulse = 0.5 + 0.5 * math.sin(now * (6 if name == "processing" else 2.5))
        e.queue_draw()
        if not name and e.alpha < 0.01:
            self.ticking = False
            self.win.set_visible(False)
            return False
        return True


def main() -> None:
    os.environ.pop("LD_PRELOAD", None)  # nur dieser Prozess braucht es
    app = Gtk.Application(application_id="de.selfwhisper.Glow")
    keep: list[Glow] = []

    def activate(a: Gtk.Application) -> None:
        a.hold()
        keep.append(Glow(a))

    app.connect("activate", activate)
    app.run([])


if __name__ == "__main__":
    main()
