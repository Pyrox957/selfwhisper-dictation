from __future__ import annotations

import threading
from concurrent.futures import Future
from datetime import date, datetime
from types import SimpleNamespace

import numpy as np

from selfwhisper import meeting
from selfwhisper.meeting import MeetingSession, TranscriptWriter, note_filename, unique_path


def test_finalize_sorts_and_formats(tmp_path):
    path = tmp_path / "t.md"
    started = datetime(2026, 10, 10, 14, 30, 5)
    w = TranscriptWriter(path, started)
    w.add(3723.4, "Gegenüber", "Spät")
    w.add(5.0, "Gegenüber", "Zweite")
    w.add(5.0, "Ich", "Erste")
    w.add(1.0, "Ich", "   ")  # leer -> entfällt
    # Zeilen stehen sofort in der Datei
    assert "[01:02:03] **Gegenüber:** Spät" in path.read_text(encoding="utf-8")

    body = w.finalize(datetime(2026, 10, 10, 15, 35, 9))
    assert body.splitlines() == [
        "[00:00:05] **Ich:** Erste",
        "[00:00:05] **Gegenüber:** Zweite",
        "[01:02:03] **Gegenüber:** Spät",
    ]
    text = path.read_text(encoding="utf-8")
    assert text.startswith("# Meeting-Transkript 2026-10-10 14:30\n- Ich = Mikrofon, Gegenüber = Systemaudio\n")
    assert "- Start: 14:30:05 · Ende: 15:35:09" in text
    assert text.endswith(body + "\n")


def test_note_filename():
    day = date(2026, 10, 10)
    assert (
        note_filename("# 2026-10-10 — Abstimmung: Server/Migration", day)
        == "Meeting_2026-10-10_Abstimmung_ServerMigration.md"
    )
    assert note_filename("", day) == "Meeting_2026-10-10_Meeting.md"
    assert note_filename("# 2026-10-10 — ### ", day) == "Meeting_2026-10-10_Meeting.md"
    long = note_filename("# 2026-10-10 — " + "Wort " * 30, day)
    assert len(long) <= len("Meeting_2026-10-10_.md") + 60


def test_unique_path(tmp_path):
    assert unique_path(tmp_path, "a.md") == tmp_path / "a.md"
    (tmp_path / "a.md").write_text("x")
    assert unique_path(tmp_path, "a.md") == tmp_path / "a_2.md"
    (tmp_path / "a_2.md").write_text("x")
    assert unique_path(tmp_path, "a.md") == tmp_path / "a_3.md"


class _FakeStt:
    def submit(self, audio, priority):
        fut: Future = Future()
        fut.set_result("hallo welt")
        return fut


class _FakeCapture:
    """Liefert beim Start synchron 1 s Ton + 1 s Stille in 100-ms-Blöcken."""

    def __init__(self, source, device, on_block, on_error=None):
        self.source = source
        self.on_block = on_block
        self.error = None
        self.ready = threading.Event()
        self.samples_captured = 0

    def start(self):
        tone = (0.3 * np.sin(np.linspace(0, 200, 1600))).astype(np.float32)
        silence = np.zeros(1600, np.float32)
        for i in range(20):
            self.on_block(tone if i < 10 else silence)
        self.ready.set()

    def stop(self):
        pass

    def is_alive(self):
        return False

    def join(self, timeout=None):
        pass


def test_session_end_to_end_without_summary(tmp_path, monkeypatch):
    monkeypatch.setattr(meeting, "StreamCapture", _FakeCapture)
    monkeypatch.setattr(meeting, "webrtc_is_speech", lambda: (lambda f: float(np.sqrt(np.mean(f**2))) > 0.05))
    cfg = SimpleNamespace(
        audio=SimpleNamespace(mic="", speaker=""),
        meeting=SimpleNamespace(
            output_dir=str(tmp_path), summary=False, keep_audio=True, summary_model="", summary_effort="",
            vault_folder="Inbox", timeout_s=5,
        ),
        agent=SimpleNamespace(vault=""),
        claude=SimpleNamespace(path=""),
    )
    toasts: list[tuple[str, str]] = []
    finished = threading.Event()
    s = MeetingSession(cfg, _FakeStt(), lambda t, m: toasts.append((t, m)), finished.set)
    assert s.phase == "idle"
    s.start()
    assert s.phase == "recording"
    t = s.stop(summarize=False)
    assert s.stop() is t  # idempotent
    t.join(10)
    assert finished.is_set()
    assert s.phase == "done" and s.pending == 0

    transcripts = list(tmp_path.glob("*_Transkript.md"))
    assert len(transcripts) == 1
    text = transcripts[0].read_text(encoding="utf-8")
    assert "**Ich:** hallo welt" in text and "**Gegenüber:** hallo welt" in text
    assert len(list(tmp_path.glob("*_ich.wav"))) == 1
    assert len(list(tmp_path.glob("*_gegenueber.wav"))) == 1
    assert toasts == []


def test_start_failure_cleans_up(tmp_path, monkeypatch):
    class _Broken(_FakeCapture):
        def start(self):
            self.error = OSError("kein Loopback")
            self.ready.set()

    monkeypatch.setattr(meeting, "StreamCapture", _Broken)
    monkeypatch.setattr(meeting, "webrtc_is_speech", lambda: (lambda f: False))
    cfg = SimpleNamespace(
        audio=SimpleNamespace(mic="", speaker=""),
        meeting=SimpleNamespace(output_dir=str(tmp_path), keep_audio=False),
    )
    s = MeetingSession(cfg, _FakeStt(), lambda t, m: None, lambda: None)
    try:
        s.start()
    except RuntimeError as e:
        assert "kein Loopback" in str(e)
    else:
        raise AssertionError("RuntimeError erwartet")
    assert s.phase == "idle"
    assert list(tmp_path.iterdir()) == []
