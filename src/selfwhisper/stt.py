"""Lokale Spracherkennung (onnx-asr, transcribe.cpp oder faster-whisper), serialisiert über einen Worker-Thread."""
from __future__ import annotations

import itertools
import logging
import queue
import threading
import time
from concurrent.futures import Future
from pathlib import Path
from typing import Callable, Protocol

import numpy as np

from . import paths
from .config import GeneralCfg, SttCfg
from .levels import level_gain
from .live import CutPolicy
from .onnx_models import CATALOG, ensure_files
from .segmenter import split_for_asr

log = logging.getLogger(__name__)

SAMPLE_RATE = 16000
MAX_ASR_SECONDS = 19.0  # plus Polster bleibt es unter den 20 s, die onnx-asr für die meisten Modelle als Grenze nennt
# Der istupakov-int8-Export erkennt Aufnahmen ohne Rand vor/hinter der Sprache viel schlechter (Push-to-Talk und
# VAD-Segmente sind eng geschnitten): auf deutschen FLEURS-Clips 12,0 % statt 6,0 % Wortfehler. 0,4 s Stille an beiden
# Enden beheben das; Rauschen in -50 dB wäre schlechter (8,6 %), und mit nur einer Seite bleiben 8-9 % übrig.
EDGE_PAD_S = 0.4
PRIORITY_LOAD = -1
PRIORITY_INTERACTIVE = 0
PRIORITY_MEETING = 1


class SpeechToText(Protocol):
    cut_policy: CutPolicy  # wo die Live-Erkennung ein Diktat für dieses Modell zerschneiden darf

    def transcribe(self, audio: np.ndarray) -> str:
        """audio: 16 kHz mono float32, beliebige Länge."""
        ...


def models_dir(cfg: SttCfg) -> Path:
    """Modellordner; bei fehlenden Rechten ASCII-Fallback (8.3) unter %LOCALAPPDATA%."""
    target = Path(cfg.models_dir) if cfg.models_dir else paths.default_models_dir()
    try:
        target.mkdir(parents=True, exist_ok=True)
        return target
    except PermissionError:
        fallback = paths.local_dir() / "models"
        fallback.mkdir(parents=True, exist_ok=True)
        if paths.LINUX:
            return fallback
        import win32api

        short = Path(win32api.GetShortPathName(str(fallback)))
        log.warning("Modellordner %s nicht beschreibbar – verwende %s", target, short)
        return short


def pad_edges(audio: np.ndarray) -> np.ndarray:
    """Stille vor und hinter die Aufnahme setzen (beide Seiten gleich lang)."""
    pad = np.zeros(int(EDGE_PAD_S * SAMPLE_RATE), np.float32)
    return np.concatenate([pad, np.asarray(audio, dtype=np.float32), pad])


def raise_level(audio: np.ndarray) -> np.ndarray:
    """Leise Aufnahme auf Arbeitspegel heben (Spitze bei -3 dBFS); laute und stumme bleiben, wie sie sind.

    Den Pegel eines Laptop-Mikrofons (Sprache um -35 dBFS) verträgt das Modell selbst noch, darunter verliert es:
    12 dB leiser kosten Parakeet Ultra 1,5 Prozentpunkte Abweichung auf eigenen Aufnahmen, angehoben nichts.
    """
    gain = level_gain(float(np.max(np.abs(audio)))) if len(audio) else 1.0
    return audio * np.float32(gain) if gain > 1.0 else audio


class OnnxAsrStt:
    cut_policy = CutPolicy()

    def __init__(self, cfg: SttCfg, general: GeneralCfg):
        import onnx_asr

        self.language = general.language
        path = models_dir(cfg) / "onnx-asr" / cfg.model.replace("/", "--")
        quantization = cfg.quantization or None
        if cfg.model in CATALOG:
            ensure_files(cfg.model, cfg.quantization, path)
            # Modelltyp statt Modellname: der Ordner enthält config.json, und der Name wäre für Fremd-Exporte irreführend.
            self.model = onnx_asr.load_model("nemo-conformer-tdt", path, quantization=quantization)
            self._language_kwarg = False  # Parakeet erkennt die Sprache selbst
            self._pad_edges = CATALOG[cfg.model].pad_edges
        else:
            self.model = onnx_asr.load_model(cfg.model, path, quantization=quantization)
            self._language_kwarg = any(k in cfg.model.lower() for k in ("whisper", "canary"))
            self._pad_edges = False

    def _recognize(self, audio: np.ndarray) -> str:
        kwargs: dict = {}
        audio = raise_level(audio)
        if self._pad_edges:
            audio = pad_edges(audio)
        if self.language != "auto" and self._language_kwarg:
            kwargs["language"] = self.language
        return str(self.model.recognize(audio, sample_rate=SAMPLE_RATE, **kwargs)).strip()

    def transcribe(self, audio: np.ndarray) -> str:
        if len(audio) <= MAX_ASR_SECONDS * SAMPLE_RATE:
            return self._recognize(audio)
        parts = (self._recognize(chunk) for chunk in split_for_asr(audio, MAX_ASR_SECONDS))
        return " ".join(p for p in parts if p)


def _native_log(level: int, message: str) -> None:
    if level in (2, 3):  # Warnung, Fehler; der Rest sind Puffergrößen bei jedem Aufruf
        log.warning("transcribe.cpp: %s", message.strip())


