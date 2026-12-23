import json
import wave

import numpy as np

from selfwhisper.history import DictationHistory
from selfwhisper.levels import level_stats

SR = 16000


def tone(seconds: float, amp: float = 0.2) -> np.ndarray:
    t = np.arange(int(seconds * SR)) / SR
    return (amp * np.sin(2 * np.pi * 220 * t)).astype(np.float32)


def noise(seconds: float, sigma: float = 3e-4) -> np.ndarray:
    return np.random.default_rng(0).normal(0, sigma, int(seconds * SR)).astype(np.float32)


def test_onset_and_tail_of_padded_speech():
    audio = np.concatenate([noise(0.5), tone(1.0), noise(0.3)])
    s = level_stats(audio)
    assert 480 <= s.onset_ms <= 540  # Rauschen davor
    assert 280 <= s.tail_ms <= 340
    assert -18 < s.speech_db < -16  # RMS einer Sinus-Amplitude 0,2 = -17 dB
    assert -15 < s.peak_db < -13


def test_speech_that_starts_immediately_and_stops_abruptly_shows_zero_margins():
    s = level_stats(np.concatenate([tone(1.0), noise(0.02)]))
    assert s.onset_ms == 0
    assert s.tail_ms < 60  # kein Auslaufen: Wortende eventuell abgeschnitten


def test_quiet_room_still_finds_speech_relative_to_the_noise_floor():
    # Sehr leiser Raum (−85 dB) und leise Sprache (−45 dB): über dem Grundrauschen, unter der festen Untergrenze
    quiet_speech = tone(1.0, amp=0.007)
    s = level_stats(np.concatenate([noise(0.4, 6e-5), quiet_speech, noise(0.4, 6e-5)]))
    assert 300 <= s.onset_ms <= 460


def test_silence_and_empty_audio():
    silent = level_stats(np.zeros(SR, np.float32))
    assert silent.peak_db <= -100 and silent.onset_ms == silent.tail_ms == 1000
    empty = level_stats(np.zeros(0, np.float32))
    assert empty.peak_db <= -100 and empty.onset_ms == 0


def test_history_roundtrip_and_pruning(tmp_path):
    h = DictationHistory(tmp_path / "hist", keep=2)
    audio = tone(0.5)
    names = [h.add(audio, {"raw": f"roh {i}", "final": f"fertig {i}"}) for i in range(4)]

    entries = h.entries()
    assert [e["raw"] for e in entries] == ["roh 2", "roh 3"]  # nur die letzten zwei
    assert sorted(p.name for p in (tmp_path / "hist").glob("*.wav")) == sorted(names[2:])

    with wave.open(str(tmp_path / "hist" / names[3])) as w:  # Audio lässt sich unverändert wieder lesen
        assert (w.getnchannels(), w.getsampwidth(), w.getframerate()) == (1, 2, SR)
        back = np.frombuffer(w.readframes(w.getnframes()), "<i2").astype(np.float32) / 32767.0
    assert np.max(np.abs(back - audio)) < 1e-4


def test_pruning_leaves_foreign_files_alone(tmp_path):
    folder = tmp_path / "hist"
    folder.mkdir()
    (folder / "meine_aufnahme.wav").write_bytes(b"x")
    h = DictationHistory(folder, keep=1)
    h.add(tone(0.2), {"raw": "a"})
    h.add(tone(0.2), {"raw": "b"})
    assert (folder / "meine_aufnahme.wav").exists()


def test_corrupt_index_line_is_skipped(tmp_path):
    h = DictationHistory(tmp_path, keep=5)
    h.add(tone(0.2), {"raw": "ok"})
    with open(tmp_path / "history.jsonl", "a", encoding="utf-8") as f:
        f.write("{kaputt\n")
    h.add(tone(0.2), {"raw": "auch ok"})
    assert [e["raw"] for e in h.entries()] == ["ok", "auch ok"]
    json.loads((tmp_path / "history.jsonl").read_text(encoding="utf-8").splitlines()[-1])
