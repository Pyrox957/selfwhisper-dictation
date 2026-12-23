"""Meeting-Mitschrift: Mikrofon („Ich“) + Systemaudio („Gegenüber“) live transkribieren, am Ende Notiz erzeugen."""
from __future__ import annotations

import logging
import re
import threading
import time
import wave
from concurrent.futures import Future
from datetime import date, datetime
from pathlib import Path
from typing import Callable, Literal

import numpy as np

from . import paths
from .audio import SAMPLE_RATE, StreamCapture
from .claude import (
    ClaudeError,
    ClaudeSession,
    build_command,
    resolve_claude,
    strip_single_code_fence,
    summary_args,
)
from .config import Config
from .prompts import (
    MEETING_NOTE_FALLBACK,
    read_meeting_template,
    render_meeting_system,
    write_prompt_file,
)
from .segmenter import Segment, SpeechSegmenter, webrtc_is_speech
from .stt import PRIORITY_MEETING, SttService

log = logging.getLogger(__name__)

Speaker = Literal["Ich", "Gegenüber"]
Phase = Literal["idle", "recording", "finishing", "done"]

_TITLE = "SelfWhisper"
_OPEN_TIMEOUT_S = 8.0


def _hms(seconds: float) -> str:
    s = max(0, int(seconds))
    return f"{s // 3600:02d}:{s % 3600 // 60:02d}:{s % 60:02d}"


class TranscriptWriter:
    """Wortprotokoll: Zeilen werden sofort angehängt, am Ende sortiert neu geschrieben."""

    def __init__(self, path: Path, started: datetime) -> None:
        self.path = Path(path)
        self.started = started
        self._lock = threading.Lock()
        self._entries: list[tuple[float, int, int, str]] = []  # (start_s, speaker-rang, laufende Nr., Zeile)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        with open(self.path, "w", encoding="utf-8", newline="\n") as f:
            f.write(self._head() + "\n")

    def _head(self, ended: datetime | None = None) -> str:
        lines = [
            f"# Meeting-Transkript {self.started:%Y-%m-%d %H:%M}",
            "- Ich = Mikrofon, Gegenüber = Systemaudio",
        ]
        if ended is not None:
            lines.append(f"- Start: {self.started:%H:%M:%S} · Ende: {ended:%H:%M:%S}")
        return "\n".join(lines) + "\n"

    @property
    def line_count(self) -> int:
        with self._lock:
            return len(self._entries)

    def add(self, start_s: float, speaker: Speaker, text: str) -> None:
        text = " ".join(text.split())
        if not text:
            return
        line = f"[{_hms(start_s)}] **{speaker}:** {text}"
        with self._lock:
            self._entries.append((start_s, 0 if speaker == "Ich" else 1, len(self._entries), line))
            with open(self.path, "a", encoding="utf-8", newline="\n") as f:
                f.write(line + "\n")
                f.flush()

    def finalize(self, ended: datetime) -> str:
        """Datei sortiert neu schreiben (Kopf mit Start/Ende); gibt den Body (nur Zeilen) zurück."""
        with self._lock:
            body = "\n".join(e[3] for e in sorted(self._entries, key=lambda e: e[:3]))
            with open(self.path, "w", encoding="utf-8", newline="\n") as f:
                f.write(self._head(ended))
                if body:
                    f.write("\n" + body + "\n")
        return body


_DATE_PREFIX = re.compile(r"^\d{4}-\d{2}-\d{2}\s*[—–-]\s*")
_INVALID_CHARS = re.compile(r"[^A-Za-z0-9ÄÖÜäöüß_-]")


def note_filename(h1: str, day: date) -> str:
    """'# 2026-10-10 — Abstimmung: X/Y' -> 'Meeting_2026-10-10_Abstimmung_XY.md'."""
    title = h1.strip().lstrip("#").strip()
    title = _DATE_PREFIX.sub("", title)
    title = re.sub(r"\s+", "_", title)
    title = _INVALID_CHARS.sub("", title)
    title = re.sub(r"_+", "_", title).strip("_-")
    title = title[:60].strip("_-") or "Meeting"
    return f"Meeting_{day:%Y-%m-%d}_{title}.md"


