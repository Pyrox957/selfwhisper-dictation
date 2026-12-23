import time
from concurrent.futures import Future

import numpy as np

from selfwhisper.live import CutPolicy, LiveDictation, PauseCutter
from selfwhisper.segmenter import SAMPLE_RATE

SR = SAMPLE_RATE


def tone(seconds: float, amp: float = 0.5) -> np.ndarray:
    t = np.arange(int(seconds * SR)) / SR
    return (amp * np.sin(2 * np.pi * 440 * t)).astype(np.float32)


def silence(seconds: float) -> np.ndarray:
    return np.zeros(int(seconds * SR), np.float32)


def energy_vad(frame: np.ndarray) -> bool:
    return float(np.sqrt(np.mean(frame**2))) > 0.05


def cuts_of(audio: np.ndarray, block: int = 1600, policy: CutPolicy = CutPolicy()) -> list[int]:
    cutter = PauseCutter(energy_vad, policy)
    out: list[int] = []
    for i in range(0, len(audio), block):
        out += cutter.feed(audio[i:i + block])
    return out


def wait_until(cond, timeout: float = 3.0) -> None:
    deadline = time.monotonic() + timeout
    while not cond():
        assert time.monotonic() < deadline, "Bedingung nicht rechtzeitig erfüllt"
        time.sleep(0.01)


# ---- PauseCutter ----------------------------------------------------------
def test_cut_lands_inside_the_pause_with_margin_on_both_sides():
    audio = np.concatenate([tone(3.0), silence(1.0), tone(3.0)])
    cuts = cuts_of(audio)
    assert len(cuts) == 1
    assert 3.0 * SR + 0.25 * SR <= cuts[0] <= 4.0 * SR - 0.25 * SR


def test_short_pause_does_not_cut():
    assert cuts_of(np.concatenate([tone(3.0), silence(0.4), tone(3.0)])) == []


def test_too_short_segment_is_not_cut_but_the_next_pause_is():
    audio = np.concatenate([tone(0.8), silence(1.0), tone(3.0), silence(1.0), tone(1.0)])
    cuts = cuts_of(audio)
    assert len(cuts) == 1
    assert abs(cuts[0] - int(5.1 * SR)) <= 0.05 * SR


def test_no_cut_in_leading_silence_or_without_speech():
    assert cuts_of(np.concatenate([silence(3.0), tone(1.0)])) == []
    assert cuts_of(silence(30.0)) == []



def test_segment_length_counts_from_the_first_word_not_from_leading_silence():
    short_first = np.concatenate([silence(3.0), tone(1.0), silence(1.0), tone(3.0)])
    assert cuts_of(short_first) == []  # erst 1,3 s Sprachstrecke: zu kurz, obwohl seit 4,3 s aufgenommen wird
    cuts = cuts_of(np.concatenate([short_first, silence(1.0), tone(1.0)]))
    assert len(cuts) == 1 and abs(cuts[0] - int(8.3 * SR)) <= 0.05 * SR


def test_long_silence_before_speech_does_not_trigger_the_hard_cut():
    assert cuts_of(np.concatenate([silence(14.0), tone(10.0)])) == []


def test_continuous_speech_is_cut_at_the_quietest_spot_before_the_limit():
    audio = tone(40.0)
    audio[int(15.0 * SR):int(15.1 * SR)] *= 0.04  # kurze Senke, zu kurz für eine Pause
    cuts = cuts_of(audio)
    assert cuts and 15.0 * SR <= cuts[0] <= 15.1 * SR
    bounds = [0, *cuts, len(audio)]
    assert all(b - a <= 16.0 * SR for a, b in zip(bounds, bounds[1:]))


def test_cuts_do_not_depend_on_block_size():
    audio = np.concatenate([tone(3.0), silence(1.0), tone(2.5), silence(0.7), tone(3.0), silence(2.0), tone(1.0)])
    reference = cuts_of(audio, block=1600)
    assert len(reference) == 3
    assert cuts_of(audio, block=777) == reference
    assert cuts_of(audio, block=len(audio)) == reference


# ---- LiveDictation --------------------------------------------------------
class FakeRecorder:
    def __init__(self) -> None:
        self.blocks: list[np.ndarray] = []

    def push(self, audio: np.ndarray, block: int = 1600) -> None:
        for i in range(0, len(audio), block):
            self.blocks.append(audio[i:i + block])

    def blocks_since(self, n: int) -> list[np.ndarray]:
        return self.blocks[n:]


class FakeStt:
    """Antwortet sofort mit t1, t2, … in der Reihenfolge der Aufrufe."""

    def __init__(self) -> None:
        self.calls: list[np.ndarray] = []

    def submit(self, audio: np.ndarray) -> Future:
        self.calls.append(audio)
        fut: Future = Future()
        fut.set_result(f"t{len(self.calls)}")
        return fut


