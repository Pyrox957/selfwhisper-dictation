"""Einfügen, Musikpause, Töne, Benachrichtigungen und Tastenkürzel unter Hyprland/Omarchy."""
from __future__ import annotations

import logging
import subprocess
import time
import wave
from pathlib import Path

import numpy as np

log = logging.getLogger(__name__)

_QUIET = {"stdout": subprocess.DEVNULL, "stderr": subprocess.DEVNULL}
_SENSITIVE = "x-kde-passwordManagerHint"


def _out(cmd: list[str], timeout: float = 2.0) -> bytes:
    return subprocess.run(cmd, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, timeout=timeout, check=True).stdout


def notify(message: str) -> None:
    try:
        subprocess.Popen(["notify-send", "-a", "SelfWhisper", "-i", "selfwhisper", "SelfWhisper", message], **_QUIET)
    except OSError:
        log.exception("Benachrichtigung fehlgeschlagen")


# ---- Zwischenablage und Einfügen ----------------------------------------
def _copy(data: bytes, mime: str | None = None, sensitive: bool = False) -> None:
    cmd = ["wl-copy"] + (["--type", mime] if mime else []) + (["--sensitive"] if sensitive else [])
    subprocess.run(cmd, input=data, timeout=3, check=True, **_QUIET)


def copy_text(text: str) -> None:
    _copy(text.encode())


def _save_clipboard() -> tuple[bytes, str | None, bool] | None:
    try:
        types = _out(["wl-paste", "--list-types"]).decode().split("\n")
    except (subprocess.SubprocessError, OSError):
        return None  # leer
    types = [t for t in types if t]
    sensitive = _SENSITIVE in types
    real = [t for t in types if "/" in t and t != _SENSITIVE]
    # Dateilisten und Bilder vor Text: Text ist dort nur eine Ersatzdarstellung.
    pick = next((t for want in ("text/uri-list", "image/png", "image/", "text/plain") for t in real if t.startswith(want)),
                real[0] if real else None)
    if pick is None:
        return None
    try:
        data = _out(["wl-paste", "--no-newline", "--type", pick], 3.0)
    except (subprocess.SubprocessError, OSError):
        return None
    return data, None if pick.startswith("text/plain") else pick, sensitive


def paste_text(text: str) -> None:
    """Fügt in das fokussierte Fenster ein und stellt die Zwischenablage wieder her.

    `o.universal_paste` ist Omarchys eigenes Einfügen (Strg+V, in Terminals Strg+Shift+V). Schlägt es fehl, bleibt der
    Text in der Zwischenablage.
    """
    saved = _save_clipboard()
    _copy(text.encode(), sensitive=True)  # gehört nicht in den Verlauf des Zwischenablage-Managers
    time.sleep(0.06)
    reply = _out(["hyprctl", "dispatch", "o.universal_paste"]).decode().strip()
    if reply != "ok":
        raise RuntimeError(f"Einfügen fehlgeschlagen ({reply}); der Text liegt in der Zwischenablage")
    time.sleep(0.5)  # die Ziel-App holt den Text erst nach dem Tastendruck ab
    if saved is None:
        subprocess.run(["wl-copy", "--clear"], timeout=3, **_QUIET)
    else:
        _copy(*saved)


# ---- Musik und Videos -----------------------------------------------------
_MPRIS = "org.mpris.MediaPlayer2."
_PLAYER = ["/org/mpris/MediaPlayer2", "org.mpris.MediaPlayer2.Player"]


def pause_media() -> list[str]:
    """Hält alle laufenden Player an und gibt genau diese zurück."""
    paused = []
    try:
        names = [ln.split()[0] for ln in _out(["busctl", "--user", "--acquired", "--no-legend", "list"]).decode().splitlines()
                 if ln.startswith(_MPRIS)]
    except (subprocess.SubprocessError, OSError):
        log.warning("Medien-Player nicht abfragbar")
        return []
    for name in names:
        try:
            if b'"Playing"' in _out(["busctl", "--user", "get-property", name, *_PLAYER, "PlaybackStatus"], 1.0):
                _out(["busctl", "--user", "call", name, *_PLAYER, "Pause"], 1.0)
                paused.append(name)
        except (subprocess.SubprocessError, OSError):
            log.warning("%s nicht pausierbar", name)
    return paused


