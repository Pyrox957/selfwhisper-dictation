"""Erkennung während der Aufnahme.

Solange noch gesprochen wird, gehen fertige Abschnitte (bis zur nächsten Sprechpause) schon ans Sprachmodell. Nach
dem Loslassen bleibt nur der Rest nach der letzten Pause übrig; die Wartezeit hängt dann kaum noch von der Länge
des Diktats ab.

Geschnitten wird nur mitten in Sprechpausen (oder nach `max_segment_s` Sprache an der leisesten Stelle). Alle
Abschnitte zusammen sind die ganze Aufnahme; nur ein wirklich stiller Rest (kein VAD-Treffer und leiser als
`QUIET_FLOOR_DB`) bleibt weg. Geht etwas schief, wird wie früher die ganze Aufnahme nach dem Loslassen erkannt.
"""
from __future__ import annotations

import logging
import threading
from collections import deque
from concurrent.futures import Future
from dataclasses import dataclass
from typing import Callable, Protocol

import numpy as np

from .segmenter import FRAME, SAMPLE_RATE

log = logging.getLogger(__name__)

HARD_CUT_WINDOW_S = 2.0  # der harte Schnitt sucht die leiseste Stelle in den letzten Sekunden des Abschnitts
QUIET_FLOOR_DB = -60.0  # ein Rest ohne VAD-Treffer, dessen lautester 30-ms-Frame darunter bleibt, gilt als Stille


def _db(x: float) -> float:
    return -120.0 if x <= 1e-6 else 20.0 * float(np.log10(x))


@dataclass(frozen=True)
class CutPolicy:
    min_pause_s: float = 0.6  # so lange muss eine Pause mindestens dauern, damit mittendrin geschnitten wird
    min_segment_s: float = 2.0  # ein Abschnitt reicht vom ersten Sprachframe bis zum Schnitt mindestens so weit
    min_speech_s: float = 0.3  # ein Abschnitt braucht so viel Sprache, sonst wird nicht geschnitten
    max_segment_s: float = 16.0  # so viel Sprache am Stück, dann wird ohne Pause geschnitten (Modell: etwa 20 s je Aufruf)


