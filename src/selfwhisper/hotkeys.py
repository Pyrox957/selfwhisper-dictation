"""Globale Hotkeys: Parser, Zustandsautomat (rein, testbar) und pynput-Listener.

Semantik einer `HotkeySpec`:
- `groups`: je Modifier eine Gruppe (frozenset von VK-Codes, z. B. ctrl = {0x11, 0xA2, 0xA3}).
  Eine Gruppe ist erfüllt, wenn mindestens eine ihrer Tasten gedrückt ist.
- `trigger`: die eine Nicht-Modifier-Taste (frozenset, i. d. R. ein VK) oder None bei
  reinen Modifier-Hotkeys. Der Trigger zählt für „alle Bedingungen erfüllt“ wie eine
  zusätzliche Gruppe (erfüllt, wenn eine seiner Tasten gedrückt ist).
- Spezifität = Anzahl Gruppen + 1 für den Trigger; bei mehreren passenden Specs gewinnt
  die spezifischste.

pynput wird erst in `HotkeyListener.start()` importiert, damit der Automat ohne Hook läuft.
"""

from __future__ import annotations

import logging
from dataclasses import dataclass
from typing import Callable, Iterable, Literal

log = logging.getLogger(__name__)

_MODIFIERS: dict[str, frozenset[int]] = {
    "ctrl": frozenset({0x11, 0xA2, 0xA3}),
    "ctrl_l": frozenset({0xA2}),
    "ctrl_r": frozenset({0xA3}),
    "shift": frozenset({0x10, 0xA0, 0xA1}),
    "shift_l": frozenset({0xA0}),
    "shift_r": frozenset({0xA1}),
    "alt": frozenset({0x12, 0xA4, 0xA5}),
    "alt_l": frozenset({0xA4}),
    "alt_r": frozenset({0xA5}),
    "alt_gr": frozenset({0xA5}),
    "win": frozenset({0x5B, 0x5C}),
    "win_l": frozenset({0x5B}),
    "win_r": frozenset({0x5C}),
}

_KEYS: dict[str, int] = {
    "space": 0x20,
    "enter": 0x0D,
    "tab": 0x09,
    "esc": 0x1B,
    "backspace": 0x08,
    "insert": 0x2D,
    "delete": 0x2E,
    "home": 0x24,
    "end": 0x23,
    "page_up": 0x21,
    "page_down": 0x22,
    "left": 0x25,
    "up": 0x26,
    "right": 0x27,
    "down": 0x28,
    "pause": 0x13,
    "scroll_lock": 0x91,
    "caps_lock": 0x14,
    "print_screen": 0x2C,
    "menu": 0x5D,
}
_KEYS.update({f"f{i}": 0x70 + i - 1 for i in range(1, 25)})
_KEYS.update({chr(c): 0x41 + c - ord("a") for c in range(ord("a"), ord("z") + 1)})
_KEYS.update({str(d): 0x30 + d for d in range(10)})


@dataclass(frozen=True)
class HotkeySpec:
    name: str
    groups: tuple[frozenset[int], ...]
    trigger: frozenset[int] | None

    @property
    def specificity(self) -> int:
        return len(self.groups) + (1 if self.trigger is not None else 0)

    def all_keys(self) -> frozenset[int]:
        keys: set[int] = set()
        for g in self.groups:
            keys |= g
        if self.trigger is not None:
            keys |= self.trigger
        return frozenset(keys)

    def satisfied_by(self, pressed: set[int]) -> bool:
        if self.trigger is not None and not (self.trigger & pressed):
            return False
        return all(g & pressed for g in self.groups)


@dataclass(frozen=True)
class HotkeyEvent:
    name: str
    kind: Literal["down", "up", "cancel"]


