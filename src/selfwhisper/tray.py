"""Tray-Icon und Menü (pystray). Menü-Callbacks legen nur TrayCommands in die App-Queue."""
from __future__ import annotations

import logging
from dataclasses import dataclass
from typing import Any, Callable, Protocol

import pystray
import win32gui
from PIL import Image, ImageDraw

from .config import Config

log = logging.getLogger(__name__)

STATE_COLORS = {
    "idle": "#605e5c",
    "recording": "#d13438",
    "processing": "#ca5010",
    "loading": "#8a8886",
    "error": "#a4262c",
}
MODEL_LABELS = {
    "claude-haiku-5-5": "Haiku 5.5",
    "claude-sonnet-5-5": "Sonnet 5.5",
    "claude-opus-5-5": "Opus 5.5",
}
MODE_LABELS = (("push_to_talk", "Push-to-Talk"), ("toggle", "Umschalten"))
STYLE_LABELS = (("literal", "Wörtlich (nur Schreibweisen und Fachbegriffe)"), ("smooth", "Geglättet (Füllwörter und Abbrüche raus)"))
_WM_RBUTTONUP = 0x0205
_WM_CANCELMODE = 0x001F
_BALLOON_MAX = 250  # Windows kürzt Balloon-Text bei 256 Zeichen


@dataclass
class TrayCommand:
    name: str
    value: Any = None


class TrayHost(Protocol):
    def config(self) -> Config: ...
    def status_text(self) -> str: ...
    def meeting_label(self) -> tuple[str, bool]: ...  # (Text, aktiviert)
    def post(self, cmd: TrayCommand) -> None: ...


def model_label(model_id: str) -> str:
    return MODEL_LABELS.get(model_id, model_id)


def make_icon_image(state: str, meeting: bool) -> Image.Image:
    size = 64
    img = Image.new("RGBA", (size, size), (0, 0, 0, 0))
    d = ImageDraw.Draw(img)
    d.ellipse((4, 4, size - 4, size - 4), fill=STATE_COLORS.get(state, STATE_COLORS["idle"]))
    if meeting:
        r = 9  # 18 px Durchmesser
        cx = cy = size - 4 - r
        d.ellipse((cx - r - 2, cy - r - 2, cx + r + 2, cy + r + 2), fill="#ffffff")
        d.ellipse((cx - r, cy - r, cx + r, cy + r), fill="#e81123")
    return img


class _Icon(pystray.Icon):
    def _on_notify(self, wparam, lparam):  # type: ignore[override]
        # Menütexte (Status, Meeting-Dauer) erst beim Öffnen frisch auswerten – im pystray-Thread, also
        # ohne ein gerade angezeigtes Menü zu zerstören.
        if lparam == _WM_RBUTTONUP:
            try:
                self._update_menu()
            except Exception:
                log.exception("Menü-Aktualisierung fehlgeschlagen")
        return super()._on_notify(wparam, lparam)

    def stop(self):  # type: ignore[override]
        # Ein offenes Popup-Menü hält den pystray-Thread in der modalen Schleife von TrackPopupMenuEx und
        # würde WM_STOP verschlucken (Prozess bliebe als unsichtbarer Zombie mit gehaltenem Mutex stehen).
        if self._menu_hwnd:
            try:
                win32gui.PostMessage(self._menu_hwnd, _WM_CANCELMODE, 0, 0)
            except Exception:
                log.debug("WM_CANCELMODE fehlgeschlagen", exc_info=True)
        super().stop()