def make_live(stt, recorder: FakeRecorder | None = None) -> LiveDictation:
    return LiveDictation(recorder or FakeRecorder(), stt.submit, PauseCutter(energy_vad), poll_s=0.005)


def test_segments_and_rest_cover_the_whole_recording_in_order():
    audio = np.concatenate([tone(3.0), silence(1.0), tone(3.0), silence(1.0), tone(1.5)])
    stt = FakeStt()
    result = make_live(stt).finish(audio)
    assert np.array_equal(np.concatenate(stt.calls), audio)  # nichts fehlt, nichts doppelt
    assert result.text == "t1 t2 t3"
    assert (result.segments, result.live, result.fallback) == (3, 0, "")
    assert abs(result.tail_s - 2.2) < 0.1  # 0,7 s Rest der Pause vor der letzten Phrase plus 1,5 s Sprache


def test_segments_are_recognised_while_still_recording():
    rec, stt = FakeRecorder(), FakeStt()
    live = make_live(stt, rec)
    live.start()
    rec.push(np.concatenate([tone(3.0), silence(1.0), tone(0.5)]))
    wait_until(lambda: len(stt.calls) == 1)  # erster Abschnitt läuft, obwohl noch nicht losgelassen wurde
    rest = np.concatenate([tone(2.5), silence(0.2)])
    rec.push(rest)
    audio = np.concatenate(rec.blocks)
    result = live.finish(audio)
    assert result.text == "t1 t2"
    assert (result.segments, result.live) == (2, 1)
    assert np.array_equal(np.concatenate(stt.calls), audio)


def test_silence_after_the_last_pause_is_not_recognised():
    audio = np.concatenate([tone(3.0), silence(2.0)])
    stt = FakeStt()
    result = make_live(stt).finish(audio)
    assert result.text == "t1"
    assert len(stt.calls) == 1 and len(stt.calls[0]) < len(audio)
    assert result.tail_s == 0.0


def test_silent_recording_needs_no_recognition():
    stt = FakeStt()
    result = make_live(stt).finish(silence(3.0))
    assert (result.text, result.fallback) == ("", "")
    assert stt.calls == []


def test_sound_the_vad_misses_is_still_recognised():
    audio = tone(3.0, amp=0.01)  # etwa -43 dBFS: für die Energie-VAD kein Sprachframe, aber hörbar
    stt = FakeStt()
    result = make_live(stt).finish(audio)
    assert result.text == "t1" and not result.fallback
    assert len(stt.calls) == 1 and len(stt.calls[0]) == len(audio)


def test_quiet_last_word_after_the_last_pause_is_not_lost():
    audio = np.concatenate([tone(3.0), silence(1.0), tone(1.0, amp=0.01)])
    stt = FakeStt()
    result = make_live(stt).finish(audio)
    assert result.text == "t1 t2"
    assert np.array_equal(np.concatenate(stt.calls), audio)


def test_rest_is_started_at_close_and_collected_later():
    audio = np.concatenate([tone(3.0), silence(1.0), tone(2.0)])
    stt = FakeStt()
    live = make_live(stt)
    live.close(audio)
    assert len(stt.calls) == 2  # der Rest läuft schon, bevor jemand auf das Ergebnis wartet
    assert live.collect(audio).text == "t1 t2"


def test_failing_segment_falls_back_to_the_whole_recording():
    audio = np.concatenate([tone(3.0), silence(1.0), tone(3.0)])
    calls: list[int] = []

    def submit(a: np.ndarray) -> Future:
        calls.append(len(a))
        fut: Future = Future()
        if len(calls) == 1:
            fut.set_exception(RuntimeError("kaputt"))
        else:
            fut.set_result("ganz")
        return fut

    result = LiveDictation(FakeRecorder(), submit, PauseCutter(energy_vad)).finish(audio)
    assert result.text == "ganz"
    assert result.fallback
    assert calls[-1] == len(audio)


def test_recording_shorter_than_already_processed_audio_falls_back():
    rec, stt = FakeRecorder(), FakeStt()
    live = make_live(stt, rec)
    live.start()
    rec.push(tone(2.0))
    wait_until(lambda: len(rec.blocks) == 20 and live._blocks_seen == 20)
    short = np.concatenate(rec.blocks)[: SR]
    result = live.finish(short)
    assert result.fallback
    assert len(stt.calls[-1]) == len(short)


def test_cancel_cancels_pending_recognitions():
    futures: list[Future] = []

    def submit(a: np.ndarray) -> Future:
        fut: Future = Future()  # wird nie fertig
        futures.append(fut)
        return fut

    rec = FakeRecorder()
    live = LiveDictation(rec, submit, PauseCutter(energy_vad), poll_s=0.005)
    live.start()
    rec.push(np.concatenate([tone(3.0), silence(1.0), tone(0.5)]))
    wait_until(lambda: len(futures) == 1)
    live.cancel()
    assert futures[0].cancelled()
