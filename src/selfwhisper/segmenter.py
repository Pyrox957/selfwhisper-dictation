"""Sprach-Segmentierung (VAD) für Meeting- und Offline-Audio."""
from __future__ import annotations

from collections import deque
from dataclasses import dataclass
from typing import Callable

import numpy as np

from .levels import level_gain

SAMPLE_RATE = 16000
FRAME = 480  # 30 ms @ 16 kHz


@dataclass
class Segment:
    start_s: float
    end_s: float
    audio: np.ndarray


def webrtc_is_speech(aggressiveness: int = 2) -> Callable[[np.ndarray], bool]:
    """Closure: 480-Sample-Frame (float32) -> Sprache ja/nein. Eine Closure je Aufnahme: sie merkt sich den Pegel.

    Die VAD hört jeden Frame so laut, als wäre die Aufnahme bis hierher auf -3 dBFS ausgesteuert (Verstärkung nach
    dem bisher lautesten Sample, nie Abschwächung). Bei einem leisen Mikrofon überhört sie sonst Sprache und meldet
    Pausen mitten im Satz; das Diktat wird dann dort zerschnitten. Gemessen an 58 eigenen Aufnahmen vom
    Laptop-Mikrofon (Sprache um -32 dBFS): 146 statt 189 Abschnitte, Abweichung vom Cloud-Transkript mit Parakeet
    Ultra 17,1 statt 19,4 %, mit Parakeet v3 int8 28,2 statt 30,8 %.
    """
    import webrtcvad  # lazy

    vad = webrtcvad.Vad(aggressiveness)
    peak = 0.0

    def is_speech(frame: np.ndarray) -> bool:
        nonlocal peak
        peak = max(peak, float(np.max(np.abs(frame))))
        pcm = (np.clip(frame * level_gain(peak), -1.0, 1.0) * 32767).astype("<i2").tobytes()
        return vad.is_speech(pcm, SAMPLE_RATE)

    return is_speech


class SpeechSegmenter:
    """Schneidet einen Audiostrom anhand von Sprachpausen in Segmente."""

    def __init__(
        self,
        is_speech: Callable[[np.ndarray], bool],
        min_silence_s: float = 0.6,
        min_speech_s: float = 0.3,
        max_segment_s: float = 20.0,
        pad_s: float = 0.15,
    ) -> None:
        self._is_speech = is_speech
        self._min_silence = int(min_silence_s * SAMPLE_RATE)
        self._min_speech = int(min_speech_s * SAMPLE_RATE)
        self._max_segment = int(max_segment_s * SAMPLE_RATE)
        self._pad = int(pad_s * SAMPLE_RATE)
        self._rest = np.zeros(0, np.float32)  # Samples, die noch keinen vollen Frame ergeben
        self._pos = 0  # Samples, die bereits als Frame verarbeitet wurden
        self._preroll: deque[tuple[int, np.ndarray]] = deque(maxlen=max(1, -(-self._pad // FRAME)))
        self._reset_segment()

    def _reset_segment(self) -> None:
        self._in_seg = False
        self._frames: list[np.ndarray] = []
        self._seg_start = 0
        self._seg_len = 0
        self._speech = 0
        self._silence = 0
        self._last_speech_end = 0

    def feed(self, block: np.ndarray) -> list[Segment]:
        """Beliebig große Blöcke (float32 mono 16 kHz)."""
        block = np.asarray(block, dtype=np.float32).reshape(-1)
        data = np.concatenate((self._rest, block)) if self._rest.size else block
        out: list[Segment] = []
        n_frames = len(data) // FRAME
        for i in range(n_frames):
            self._process(data[i * FRAME:(i + 1) * FRAME], FRAME, out)
        self._rest = data[n_frames * FRAME:].copy()
        return out

    def flush(self) -> list[Segment]:
        """Restpuffer verarbeiten und das offene Segment abschließen."""
        out: list[Segment] = []
        if self._rest.size:
            n = len(self._rest)
            frame = np.zeros(FRAME, np.float32)
            frame[:n] = self._rest
            self._rest = np.zeros(0, np.float32)
            self._process(frame, n, out)
        if self._in_seg:
            self._finish(out)
        self._preroll.clear()
        return out

    def _process(self, vad_frame: np.ndarray, n: int, out: list[Segment]) -> None:
        frame = vad_frame[:n]
        start = self._pos
        self._pos += n
        speech = bool(self._is_speech(vad_frame))

        if not self._in_seg:
            if not speech:
                self._preroll.append((start, frame))
                return
            self._in_seg = True
            if self._preroll:
                self._seg_start = self._preroll[0][0]
                for _, f in self._preroll:
                    self._frames.append(f)
                    self._seg_len += len(f)
                self._preroll.clear()
            else:
                self._seg_start = start

        self._frames.append(frame)
        self._seg_len += n
        if speech:
            self._speech += n
            self._silence = 0
            self._last_speech_end = start + n
        else:
            self._silence += n
            if self._silence >= self._min_silence:
                self._finish(out)
                return

        if self._seg_len + FRAME > self._max_segment:
            self._cut(out)

    def _emit(self, out: list[Segment], end_limit: int | None) -> None:
        """Gepuffertes Segment ausgeben (falls genug Sprache); end_limit = absolutes Ende."""
        if self._speech >= self._min_speech and self._frames:
            audio = np.concatenate(self._frames)
            if end_limit is not None:
                audio = audio[: max(0, end_limit - self._seg_start)]
            if audio.size:
                out.append(
                    Segment(
                        self._seg_start / SAMPLE_RATE,
                        (self._seg_start + len(audio)) / SAMPLE_RATE,
                        audio,
                    )
                )

    def _finish(self, out: list[Segment]) -> None:
        self._emit(out, self._last_speech_end + self._pad)
        self._reset_segment()

    def _cut(self, out: list[Segment]) -> None:
        """Hartes Schneiden bei max_segment_s; nahtlos weiter mit neuem Segment."""
        self._emit(out, None)
        self._seg_start += self._seg_len
        self._frames = []
        self._seg_len = 0
        self._speech = 0


def split_for_asr(audio: np.ndarray, max_segment_s: float = 20.0) -> list[np.ndarray]:
    """Offline in sprachhaltige Teile <= max_segment_s zerlegen; leer ohne Sprache."""
    seg = SpeechSegmenter(webrtc_is_speech(), max_segment_s=max_segment_s)
    segments = seg.feed(audio) + seg.flush()
    return [s.audio for s in segments]