class PauseCutter:
    """Entscheidet im Sample-Strom, wo Abschnitte enden. `feed` liefert absolute Sampleindizes, aufsteigend."""

    def __init__(self, is_speech: Callable[[np.ndarray], bool], policy: CutPolicy = CutPolicy()) -> None:
        self._is_speech = is_speech
        self._min_pause = int(policy.min_pause_s * SAMPLE_RATE)
        self._min_segment = int(policy.min_segment_s * SAMPLE_RATE)
        self._min_speech = int(policy.min_speech_s * SAMPLE_RATE)
        self._max_segment = int(policy.max_segment_s * SAMPLE_RATE)
        self._rest = np.zeros(0, np.float32)  # Samples, die noch keinen vollen Frame ergeben
        self._pos = 0  # Samples, die schon als Frame verarbeitet wurden
        self._seg_start = 0  # Beginn des offenen Abschnitts
        self._first_speech: int | None = None  # erster Sprachframe im offenen Abschnitt
        self._speech = 0  # Sprach-Samples im offenen Abschnitt
        self._peak = 0.0  # lautester Frame (RMS) im offenen Abschnitt
        self._silence_start: int | None = None  # Beginn der laufenden Pause
        self._frames: deque[tuple[int, bool, float]] = deque(maxlen=int(HARD_CUT_WINDOW_S * SAMPLE_RATE / FRAME) + 1)

    @property
    def open_speech_s(self) -> float:
        """Sprache (laut VAD) im noch nicht abgeschnittenen Rest."""
        return self._speech / SAMPLE_RATE

    @property
    def open_peak_db(self) -> float:
        """Pegel des lautesten 30-ms-Frames im noch nicht abgeschnittenen Rest (dBFS)."""
        return _db(self._peak)

    def feed(self, block: np.ndarray) -> list[int]:
        """Beliebig große Blöcke (float32 mono 16 kHz). Gibt die neu entschiedenen Schnitte zurück."""
        block = np.asarray(block, dtype=np.float32).reshape(-1)
        data = np.concatenate((self._rest, block)) if self._rest.size else block
        cuts: list[int] = []
        n_frames = len(data) // FRAME
        for i in range(n_frames):
            cut = self._frame(data[i * FRAME:(i + 1) * FRAME])
            if cut is not None:
                cuts.append(cut)
        self._rest = data[n_frames * FRAME:].copy()
        return cuts

    def _frame(self, frame: np.ndarray) -> int | None:
        start = self._pos
        end = start + FRAME
        self._pos = end
        speech = bool(self._is_speech(frame))
        rms = float(np.sqrt(np.mean(frame * frame)))
        self._frames.append((start, speech, rms))
        self._peak = max(self._peak, rms)
        if speech:
            self._speech += FRAME
            if self._first_speech is None:
                self._first_speech = start
            self._silence_start = None
        elif self._silence_start is None:
            self._silence_start = start

        if self._first_speech is None or self._speech < self._min_speech:
            return None  # vor dem Sprechbeginn wird nie geschnitten, auch nicht nach langer Stille
        if self._silence_start is not None and end - self._silence_start >= self._min_pause:
            cut = self._silence_start + self._min_pause // 2  # mitten in der Pause: auf beiden Seiten bleibt Rand
            if cut - self._first_speech >= self._min_segment:
                self._restart_at(cut)
                return cut
        if end - self._first_speech >= self._max_segment:
            return self._cut_quietest(end)
        return None

    def _cut_quietest(self, end: int) -> int:
        """Harter Schnitt: leisester Frame in den letzten Sekunden (der späteste, wenn mehrere gleich leise sind)."""
        assert self._first_speech is not None
        floor = self._first_speech + self._min_segment
        candidates = [f for f in self._frames if f[0] >= floor]
        cut = end
        if candidates:
            start, _, _ = min(candidates, key=lambda f: (f[2], -f[0]))
            cut = start + FRAME // 2
        self._restart_at(cut)
        return cut

    def _restart_at(self, cut: int) -> None:
        """Neuer offener Abschnitt ab `cut`; Sprache, Sprechbeginn und Pegel aus den schon gesehenen Frames."""
        self._seg_start = cut
        after = [f for f in self._frames if f[0] >= cut]
        speech = [f[0] for f in after if f[1]]
        self._speech = FRAME * len(speech)
        self._first_speech = speech[0] if speech else None
        self._peak = max((f[2] for f in after), default=0.0)


class _Recorder(Protocol):
    def blocks_since(self, n: int) -> list[np.ndarray]: ...


@dataclass
class LiveResult:
    text: str
    segments: int  # an das Sprachmodell gegebene Abschnitte (0 beim Rückfall)
    live: int  # davon schon vor dem Loslassen geschnitten und angestoßen
    tail_s: float  # Länge des Rests, der erst nach dem Loslassen angestoßen wurde
    fallback: str = ""  # nicht leer: warum stattdessen die ganze Aufnahme erkannt wurde

    def describe(self) -> str:
        if self.fallback:
            return f"live=aus ({self.fallback})"
        return f"live={self.live}/{self.segments} rest={self.tail_s:.1f}s"


