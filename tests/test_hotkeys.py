import pytest

from selfwhisper.hotkeys import HotkeyEvent, HotkeyMachine, parse_hotkey

LCTRL, RCTRL = 0xA2, 0xA3
LSHIFT = 0xA0
LALT = 0xA4
SPACE = 0x20
KEY_C = 0x43


class Keyboard:
    """Simuliert Tastatur: pflegt den physischen Zustand für key_is_down."""

    def __init__(self, *specs):
        self.down: set[int] = set()
        self.machine = HotkeyMachine([parse_hotkey(n, t) for n, t in specs], self.down.__contains__)

    def press(self, vk):
        self.down.add(vk)
        return self.machine.feed(vk, True)

    def release(self, vk):
        self.down.discard(vk)
        return self.machine.feed(vk, False)

    def lose(self, vk):
        """Taste verschwindet ohne Event (z. B. Sperrbildschirm)."""
        self.down.discard(vk)


def ev(name, kind):
    return [HotkeyEvent(name, kind)]


def test_parse_basic():
    spec = parse_hotkey("dictation", "ctrl+shift+space")
    assert spec.name == "dictation"
    assert spec.groups == (frozenset({0x11, 0xA2, 0xA3}), frozenset({0x10, 0xA0, 0xA1}))
    assert spec.trigger == frozenset({SPACE})


def test_parse_variants():
    assert parse_hotkey("x", "") is None
    assert parse_hotkey("x", "  ") is None
    assert parse_hotkey("x", "CTRL_R").trigger is None
    assert parse_hotkey("x", "ctrl_r").groups == (frozenset({RCTRL}),)
    assert parse_hotkey("x", "alt_gr+f9").groups == (frozenset({0xA5}),)
    assert parse_hotkey("x", "ctrl+f24").trigger == frozenset({0x87})
    assert parse_hotkey("x", "win+7").trigger == frozenset({0x37})
    assert parse_hotkey("x", "ctrl+vk:200").trigger == frozenset({200})
    assert parse_hotkey("x", "ctrl+alt+shift+m").trigger == frozenset({0x4D})


def test_parse_errors():
    with pytest.raises(ValueError) as e:
        parse_hotkey("agent", "ctrl+bogus")
    assert str(e.value) == "Unbekannte Taste 'bogus' in Hotkey 'agent'"
    with pytest.raises(ValueError) as e:
        parse_hotkey("agent", "ctrl+a+b")
    assert str(e.value) == "Mehr als eine Nicht-Modifier-Taste in Hotkey 'agent'"
    with pytest.raises(ValueError):
        parse_hotkey("agent", "ctrl+vk:abc")


def test_ptt_down_up_suppresses_trigger():
    kb = Keyboard(("dictation", "ctrl+shift+space"))
    assert kb.press(LCTRL) == ([], False)
    assert kb.press(LSHIFT) == ([], False)
    assert kb.press(SPACE) == (ev("dictation", "down"), True)
    assert kb.press(SPACE) == ([], True)  # Auto-Repeat
    assert kb.press(SPACE) == ([], True)
    assert kb.release(SPACE) == (ev("dictation", "up"), True)
    assert kb.release(LSHIFT) == ([], False)
    assert kb.release(LCTRL) == ([], False)


def test_late_trigger_up_after_modifier_up_is_suppressed():
    kb = Keyboard(("dictation", "ctrl+shift+space"))
    kb.press(LCTRL)
    kb.press(LSHIFT)
    kb.press(SPACE)
    assert kb.release(LSHIFT) == (ev("dictation", "up"), False)
    assert kb.press(SPACE) == ([], True)  # Repeat nach Modifier-up
    assert kb.release(SPACE) == ([], True)
    assert kb.release(LCTRL) == ([], False)
    # Danach wieder normal: Space ohne Modifier wird durchgereicht
    assert kb.press(SPACE) == ([], False)
    assert kb.release(SPACE) == ([], False)


def test_modifier_only_cancel_on_foreign_key():
    kb = Keyboard(("agent", "ctrl_r"))
    assert kb.press(RCTRL) == (ev("agent", "down"), False)
    assert kb.press(KEY_C) == (ev("agent", "cancel"), False)
    assert kb.release(KEY_C) == ([], False)
    assert kb.release(RCTRL) == ([], False)  # kein up nach cancel


def test_modifier_only_up():
    kb = Keyboard(("agent", "ctrl_r"))
    kb.press(RCTRL)
    assert kb.press(RCTRL) == ([], False)  # Repeat
    assert kb.release(RCTRL) == (ev("agent", "up"), False)


def test_trigger_hotkey_ignores_foreign_key_while_active():
    kb = Keyboard(("dictation", "ctrl+shift+space"))
    kb.press(LCTRL)
    kb.press(LSHIFT)
    kb.press(SPACE)
    assert kb.press(KEY_C) == ([], False)
    assert kb.release(KEY_C) == ([], False)
    assert kb.release(SPACE) == (ev("dictation", "up"), True)


def test_most_specific_spec_wins():
    kb = Keyboard(("a", "ctrl+shift+space"), ("b", "ctrl+alt+shift+space"))
    kb.press(LCTRL)
    kb.press(LALT)
    kb.press(LSHIFT)
    assert kb.press(SPACE) == (ev("b", "down"), True)
    kb.release(SPACE)
    kb.release(LALT)
    # Ohne Alt trifft nur die kürzere Spec
    assert kb.press(SPACE) == (ev("a", "down"), True)


def test_unrelated_and_incomplete_keys_pass_through():
    kb = Keyboard(("dictation", "ctrl+shift+space"))
    assert kb.press(KEY_C) == ([], False)
    kb.release(KEY_C)
    kb.press(LCTRL)
    assert kb.press(SPACE) == ([], False)  # Shift fehlt
    assert kb.release(SPACE) == ([], False)


def test_stale_pressed_key_is_cleaned_via_key_is_down():
    kb = Keyboard(("dictation", "ctrl+shift+space"))
    kb.press(LCTRL)
    kb.press(LSHIFT)
    kb.lose(LCTRL)  # Ctrl-up ging verloren
    assert kb.press(SPACE) == ([], False)
    assert LCTRL not in kb.machine.pressed


def test_two_physical_keys_of_one_modifier_group():
    kb = Keyboard(("m", "ctrl+space"))
    kb.press(LCTRL)
    kb.press(RCTRL)
    assert kb.press(SPACE) == (ev("m", "down"), True)
    assert kb.release(LCTRL) == ([], False)  # Rechtes Ctrl hält die Gruppe erfüllt
    assert kb.release(SPACE) == (ev("m", "up"), True)