class TranscribeCppStt:
    """GGUF-Modelle über transcribe.cpp: auf der Grafikkarte (Vulkan, Metal), ohne passende Karte (viel langsamer) auf dem Prozessor."""

    # Das Modell nimmt bis zu 35 s am Stück und braucht den Zusammenhang für Satzzeichen und Großschreibung: An jeder
    # Sprechpause zerschnitten steigt die Abweichung samt Satzzeichen von 9,1 % auf 15,8 %.
    cut_policy = CutPolicy(min_segment_s=25.0, max_segment_s=33.0)

    def __init__(self, cfg: SttCfg, general: GeneralCfg):
        import transcribe_cpp

        folder = models_dir(cfg) / "gguf"
        ensure_files(cfg.model, cfg.quantization, folder)
        [(_, filename)] = CATALOG[cfg.model].files[cfg.quantization]
        transcribe_cpp.set_log_callback(_native_log)
        self.model = transcribe_cpp.Model(str(folder / filename))
        self.session = self.model.session()
        # Ohne Vorgabe erkennt das Modell die Sprache selbst; eine Sprache, die es nicht kennt, wäre ein Fehler.
        self.language = general.language if general.language in self.model.capabilities.languages else None
        log.info("transcribe.cpp rechnet auf: %s", self.model.device.description)

    def transcribe(self, audio: np.ndarray) -> str:
        return self.session.run(raise_level(audio), language=self.language, timestamps="none").text.strip()


class FasterWhisperStt:
    cut_policy = CutPolicy()

    def __init__(self, cfg: SttCfg, general: GeneralCfg):
        from faster_whisper import WhisperModel

        self.language = None if general.language == "auto" else general.language
        self.beam_size = cfg.beam_size
        self.hotwords = ", ".join(general.vocabulary) or None
        self.model = WhisperModel(
            cfg.model,
            device=cfg.device,
            compute_type=cfg.compute_type,
            download_root=str(models_dir(cfg) / "faster-whisper"),
        )

    def transcribe(self, audio: np.ndarray) -> str:
        segments, _info = self.model.transcribe(
            audio,
            language=self.language,
            beam_size=self.beam_size,
            vad_filter=True,
            condition_on_previous_text=False,
            hotwords=self.hotwords,
        )
        return " ".join(s.text.strip() for s in segments).strip()


def build_stt(cfg: SttCfg, general: GeneralCfg) -> SpeechToText:
    if cfg.backend == "onnx-asr":
        return OnnxAsrStt(cfg, general)
    if cfg.backend == "transcribe-cpp":
        return TranscribeCppStt(cfg, general)
    if cfg.backend == "faster-whisper":
        return FasterWhisperStt(cfg, general)
    raise ValueError(f"Unbekanntes STT-Backend: {cfg.backend}")


_STOP = object()


class SttService:
    """Ein Worker-Thread, PriorityQueue: interaktiv vor Meeting; Laden hat Vorrang vor allem."""

    def __init__(self, on_state: Callable[[str, str | None], None] | None = None):
        self.on_state = on_state
        self.state = "loading"
        self.last_error: str | None = None
        self._stt: SpeechToText | None = None
        self._jobs: queue.PriorityQueue = queue.PriorityQueue()
        self._seq = itertools.count()
        self._worker = threading.Thread(target=self._run, name="stt-worker", daemon=True)
        self._worker.start()

    @property
    def cut_policy(self) -> CutPolicy:
        stt = self._stt
        return stt.cut_policy if stt is not None else CutPolicy()

    def _set_state(self, state: str, error: str | None = None) -> None:
        self.state = state
        self.last_error = error
        if self.on_state is not None:
            try:
                self.on_state(state, error)
            except Exception:
                log.exception("on_state fehlgeschlagen")

    def load(self, cfg: SttCfg, general: GeneralCfg) -> None:
        self._set_state("loading")
        self._jobs.put((PRIORITY_LOAD, next(self._seq), ("load", cfg, general)))

    def submit(self, audio: np.ndarray, priority: int = PRIORITY_INTERACTIVE) -> Future:
        fut: Future = Future()
        if self.state == "error":
            fut.set_exception(RuntimeError("Sprachmodell nicht verfügbar"))
            return fut
        self._jobs.put((priority, next(self._seq), ("transcribe", audio, fut)))
        return fut

    def close(self) -> None:
        self._jobs.put((99, next(self._seq), (_STOP,)))

    def _run(self) -> None:
        while True:
            _prio, _seq, job = self._jobs.get()
            kind = job[0]
            if kind is _STOP:
                return
            if kind == "load":
                self._do_load(job[1], job[2])
            else:
                self._do_transcribe(job[1], job[2])

    def _do_load(self, cfg: SttCfg, general: GeneralCfg) -> None:
        self._stt = None
        t0 = time.perf_counter()
        try:
            stt = build_stt(cfg, general)
            stt.transcribe(np.zeros(SAMPLE_RATE, np.float32))  # Warmup
        except Exception as e:
            log.exception("Sprachmodell konnte nicht geladen werden (%s/%s)", cfg.backend, cfg.model)
            self._set_state("error", f"{type(e).__name__}: {e}")
            return
        self._stt = stt
        log.info("Sprachmodell bereit: %s/%s (%.1f s)", cfg.backend, cfg.model, time.perf_counter() - t0)
        self._set_state("ready")

    def _do_transcribe(self, audio: np.ndarray, fut: Future) -> None:
        if not fut.set_running_or_notify_cancel():
            return
        stt = self._stt
        if stt is None:
            fut.set_exception(RuntimeError("Sprachmodell nicht verfügbar"))
            return
        t0 = time.perf_counter()
        try:
            text = stt.transcribe(audio)
        except Exception as e:
            log.exception("Transkription fehlgeschlagen")
            fut.set_exception(e)
            return
        log.info("stt %d ms für %.1f s Audio", (time.perf_counter() - t0) * 1000, len(audio) / SAMPLE_RATE)
        fut.set_result(text)