def unique_path(folder: Path, filename: str) -> Path:
    """folder/filename; bei Kollision _2, _3, … vor der Endung."""
    path = Path(folder) / filename
    if not path.exists():
        return path
    stem, suffix = path.stem, path.suffix
    n = 2
    while True:
        candidate = path.with_name(f"{stem}_{n}{suffix}")
        if not candidate.exists():
            return candidate
        n += 1


def _extract_h1(markdown: str) -> str:
    """Erste H1 außerhalb des Frontmatters, sonst ''."""
    text = markdown.lstrip("\ufeff")
    if text.startswith("---"):
        m = re.search(r"^---\s*$", text[3:], re.MULTILINE)
        if m:
            text = text[3 + m.end() :]
    m = re.search(r"^#[ \t]+(.+?)\s*$", text, re.MULTILINE)
    return m.group(0) if m else ""


class _Stream:
    """Ein Audiostrom mit eigenem Segmenter (und optional WAV-Mitschnitt)."""

    def __init__(self, speaker: Speaker, label: str, wav_path: Path | None) -> None:
        self.speaker: Speaker = speaker
        self.label = label
        self.segmenter = SpeechSegmenter(webrtc_is_speech())
        self.lock = threading.Lock()
        self.capture: StreamCapture | None = None
        self.wav_path = wav_path
        self.wav: wave.Wave_write | None = None
        if wav_path is not None:
            self.wav = wave.open(str(wav_path), "wb")
            self.wav.setnchannels(1)
            self.wav.setsampwidth(2)
            self.wav.setframerate(SAMPLE_RATE)

    def close_wav(self) -> None:
        with self.lock:
            if self.wav is not None:
                try:
                    self.wav.close()
                except Exception:  # noqa: BLE001
                    log.exception("WAV schließen fehlgeschlagen")
                self.wav = None