def parse_hotkey(name: str, text: str) -> HotkeySpec | None:
    """Parst z. B. "ctrl+shift+space"; leerer Text → None."""
    text = text.strip().lower()
    if not text:
        return None
    groups: list[frozenset[int]] = []
    trigger: frozenset[int] | None = None
    for raw in text.split("+"):
        tok = raw.strip()
        if tok in _MODIFIERS:
            g = _MODIFIERS[tok]
            if g not in groups:
                groups.append(g)
            continue
        vk: int | None = _KEYS.get(tok)
        if vk is None and tok.startswith("vk:"):
            try:
                n = int(tok[3:], 0)
            except ValueError:
                n = -1
            if 1 <= n <= 254:
                vk = n
        if vk is None:
            raise ValueError(f"Unbekannte Taste '{tok}' in Hotkey '{name}'")
        if trigger is not None and trigger != frozenset({vk}):
            raise ValueError(f"Mehr als eine Nicht-Modifier-Taste in Hotkey '{name}'")
        trigger = frozenset({vk})
    return HotkeySpec(name, tuple(groups), trigger)


class HotkeyMachine:
    """Reiner Zustandsautomat; `feed` liefert (Events, Event unterdrücken?)."""

    def __init__(self, specs: Iterable[HotkeySpec], key_is_down: Callable[[int], bool]):
        self.specs = list(specs)
        self.key_is_down = key_is_down
        self.pressed: set[int] = set()
        self.active: HotkeySpec | None = None
        self.suppressed_down: set[int] = set()

    def feed(self, vk: int, is_down: bool) -> tuple[list[HotkeyEvent], bool]:
        return self._down(vk) if is_down else self._up(vk)

    def _down(self, vk: int) -> tuple[list[HotkeyEvent], bool]:
        # Hängende Tasten (Sperrbildschirm, UAC) aufräumen; aktuelle Taste ausgenommen.
        for k in [k for k in self.pressed if k != vk and not self.key_is_down(k)]:
            self.pressed.discard(k)
        repeat = vk in self.pressed
        self.pressed.add(vk)

        active = self.active
        if active is not None:
            if active.trigger is not None and vk in active.trigger:
                return [], True
            if active.trigger is None and vk not in active.all_keys():
                self.active = None
                return [HotkeyEvent(active.name, "cancel")], False
            return [], False

        if repeat:
            return [], vk in self.suppressed_down

        best: HotkeySpec | None = None
        for spec in self.specs:
            if vk not in spec.all_keys() or not spec.satisfied_by(self.pressed):
                continue
            if best is None or spec.specificity > best.specificity:
                best = spec
        if best is None:
            return [], False
        self.active = best
        suppress = best.trigger is not None and vk in best.trigger
        if suppress:
            self.suppressed_down.add(vk)
        return [HotkeyEvent(best.name, "down")], suppress

    def _up(self, vk: int) -> tuple[list[HotkeyEvent], bool]:
        self.pressed.discard(vk)
        events: list[HotkeyEvent] = []
        active = self.active
        if active is not None and vk in active.all_keys() and not active.satisfied_by(self.pressed):
            self.active = None
            events.append(HotkeyEvent(active.name, "up"))
        suppress = vk in self.suppressed_down
        self.suppressed_down.discard(vk)
        return events, suppress


def _async_key_is_down(vk: int) -> bool:
    import ctypes

    return bool(ctypes.windll.user32.GetAsyncKeyState(vk) & 0x8000)


class HotkeyListener:
    """pynput-Low-Level-Hook; im Hook nur Automat + `on_event` (queue.put_nowait)."""

    def __init__(self, specs: Iterable[HotkeySpec], on_event: Callable[[HotkeyEvent], None]):
        self.machine = HotkeyMachine(specs, _async_key_is_down)
        self.on_event = on_event
        self._listener = None

    def start(self) -> None:
        from pynput import keyboard

        if self._listener is not None:
            return
        self._listener = keyboard.Listener(win32_event_filter=self._filter)
        self._listener.start()

    def stop(self) -> None:
        listener, self._listener = self._listener, None
        if listener is not None:
            listener.stop()

    def _filter(self, msg: int, data) -> bool:
        suppress = False
        try:
            if not data.flags & 0x12:  # injiert (LLKHF_INJECTED | LLKHF_LOWER_IL_INJECTED)
                if msg in (0x100, 0x104):
                    down = True
                elif msg in (0x101, 0x105):
                    down = False
                else:
                    return False
                events, suppress = self.machine.feed(data.vkCode, down)
                for ev in events:
                    self.on_event(ev)
        except Exception:
            log.exception("Fehler im Hotkey-Hook")
            return False
        if suppress and self._listener is not None:
            self._listener.suppress_event()  # wirft SuppressException; pynput fängt sie
        return False
