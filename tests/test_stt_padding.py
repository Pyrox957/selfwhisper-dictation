import numpy as np

from selfwhisper import stt
from selfwhisper.onnx_models import CATALOG
from selfwhisper.stt import SAMPLE_RATE, OnnxAsrStt


class RecordingModel:
    """Merkt sich, welches Audio das Modell tatsächlich bekommt."""

    def __init__(self):
        self.seen: list[np.ndarray] = []

    def recognize(self, audio, sample_rate=16000, **kwargs):
        assert sample_rate == SAMPLE_RATE
        self.seen.append(np.asarray(audio))
        return "text"


def make(pad: bool) -> tuple[OnnxAsrStt, RecordingModel]:
    s = OnnxAsrStt.__new__(OnnxAsrStt)  # ohne Modell laden
    s.model = RecordingModel()
    s.language = "de"
    s._language_kwarg = False
    s._pad_edges = pad
    return s, s.model


def test_padded_model_gets_silent_margins_around_untouched_speech():
    s, m = make(pad=True)
    speech = (0.8 * np.sin(np.linspace(0, 2000, SAMPLE_RATE))).astype(np.float32)  # 1 s, laut genug: wird nicht angehoben
    assert s.transcribe(speech) == "text"

    got = m.seen[0]
    margin = int(stt.EDGE_PAD_S * SAMPLE_RATE)
    assert len(got) == len(speech) + 2 * margin
    np.testing.assert_array_equal(got[margin:-margin], speech)  # die Sprache selbst bleibt unverändert
    assert not got[:margin].any() and not got[-margin:].any()  # Ränder sind digitale Stille


def test_unpadded_model_gets_the_audio_as_is():
    s, m = make(pad=False)
    audio = np.ones(SAMPLE_RATE, np.float32) * 0.8
    s.transcribe(audio)
    np.testing.assert_array_equal(m.seen[0], audio)


def test_quiet_audio_reaches_the_model_at_working_level_and_the_recording_stays_untouched():
    s, m = make(pad=False)
    quiet = (0.02 * np.sin(np.linspace(0, 2000, SAMPLE_RATE))).astype(np.float32)  # Spitze bei -34 dBFS
    s.transcribe(quiet)
    assert abs(float(np.max(np.abs(m.seen[0]))) - 10 ** (-3 / 20)) < 0.01
    assert abs(float(np.max(np.abs(quiet))) - 0.02) < 1e-4  # dieselben Samples gehen noch ins Protokoll


def test_silence_and_bare_noise_are_not_amplified():
    s, m = make(pad=False)
    noise = np.random.default_rng(0).normal(0, 3e-4, SAMPLE_RATE).astype(np.float32)  # Spitze unter -45 dBFS
    s.transcribe(noise)
    s.transcribe(np.zeros(SAMPLE_RATE, np.float32))
    np.testing.assert_array_equal(m.seen[0], noise)
    assert not m.seen[1].any()


def test_padded_audio_stays_below_the_model_length_limit():
    s, m = make(pad=True)
    # 3 s Sprache + 1,5 s Stille, sechsmal: lang genug (27 s), um zerlegt zu werden
    t = np.arange(3 * SAMPLE_RATE) / SAMPLE_RATE
    block = np.concatenate([(0.3 * np.sin(2 * np.pi * 300 * t)).astype(np.float32), np.zeros(int(1.5 * SAMPLE_RATE), np.float32)])
    s.transcribe(np.tile(block, 6))
    assert len(m.seen) >= 2
    assert max(len(a) for a in m.seen) <= 20 * SAMPLE_RATE


def test_only_the_edge_sensitive_export_is_padded():
    # Gemessen: der istupakov-int8-Export braucht das Polster (12,0 % gegen 6,2 % Wortfehler), Ultra nicht.
    assert CATALOG["nemo-parakeet-tdt-0.6b-v3"].pad_edges is True
    assert CATALOG["parakeet-ultra-tdt-0.6b-v3"].pad_edges is False