class MeetingSession:
    def __init__(
        self,
        cfg: Config,
        stt: SttService,
        notify: Callable[[str, str], None],
        on_finished: Callable[[], None],
    ) -> None:
        self.cfg = cfg
        self.stt = stt
        self._notify = notify
        self._on_finished = on_finished
        self.started: datetime = datetime.now()
        self._phase: Phase = "idle"
        self._state_lock = threading.Lock()
        self._cond = threading.Condition()  # schützt _pending
        self._pending = 0
        self._t0 = 0.0
        self._t_stop: float | None = None
        self._streams: list[_Stream] = []
        self._writer: TranscriptWriter | None = None
        self._stem = ""
        self._finish_thread: threading.Thread | None = None
        self._session: ClaudeSession | None = None
        self._killed = False

    # -- Zustand ----------------------------------------------------------
    @property
    def phase(self) -> Phase:
        return self._phase

    @property
    def elapsed_s(self) -> float:
        if self._phase == "idle":
            return 0.0
        end = self._t_stop if self._t_stop is not None else time.monotonic()
        return max(0.0, end - self._t0)

    @property
    def pending(self) -> int:
        with self._cond:
            return self._pending

    @property
    def transcript_path(self) -> Path | None:
        return self._writer.path if self._writer is not None else None

    def _toast(self, msg: str) -> None:
        try:
            self._notify(_TITLE, msg)
        except Exception:  # noqa: BLE001
            log.exception("Toast fehlgeschlagen")

    # -- Start --------------------------------------------------------------
    def start(self) -> None:
        if self._phase != "idle":
            raise RuntimeError("Meeting läuft bereits")
        cfg = self.cfg
        self.started = datetime.now()
        out_dir = Path(cfg.meeting.output_dir).expanduser() if cfg.meeting.output_dir else paths.default_meetings_dir()
        out_dir = out_dir.absolute()
        try:
            out_dir.mkdir(parents=True, exist_ok=True)
            self._writer = TranscriptWriter(
                unique_path(out_dir, f"{self.started:%Y-%m-%d_%H-%M}_Transkript.md"), self.started
            )
            self._stem = self._writer.path.stem.replace("_Transkript", "", 1)
            wav_ich = out_dir / f"{self._stem}_ich.wav" if cfg.meeting.keep_audio else None
            wav_gegen = out_dir / f"{self._stem}_gegenueber.wav" if cfg.meeting.keep_audio else None
            specs = (
                ("Ich", "mic", "Mikrofon", cfg.audio.mic, wav_ich),
                ("Gegenüber", "loopback", "Systemaudio (Loopback)", cfg.audio.speaker, wav_gegen),
            )
            for speaker, source, label, device, wav_path in specs:
                stream = _Stream(speaker, label, wav_path)
                self._streams.append(stream)
                stream.capture = StreamCapture(
                    source,
                    device,
                    lambda block, s=stream: self._on_block(s, block),
                    lambda err, s=stream: self._on_capture_error(s, err),
                )
            for stream in self._streams:
                stream.capture.start()
            for stream in self._streams:
                cap = stream.capture
                if not cap.ready.wait(_OPEN_TIMEOUT_S):
                    raise RuntimeError(f"{stream.label} nicht verfügbar: Gerät antwortet nicht")
                if cap.error is not None:
                    raise RuntimeError(f"{stream.label} nicht verfügbar: {cap.error}") from cap.error
        except Exception as e:
            self._abort_start()
            if isinstance(e, RuntimeError):
                raise
            raise RuntimeError(f"Meeting konnte nicht gestartet werden: {e}") from e
        self._t0 = time.monotonic()
        self._phase = "recording"
        log.info("meeting gestartet: %s", self._writer.path)

    def _abort_start(self) -> None:
        for s in self._streams:
            if s.capture is not None:
                s.capture.stop()
        for s in self._streams:
            if s.capture is not None and s.capture.is_alive():
                s.capture.join(3.0)
            s.close_wav()
            if s.wav_path is not None:
                s.wav_path.unlink(missing_ok=True)
        if self._writer is not None:
            self._writer.path.unlink(missing_ok=True)
        self._streams = []
        self._writer = None

    # -- Capture-Callbacks (Capture-Threads) ------------------------------------
    def _on_block(self, stream: _Stream, block: np.ndarray) -> None:
        try:
            with stream.lock:
                if stream.wav is not None:
                    pcm = (np.clip(block, -1.0, 1.0) * 32767).astype("<i2")
                    stream.wav.writeframes(pcm.tobytes())
                segments = stream.segmenter.feed(block)
            for seg in segments:
                self._submit(stream.speaker, seg)
        except Exception:  # noqa: BLE001 - Capture-Thread darf nicht sterben
            log.exception("Meeting-Block (%s) fehlgeschlagen", stream.speaker)

    def _on_capture_error(self, stream: _Stream, err: BaseException) -> None:
        log.error("Meeting-Aufnahme %s beendet: %s", stream.label, err)
        if self._phase == "recording":
            self._toast(f"Aufnahme unterbrochen ({stream.label}): {err}")

    def _submit(self, speaker: Speaker, seg: Segment) -> None:
        with self._cond:
            self._pending += 1
        try:
            fut = self.stt.submit(seg.audio, PRIORITY_MEETING)
        except Exception:  # noqa: BLE001
            log.exception("STT-Submit fehlgeschlagen")
            self._release()
            return
        fut.add_done_callback(lambda f, sp=speaker, t=seg.start_s: self._on_transcribed(sp, t, f))

    def _on_transcribed(self, speaker: Speaker, start_s: float, fut: Future) -> None:
        try:
            text = fut.result()
            if text and text.strip() and self._writer is not None:
                self._writer.add(start_s, speaker, text)
        except Exception as e:  # noqa: BLE001
            log.warning("Meeting-Segment (%s @ %s) nicht transkribiert: %s", speaker, _hms(start_s), e)
        finally:
            self._release()

    def _release(self) -> None:
        with self._cond:
            self._pending -= 1
            self._cond.notify_all()

    # -- Stopp ----------------------------------------------------------------
    def stop(self, summarize: bool = True) -> threading.Thread:
        with self._state_lock:
            if self._finish_thread is not None:
                return self._finish_thread
            was_idle = self._phase == "idle"
            if not was_idle:
                self._t_stop = time.monotonic()
                self._phase = "finishing"
            thread = threading.Thread(
                target=self._finish, args=(summarize, was_idle), name="meeting-finish", daemon=True
            )
            self._finish_thread = thread
        thread.start()
        return thread

    def kill(self) -> None:
        self._killed = True
        session = self._session
        if session is not None:
            session.kill()

    def _finish(self, summarize: bool, was_idle: bool) -> None:
        try:
            if was_idle or self._writer is None:
                return
            self._stop_captures()
            with self._cond:
                while self._pending > 0:
                    self._cond.wait(1.0)
            ended = datetime.now()
            body = self._writer.finalize(ended)
            log.info("meeting beendet: %s (%d Zeilen)", self._writer.path, self._writer.line_count)
            if not body:
                self._toast("Kein Gesprochenes erkannt")
                return
            if summarize and self.cfg.meeting.summary:
                self._summarize(body, ended)
            else:
                log.info("Meeting-Zusammenfassung übersprungen")
        except Exception as e:  # noqa: BLE001
            log.exception("Meeting-Abschluss fehlgeschlagen")
            self._toast(f"Meeting-Abschluss fehlgeschlagen: {e}")
        finally:
            self._phase = "done"
            try:
                self._on_finished()
            except Exception:  # noqa: BLE001
                log.exception("on_finished fehlgeschlagen")

    def _stop_captures(self) -> None:
        for s in self._streams:
            if s.capture is not None:
                s.capture.stop()
        for s in self._streams:
            if s.capture is not None and s.capture.is_alive():
                s.capture.join(3.0)
        for s in self._streams:
            try:
                with s.lock:
                    segments = s.segmenter.flush()
                for seg in segments:
                    self._submit(s.speaker, seg)
            except Exception:  # noqa: BLE001
                log.exception("Segmenter-Flush (%s) fehlgeschlagen", s.speaker)
            s.close_wav()

    # -- Zusammenfassung --------------------------------------------------------
    def _summarize(self, body: str, ended: datetime) -> None:
        transcript = self._writer.path
        cfg = self.cfg
        session: ClaudeSession | None = None
        try:
            vault = Path(cfg.agent.vault) if cfg.agent.vault else None
            vault_ok = vault is not None and vault.is_dir()
            template = read_meeting_template(vault, cfg.meeting.template) if vault_ok else MEETING_NOTE_FALLBACK
            prompt = render_meeting_system(
                template,
                f"{self.started:%Y-%m-%d}",
                f"{self.started:%H:%M}",
                f"{ended:%H:%M}",
                transcript,
                transcript.as_uri(),
            )
            prompt_file = write_prompt_file("meeting_system.md", prompt)
            command = build_command(
                resolve_claude(cfg.claude.path),
                summary_args(cfg.meeting.summary_model, cfg.meeting.summary_effort, prompt_file),
            )
            session = ClaudeSession.spawn(command, paths.claude_cwd())
            self._session = session
            if self._killed:
                session.kill()
            reply = session.ask(f"<transkript>\n{body}\n</transkript>", cfg.meeting.timeout_s)
            note = strip_single_code_fence(reply.text).strip()
            if not note:
                raise ClaudeError("Leere Antwort")
            note += "\n"
            filename = note_filename(_extract_h1(note), self.started.date())
            target = self._save_note(note, filename, vault if vault_ok else None)
            self._toast(f"Meeting-Notiz gespeichert: {target}")
        except (ClaudeError, OSError) as e:
            log.error("Meeting-Zusammenfassung fehlgeschlagen: %s", e)
            if not self._killed:
                self._toast(f"Zusammenfassung fehlgeschlagen: {e} – Transkript: {transcript}")
        finally:
            if session is not None:
                session.close()
            self._session = None

    def _save_note(self, note: str, filename: str, vault: Path | None) -> Path:
        fallback = self._writer.path.with_name(f"{self._stem}_Notiz.md")
        if vault is not None:
            try:
                folder = vault / self.cfg.meeting.vault_folder
                folder.mkdir(parents=True, exist_ok=True)
                target = unique_path(folder, filename)
                target.write_text(note, encoding="utf-8", newline="\n")
                return target
            except OSError:
                log.exception("Notiz konnte nicht im Vault gespeichert werden; weiche aus")
        fallback.write_text(note, encoding="utf-8", newline="\n")
        return fallback
