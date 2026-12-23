"""Linux-Dienst ohne echtes Mikrofon, Modell oder Desktop."""
import sys
from concurrent.futures import Future
from types import SimpleNamespace

import numpy as np
import pytest

if not sys.platform.startswith("linux"):
    pytest.skip("nur Linux", allow_module_level=True)

from selfwhisper.config import ConfigError, ConfigStore
from selfwhisper.linux import desktop, service


def test_hypr_chord():
    assert desktop.hypr_chord("ctrl+shift+space") == "CTRL + SHIFT + SPACE"
    assert desktop.hypr_chord("win+f9") == "SUPER + F9"
    assert desktop.hypr_chord("f8") == "F8"
    for bad in ("space", "ctrl+shift", "ctrl+a+b", 'ctrl+")os.exit()', "alt_gr+x"):
        with pytest.raises(ValueError):
            desktop.hypr_chord(bad)


class FakeMic:
    ready_at_once = True

    def __init__(self, device, on_ready, on_level, on_error):
        self.ready, self.device_name, self.mic = False, "Fake", {"bluetooth": False}
        self._on_ready = on_ready

    def start(self):
        if self.ready_at_once:
            self.ready = True
            self._on_ready()

    def stop(self, tail=True):
        return np.full(16000, 0.1, np.float32) if self.ready else np.zeros(0, np.float32)


@pytest.fixture
def svc(tmp_path, monkeypatch):
    def submit(audio, prio=0):
        f = Future()
        f.set_result("hallo welt")
        return f

    pasted, notes = [], []
    monkeypatch.setattr(service, "LinuxMic", FakeMic)
    monkeypatch.setattr(FakeMic, "ready_at_once", True)
    monkeypatch.setattr(service, "SttService", lambda on_state: SimpleNamespace(state="ready", last_error=None, submit=submit))
    monkeypatch.setattr(service.desktop, "paste_text", pasted.append)
    monkeypatch.setattr(service.desktop, "play", lambda p: None)
    monkeypatch.setattr(service.desktop, "notify", notes.append)
    monkeypatch.setattr(service.desktop, "pause_media", lambda: [])
    monkeypatch.setattr(service.paths, "runtime_dir", lambda: tmp_path)
    store = ConfigStore(tmp_path / "config.toml")
    store.set_many({"dictation.cleanup": False, "dictation.streaming": False})
    s = service.Service(store)
    s.pasted, s.notes = pasted, notes
    return s


def drain(s):
    while not s.events.empty():
        s.events.get()()


def test_hold_pastes_on_release(svc):
    svc.on_press()
    drain(svc)
    assert svc.state() == "recording"
    svc.rec.pressed -= 1  # lange gehalten
    svc.on_release()
    assert svc.state() == "processing"
    kind, _ = svc._process(*svc.jobs.get())
    svc._finished(kind, "")
    assert (kind, svc.pasted, svc.state()) == ("done", ["hallo welt"], "idle")


def test_tap_keeps_recording_until_next_press(svc):
    svc.on_press()
    svc.on_release()
    assert svc.rec.hands_free
    svc.on_press()
    assert svc.rec is None and svc.jobs.qsize() == 1
    svc.on_release()  # Loslassen des zweiten Drucks startet nichts
    assert svc.rec is None


def test_mic_not_ready_is_discarded(svc, monkeypatch):
    monkeypatch.setattr(FakeMic, "ready_at_once", False)
    svc.on_press()
    assert svc.state() == "arming"
    svc.rec.pressed -= 1
    svc.on_release()
    assert svc.state() == "idle" and svc.jobs.empty()


def test_invalid_hotkey_and_glow_not_saved(svc):
    with pytest.raises(ValueError):
        svc.set_values({"hotkeys.dictation": "space"})
    with pytest.raises(ConfigError):
        svc.set_values({"linux.glow": "disco"})
    assert svc.store.config.hotkeys.dictation == "ctrl+shift+space"
    assert svc.store.config.linux.glow == "window"