class LiveDictation:
    """Hängt an einem laufenden Recorder, lässt fertige Abschnitte erkennen und liefert am Ende den ganzen Text.

    Ablauf: `start` → (Aufnahme) → `close(audio)` beim Loslassen → `collect(audio)` irgendwo, wo gewartet werden
    darf (`finish` = beides). `cancel` statt `close`, wenn die Aufnahme verworfen wird.
    `submit(audio)` gibt ein Future mit dem erkannten Text zurück (SttService.submit).
    """

    def __init__(
        self,
        recorder: _Recorder,
        submit: Callable[[np.ndarray], Future],
        cutter: PauseCutter,
        poll_s: float = 0.1,
    ) -> None:
        self._recorder = recorder
        self._submit = submit
        self._cutter = cutter
        self._poll_s = poll_s
        self._blocks_seen = 0  # Blöcke des Recorders, die schon durch den Cutter liefen
        self._fed = 0  # Samples, die schon durch den Cutter liefen
        self._open: list[np.ndarray] = []  # Audio des offenen Abschnitts (seit dem letzten Schnitt)
        self._open_start = 0  # absoluter Index des ersten Samples von _open
        self._jobs: list[Future] = []
        self._stop = threading.Event()
        self._thread = threading.Thread(target=self._run, name="live-dictation", daemon=True)
        self._error: BaseException | None = None
        self._closed = False
        self._fail = ""  # nicht leer: collect() erkennt die ganze Aufnahme neu (Grund fürs Log)
        self._live = 0
        self._tail_s = 0.0

    def start(self) -> None:
        self._thread.start()

    # ---- Poll-Thread ----------------------------------------------------
    def _run(self) -> None:
        try:
            while not self._stop.is_set():
                for block in self._recorder.blocks_since(self._blocks_seen):
                    self._blocks_seen += 1
                    self._consume(block)
                self._stop.wait(self._poll_s)
        except Exception as e:  # noqa: BLE001 - collect() fällt dann auf die ganze Aufnahme zurück
            log.exception("Live-Erkennung abgebrochen")
            self._error = e

    def _consume(self, block: np.ndarray) -> None:
        cuts = self._cutter.feed(block)
        self._open.append(block)
        self._fed += len(block)
        for cut in cuts:
            if not self._open:
                break
            audio = np.concatenate(self._open) if len(self._open) > 1 else self._open[0]
            n = cut - self._open_start
            if not 0 < n <= len(audio):
                continue
            self._jobs.append(self._submit(audio[:n]))
            rest = audio[n:]
            self._open = [rest] if rest.size else []
            self._open_start = cut

    def _halt(self) -> None:
        self._stop.set()
        if self._thread.is_alive():
            self._thread.join(5.0)
        if self._thread.is_alive() and self._error is None:
            self._error = RuntimeError("Poll-Thread hängt")

    # ---- Ende -----------------------------------------------------------
    def cancel(self) -> None:
        """Aufnahme verworfen: nichts mehr erkennen lassen."""
        self._halt()
        self._cancel_jobs()

    def _cancel_jobs(self) -> None:
        for fut in self._jobs:
            fut.cancel()
        self._jobs = []

    def close(self, audio: np.ndarray) -> None:
        """Beim Loslassen: Poll-Thread beenden, Rest abschneiden und seine Erkennung anstoßen. Blockiert nicht."""
        self._closed = True
        self._halt()
        if self._error is not None:
            self._fail = f"Fehler: {self._error}"
            return
        if len(audio) < self._fed:
            self._fail = "Aufnahme kürzer als verarbeitet"
            return
        self._live = len(self._jobs)
        try:
            if len(audio) > self._fed:
                self._consume(audio[self._fed:])
            tail = np.concatenate(self._open) if self._open else np.zeros(0, np.float32)
            # Nur ein stiller Rest bleibt weg: die VAD verpasst leise Sprache, darum zählt auch der Pegel.
            if tail.size and (self._cutter.open_speech_s > 0 or self._cutter.open_peak_db > QUIET_FLOOR_DB):
                self._tail_s = len(tail) / SAMPLE_RATE
                self._jobs.append(self._submit(tail))
        except Exception as e:  # noqa: BLE001
            log.exception("Live-Erkennung: Rest nicht verarbeitbar")
            self._fail = f"Fehler: {e}"

    def collect(self, audio: np.ndarray) -> LiveResult:
        """Wartet auf alle Teiltexte und verbindet sie in Reihenfolge; bei Problemen Rückfall auf die ganze Aufnahme."""
        if not self._closed:
            self.close(audio)
        if not self._fail:
            try:
                texts = [fut.result().strip() for fut in self._jobs]
                return LiveResult(" ".join(t for t in texts if t), len(self._jobs), self._live, self._tail_s)
            except Exception as e:  # noqa: BLE001
                log.warning("Live-Erkennung: Abschnitt fehlgeschlagen (%s)", e)
                self._fail = f"Abschnitt fehlgeschlagen: {type(e).__name__}"
        return self._fallback(audio, self._fail)

    def finish(self, audio: np.ndarray) -> LiveResult:
        self.close(audio)
        return self.collect(audio)

    def _fallback(self, audio: np.ndarray, reason: str) -> LiveResult:
        self._cancel_jobs()
        text = self._submit(audio).result().strip()
        return LiveResult(text, 0, 0, len(audio) / SAMPLE_RATE, reason)
