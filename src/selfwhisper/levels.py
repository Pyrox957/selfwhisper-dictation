"""Pegel einer Aufnahme: Spitze, Sprachpegel, Zeit bis zum ersten Laut und Stille am Ende.

Dient der Fehlersuche (zu leises Mikrofon, abgeschnittener Wortanfang/-ende) und speichert keinen Inhalt.
Dazu der Faktor, der eine leise Aufnahme auf Arbeitspegel hebt.
"""
from __future__ import annotations

from dataclasses import dataclass

import numpy as np

SAMPLE_RATE = 16000
FRAME = 320  # 20 ms
_FLOOR_DB = -120.0
_MIN_ACTIVE_DB = -50.0  # darunter gilt kein Frame als Sprache, egal wie leise der Raum ist
_MAX_FLOOR_DB = -40.0  # Grundrauschen höchstens so laut: bei fast durchgehender Sprache ist das 10. Perzentil schon Sprache
_ABOVE_NOISE_DB = 12.0  # Sprache muss so weit über dem Grundrauschen liegen
TARGET_PEAK = 10 ** (-3 / 20)  # Arbeitspegel: Spitze bei -3 dBFS
_MIN_PEAK = 10 ** (-45 / 20)  # leiser ist kein Signal, nur Grundrauschen


@dataclass(frozen=True)
class LevelStats:
    peak_db: float  # Spitzenpegel der ganzen Aufnahme (dBFS)
    speech_db: float  # RMS der sprachaktiven Frames (dBFS)
    onset_ms: int  # Zeit bis zum ersten sprachaktiven Frame
    tail_ms: int  # Stille nach dem letzten sprachaktiven Frame bis zum Aufnahmeende

    def describe(self) -> str:
        return f"peak={self.peak_db:.0f}dB speech={self.speech_db:.0f}dB onset={self.onset_ms}ms tail={self.tail_ms}ms"


def _db(x: float) -> float:
    return _FLOOR_DB if x <= 1e-6 else max(_FLOOR_DB, 20.0 * float(np.log10(x)))


def level_stats(audio: np.ndarray) -> LevelStats:
    """audio: float32 mono 16 kHz. Leere oder stumme Aufnahme → Pegel -120 dB, onset = tail = Gesamtdauer."""
    audio = np.asarray(audio, dtype=np.float32).reshape(-1)
    total_ms = int(len(audio) * 1000 / SAMPLE_RATE)
    if len(audio) == 0:
        return LevelStats(_FLOOR_DB, _FLOOR_DB, 0, 0)
    peak = _db(float(np.max(np.abs(audio))))
    k = len(audio) // FRAME
    if k == 0:
        return LevelStats(peak, peak, total_ms, total_ms)
    rms = np.sqrt((audio[: k * FRAME].reshape(k, FRAME) ** 2).mean(axis=1))
    floor = min(float(np.percentile(rms, 10)), 10 ** (_MAX_FLOOR_DB / 20.0))
    threshold = max(10 ** (_MIN_ACTIVE_DB / 20.0), floor * 10 ** (_ABOVE_NOISE_DB / 20.0))
    active = np.where(rms > threshold)[0]
    if active.size == 0:
        return LevelStats(peak, _db(float(np.sqrt((audio**2).mean()))), total_ms, total_ms)
    speech = _db(float(np.sqrt((rms[active] ** 2).mean())))
    onset_ms = int(active[0] * FRAME * 1000 / SAMPLE_RATE)
    tail_ms = total_ms - int((active[-1] + 1) * FRAME * 1000 / SAMPLE_RATE)
    return LevelStats(peak, speech, onset_ms, max(0, tail_ms))


def level_gain(peak: float) -> float:
    """Faktor, der ein Signal mit diesem Spitzenwert (0..1) auf -3 dBFS hebt: nie unter 1, für bloßes Rauschen 1."""
    return max(1.0, TARGET_PEAK / peak) if peak >= _MIN_PEAK else 1.0
