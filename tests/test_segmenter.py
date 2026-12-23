import sys

import numpy as np

from selfwhisper.segmenter import FRAME, SAMPLE_RATE, SpeechSegmenter, webrtc_is_speech

SR = SAMPLE_RATE


def tone(seconds: float) -> np.ndarray:
    t = np.arange(int(seconds * SR)) / SR
    return (0.5 * np.sin(2 * np.pi * 440 * t)).astype(np.float32)


def silence(seconds: float) -> np.ndarray:
    return np.zeros(int(seconds * SR), np.float32)


def energy_vad(frame: np.ndarray) -> bool:
    return float(np.sqrt(np.mean(frame**2))) > 0.05


def run(audio: np.ndarray, block: int = 1600) -> list:
    seg = SpeechSegmenter(energy_vad)
    out = []
    for i in range(0, len(audio), block):
        out += seg.feed(audio[i:i + block])
    out += seg.flush()
    return out


def test_two_segments():
    audio = np.concatenate([tone(1.0), silence(1.0), tone(0.5)])
    segs = run(audio)
    assert len(segs) == 2
    assert abs(segs[0].start_s - 0.0) <= 0.2
    assert abs(segs[0].end_s - 1.0) <= 0.2
    assert abs(segs[1].start_s - 2.0) <= 0.2
    assert abs(segs[1].end_s - 2.5) <= 0.2
    for s in segs:
        assert abs(len(s.audio) / SR - (s.end_s - s.start_s)) < 1e-3


def test_arbitrary_block_sizes():
    audio = np.concatenate([tone(1.0), silence(1.0), tone(0.5)])
    ref = run(audio)
    odd = run(audio, block=777)
    assert len(odd) == len(ref) == 2
    for a, b in zip(ref, odd):
        assert abs(a.start_s - b.start_s) < 1e-6
        assert abs(a.end_s - b.end_s) < 1e-6


def test_long_tone_is_split_gapless():
    segs = run(tone(50.0))
    assert len(segs) >= 3
    for s in segs:
        assert s.end_s - s.start_s <= 20.0 + 1e-6
    assert segs[0].start_s == 0.0
    for a, b in zip(segs, segs[1:]):
        assert abs(a.end_s - b.start_s) < 1e-6
    assert abs(segs[-1].end_s - 50.0) <= 0.1


def test_blip_is_discarded():
    audio = np.concatenate([silence(1.0), tone(0.1), silence(1.5)])
    assert run(audio) == []


def test_flush_returns_open_segment():
    seg = SpeechSegmenter(energy_vad)
    audio = np.concatenate([silence(0.5), tone(1.0)])
    assert seg.feed(audio) == []
    out = seg.flush()
    assert len(out) == 1
    assert abs(out[0].start_s - 0.5) <= 0.2
    assert abs(out[0].end_s - 1.5) <= 0.1
    assert seg.flush() == []


class FakeVadModule:
    """Steht für webrtcvad: merkt sich den Spitzenwert (0..1) jedes Frames, der bei der VAD ankommt."""

    def __init__(self) -> None:
        self.heard: list[float] = []

    def Vad(self, aggressiveness: int):  # noqa: N802 - Name von webrtcvad
        return self

    def is_speech(self, pcm: bytes, rate: int) -> bool:
        self.heard.append(float(np.max(np.abs(np.frombuffer(pcm, "<i2").astype(np.float32)))) / 32767)
        return True


def frame(amp: float) -> np.ndarray:
    return (amp * np.sin(2 * np.pi * 440 * np.arange(FRAME) / SR)).astype(np.float32)


def test_vad_hears_a_quiet_recording_at_working_level(monkeypatch):
    fake = FakeVadModule()
    monkeypatch.setitem(sys.modules, "webrtcvad", fake)
    is_speech = webrtc_is_speech()
    is_speech(frame(0.02))  # leises Mikrofon: Spitze bei -34 dBFS
    assert abs(fake.heard[0] - 10 ** (-3 / 20)) < 0.01


def test_vad_level_follows_the_loudest_sample_so_far_and_never_attenuates(monkeypatch):
    fake = FakeVadModule()
    monkeypatch.setitem(sys.modules, "webrtcvad", fake)
    is_speech = webrtc_is_speech()
    for amp in (0.02, 0.2, 0.02, 0.9):
        is_speech(frame(amp))
    assert abs(fake.heard[1] - 10 ** (-3 / 20)) < 0.01  # lauterer Frame: wieder auf Arbeitspegel
    assert abs(fake.heard[2] - 0.02 * 10 ** (-3 / 20) / 0.2) < 0.005  # Pause danach bleibt im Verhältnis leise
    assert abs(fake.heard[3] - 0.9) < 0.01  # schon lauter als der Arbeitspegel: unverändert


def test_vad_does_not_raise_bare_noise(monkeypatch):
    fake = FakeVadModule()
    monkeypatch.setitem(sys.modules, "webrtcvad", fake)
    webrtc_is_speech()(frame(0.003))  # -50 dBFS: noch kein Signal
    assert abs(fake.heard[0] - 0.003) < 0.0005