def resume_media(names: list[str]) -> None:
    for name in names:
        try:
            _out(["busctl", "--user", "call", name, *_PLAYER, "Play"], 1.0)
        except (subprocess.SubprocessError, OSError):
            log.warning("%s nicht fortsetzbar", name)


# ---- Töne -------------------------------------------------------------------
def make_sounds(folder: Path) -> dict[str, Path]:
    """Zwei leise, kurze Töne: aufsteigend = Mikrofon nimmt auf, absteigend = Aufnahme beendet."""
    rate, out = 48000, {}
    for name, freqs in {"start": (660, 880), "stop": (660, 495)}.items():
        t = np.arange(int(0.07 * rate)) / rate
        env = np.sin(np.pi * t / t[-1]) ** 2
        pcm = (np.concatenate([np.sin(2 * np.pi * f * t) * env for f in freqs]) * 0.18 * 32767).astype("<i2")
        out[name] = folder / f"{name}.wav"
        with wave.open(str(out[name]), "wb") as w:
            w.setnchannels(1)
            w.setsampwidth(2)
            w.setframerate(rate)
            w.writeframes(pcm.tobytes())
    return out


def play(path: Path) -> None:
    try:
        subprocess.Popen(["pw-play", str(path)], **_QUIET)
    except OSError:
        log.warning("Ton nicht abspielbar")


# ---- Tastenkürzel -------------------------------------------------------------
_MODS = {"ctrl": "CTRL", "shift": "SHIFT", "alt": "ALT", "win": "SUPER"}
_KEYS = {"enter": "RETURN", "esc": "ESCAPE", "page_up": "PRIOR", "page_down": "NEXT", "print_screen": "PRINT"}
_KEYS.update({k: k.upper() for k in ("space", "tab", "backspace", "insert", "delete", "home", "end", "left", "up", "right",
                                     "down", "pause", "scroll_lock", "caps_lock", "menu")})
_KEYS.update({f"f{i}": f"F{i}" for i in range(1, 25)})
_KEYS.update({c: c.upper() for c in "abcdefghijklmnopqrstuvwxyz0123456789"})


def hypr_chord(text: str) -> str:
    """"ctrl+shift+space" → "CTRL + SHIFT + SPACE"; ValueError, wenn Hyprland das so nicht binden kann."""
    parts = [p.strip().lower() for p in text.split("+")]
    mods, keys = [_MODS[p] for p in parts if p in _MODS], [p for p in parts if p not in _MODS]
    if len(keys) != 1 or keys[0] not in _KEYS:
        raise ValueError("Bitte Modifier (ctrl, shift, alt, win) plus genau eine Taste angeben, z. B. ctrl+shift+space")
    if not mods and not keys[0].startswith("f"):
        raise ValueError("Ohne ctrl, shift, alt oder win sind nur F-Tasten erlaubt")
    return " + ".join([*mods, _KEYS[keys[0]]])


def hypr_file() -> Path:
    return Path.home() / ".config" / "hypr" / "selfwhisper.lua"


def write_hotkey(text: str, cli: str) -> None:
    """Schreibt die eigene Kürzel-Datei (bindings.lua lädt sie) und lädt Hyprland neu, falls sie sich geändert hat."""
    body = "-- Von SelfWhisper erzeugt; Kürzel im Einstellungsfenster ändern.\n"
    if text.strip():
        chord = hypr_chord(text)
        body += (f'hl.unbind("{chord}")\n'  # ersetzt eine gleiche Omarchy-Belegung, sonst lösten beide aus
                 f'o.bind_hold("{chord}", "SelfWhisper: Diktat (halten oder antippen)", "{cli} press",\n'
                 f'  "SelfWhisper: Diktat beenden", "{cli} release")\n')
        if "ALT" in chord.split(" + "):
            # Apps sehen vom verschluckten Kürzel nur ein einzelnes Alt und öffnen die Menüleiste; ein Umschalt-Tipp verhindert das.
            body += (f'o.bind("{chord}", "SelfWhisper: Menüleiste nicht öffnen", function()\n'
                     '  hl.dispatch(hl.dsp.send_key_state({ mods = "ALT", key = "code:50", state = "down" }))\n'
                     '  hl.dispatch(hl.dsp.send_key_state({ mods = "ALT", key = "code:50", state = "up" }))\nend)\n')
    path = hypr_file()
    if path.exists() and path.read_text() == body:
        return
    path.write_text(body)
    subprocess.run(["hyprctl", "reload", "config-only"], timeout=5, **_QUIET)