class Tray:
    def __init__(self, host: TrayHost):
        self.host = host
        self._state = "loading"
        self._meeting = False
        self.icon = _Icon("SelfWhisper", make_icon_image(self._state, False), "SelfWhisper", pystray.Menu(self._items))

    # -- Lebenszyklus ---------------------------------------------------
    def start(self) -> None:
        self.icon.run_detached()

    def stop(self) -> None:
        try:
            self.icon.stop()
        except Exception:
            log.exception("Tray-Stopp fehlgeschlagen")

    # -- Zustand ----------------------------------------------------------
    def set_state(self, state: str, meeting: bool) -> None:
        if (state, meeting) == (self._state, self._meeting):
            return
        self._state, self._meeting = state, meeting
        self.icon.icon = make_icon_image(state, meeting)

    def notify(self, title: str, msg: str) -> None:
        log.info("Hinweis: %s", msg)  # Toasts verschwinden schnell oder werden vom Fokusassistenten unterdrückt
        text = msg if len(msg) <= _BALLOON_MAX else msg[: _BALLOON_MAX - 1] + "…"
        try:
            self.icon.notify(text, title)
        except Exception:
            log.exception("Toast fehlgeschlagen: %s", msg)

    # -- Menü -------------------------------------------------------------
    def _cmd(self, name: str, value: Any = None) -> Callable[[Any, Any], None]:
        def callback(icon, item):
            self.host.post(TrayCommand(name, value))

        return callback

    def _radio(self, label: str, name: str, value: Any, selected: bool) -> pystray.MenuItem:
        return pystray.MenuItem(label, self._cmd(name, value), checked=lambda item, s=selected: s, radio=True)

    def _items(self) -> tuple:
        cfg = self.host.config()
        M, Menu = pystray.MenuItem, pystray.Menu
        label, label_enabled = self.host.meeting_label()

        dictation_modes = Menu(*[
            self._radio(text, "dictation_mode", mode, cfg.hotkeys.dictation_mode == mode) for mode, text in MODE_LABELS
        ])
        agent_modes = Menu(*[
            self._radio(text, "agent_mode", mode, cfg.hotkeys.agent_mode == mode) for mode, text in MODE_LABELS
        ])
        presets = Menu(*[
            self._radio(
                p.label or f"{p.backend}/{p.model}",
                "stt_preset",
                i,
                (p.backend, p.model) == (cfg.stt.backend, cfg.stt.model),
            )
            for i, p in enumerate(cfg.stt_presets)
        ])
        cleanup = Menu(
            self._radio("Aus (Rohtext)", "cleanup_model", "", not cfg.dictation.cleanup),
            *[
                self._radio(model_label(m), "cleanup_model", m, cfg.dictation.cleanup and cfg.dictation.model == m)
                for m in cfg.claude.models
            ],
        )
        styles = Menu(*[self._radio(text, "style", value, cfg.dictation.style == value) for value, text in STYLE_LABELS])
        agent_models = Menu(*[
            self._radio(model_label(m), "agent_model", m, cfg.agent.model == m) for m in cfg.claude.models
        ])
        screenshot = not cfg.agent.screenshot  # Zielwert beim Anklicken
        autostart = not cfg.general.autostart

        return (
            M(lambda item: self.host.status_text(), None, enabled=False),
            Menu.SEPARATOR,
            M("Diktat-Modus", dictation_modes),
            M("Agent-Modus", agent_modes),
            M("Sprachmodell", presets),
            M("Diktat-Nachbearbeitung", cleanup),
            M("Diktat-Stil", styles),
            M("Erkennung schon während der Aufnahme", self._cmd("streaming", not cfg.dictation.streaming),
              checked=lambda item: cfg.dictation.streaming),
            M("Diktate protokollieren (Audio + Text lokal)", self._cmd("history", not cfg.dictation.history),
              checked=lambda item: cfg.dictation.history),
            M("Agent-Modell", agent_models),
            M("Screenshot an Agent senden", self._cmd("screenshot", screenshot),
              checked=lambda item: cfg.agent.screenshot),
            Menu.SEPARATOR,
            M(label, self._cmd("meeting_toggle"), enabled=label_enabled),
            M("Meetings-Ordner öffnen", self._cmd("open_meetings")),
            M("Diktat-Protokoll öffnen", self._cmd("open_history")),
            Menu.SEPARATOR,
            M("Mit Windows starten", self._cmd("autostart", autostart), checked=lambda item: cfg.general.autostart),
            M("Einstellungen öffnen", self._cmd("open_config")),
            M("Einstellungen neu laden", self._cmd("reload")),
            M("Log öffnen", self._cmd("open_log")),
            Menu.SEPARATOR,
            M("Beenden", self._cmd("quit")),
        )
