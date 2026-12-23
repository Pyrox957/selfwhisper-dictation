"""Hintergrunddienst: nimmt auf, erkennt, bereinigt, fügt ein und meldet den Zustand an Leuchtrand und GUI.

Threads: `control` (arbeitet `events` der Reihe nach ab), `stt-worker`, `dictation-worker` (FIFO), Aufnahme, und je
Socket-Verbindung einer. Zustandswechsel der Aufnahme passieren nur im control-Thread.
"""
from __future__ import annotations

import json
import logging
import logging.handlers
import os
import queue
import socket
import subprocess
import threading
import time
from collections import deque
from dataclasses import asdict, dataclass
from datetime import datetime
from pathlib import Path

import numpy as np

from .. import paths
from ..claude import ClaudeError, ClaudeSession
from ..config import ConfigError, ConfigStore
from ..dictation import clean_text, deviation, spawn_cleanup_session
from ..history import DictationHistory
from ..levels import level_stats
from ..live import LiveDictation, PauseCutter
from ..segmenter import webrtc_is_speech
from ..stt import PRIORITY_INTERACTIVE, SttService
from . import desktop, ipc
from .audio import SAMPLE_RATE, LinuxMic, bluetooth_in_call_mode, list_mics

log = logging.getLogger("selfwhisper.linux")

HERE = Path(__file__).resolve().parent
CLI = str(Path.home() / ".local" / "bin" / "selfwhisper")
UNIT = "selfwhisper.service"
MAX_RECORD_S = 600.0
MIN_RECORD_S = 0.3
TAP_S = 0.35  # kürzer gedrückt = angetippt: Aufnahme läuft freihändig bis zum nächsten Druck
READY_TIMEOUT_S = 6.0  # so lange darf ein Mikrofon brauchen, bis es Signal liefert


@dataclass(eq=False)
class Recording:
    mic: LinuxMic
    pressed: float
    session: ClaudeSession | None = None
    cleanup: bool = False
    cleanup_error: str = ""
    live: LiveDictation | None = None
    hands_free: bool = False
    paused: "queue.Queue[list[str]] | None" = None  # liefert die angehaltenen Player


class Service:
    def __init__(self, store: ConfigStore) -> None:
        self.store = store
        self.events: queue.Queue = queue.Queue()
        self.jobs: queue.Queue = queue.Queue()
        self.rec: Recording | None = None
        self.busy = 0
        self.phase = ""  # Text zum Verarbeitungsschritt
        self.recent: deque[dict] = deque(maxlen=20)  # nur im Arbeitsspeicher
        self._lock = threading.Lock()
        self._subs: list[queue.Queue] = []
        self._sounds = desktop.make_sounds(paths.runtime_dir())
        self._glow: subprocess.Popen | None = None
        self._stopping = threading.Event()
        self.stt = SttService(on_state=self._on_stt_state)

    # ---- Zustand und Ereignisse -------------------------------------------
    def state(self) -> str:
        rec = self.rec
        if rec is not None:
            return "recording" if rec.mic.ready else "arming"
        if self.busy:
            return "processing"
        return {"loading": "loading", "error": "error"}.get(self.stt.state, "idle")

    def snapshot(self) -> dict:
        cfg = self.store.config
        return {"ev": "state", "state": self.state(), "phase": self.phase, "error": self.stt.last_error,
                "glow": cfg.linux.glow, "glow_strength": cfg.linux.glow_strength}

    def emit(self, ev: dict) -> None:
        with self._lock:
            subs = list(self._subs)
        for q in subs:
            try:
                q.put_nowait(ev)
            except queue.Full:
                pass  # langsamer Abnehmer verliert Pegelwerte, nie den Dienst

    def changed(self) -> None:
        self.emit(self.snapshot())

    def flash(self, kind: str, text: str) -> None:
        self.emit({"ev": "flash", "kind": kind, "text": text})
        if kind == "error":
            log.warning("Hinweis: %s", text)
            desktop.notify(text)

    def _on_stt_state(self, state: str, error: str | None) -> None:
        if state == "error":
            desktop.notify(f"Sprachmodell konnte nicht geladen werden: {error}")
        self.changed()

    # ---- Aufnahme (nur control-Thread) --------------------------------------
    def on_press(self) -> None:
        if self.rec is not None:
            self.stop_recording()
        else:
            self.start_recording(hands_free=self.store.config.hotkeys.dictation_mode == "toggle")

    def on_release(self) -> None:
        rec = self.rec
        if rec is None or rec.hands_free:
            return
        if time.monotonic() - rec.pressed < TAP_S:
            rec.hands_free = True
        else:
            self.stop_recording()

    def on_toggle(self) -> None:
        if self.rec is not None:
            self.stop_recording()
        else:
            self.start_recording(hands_free=True)

    def on_start(self) -> None:
        if self.rec is None:
            self.start_recording(hands_free=False)

    def on_stop(self) -> None:
        if self.rec is not None:
            self.stop_recording()

    def on_cancel(self) -> None:
        if self.rec is not None:
            self.discard("Abgebrochen")

    def start_recording(self, hands_free: bool) -> None:
        if self.stt.state != "ready":
            self.flash("info" if self.stt.state == "loading" else "error",
                       "Modell lädt noch …" if self.stt.state == "loading" else "Sprachmodell nicht verfügbar")
            return
        cfg = self.store.config
        holder: list[Recording] = []

        def post(fn):  # Rückmeldungen des Aufnahme-Threads gelten nur, solange diese Aufnahme noch läuft
            self.events.put(lambda: fn() if holder and self.rec is holder[0] else None)

        def ready() -> None:
            self.changed()
            if self.store.config.linux.sounds:
                desktop.play(self._sounds["start"])

        try:
            mic = LinuxMic(cfg.audio.mic, lambda: post(ready), self._on_level,
                           lambda msg: post(lambda: self.discard(f"Mikrofon-Fehler: {msg}", "error")))
        except Exception as e:  # noqa: BLE001
            log.exception("Mikrofon nicht auflösbar")
            self.flash("error", f"Mikrofon nicht verfügbar: {e}")
            return
        rec = Recording(mic, time.monotonic(), cleanup=cfg.dictation.cleanup, hands_free=hands_free)
        holder.append(rec)
        if cfg.linux.pause_media:
            rec.paused = queue.Queue()
            threading.Thread(target=lambda: rec.paused.put(desktop.pause_media()), daemon=True).start()
        try:
            mic.start()
        except OSError as e:
            self._resume(rec)
            self.flash("error", f"Aufnahme nicht startbar: {e}")
            return
        self.rec = rec
        self.changed()
        if rec.cleanup:
            try:
                rec.session = spawn_cleanup_session(cfg)
            except (ClaudeError, OSError) as e:
                rec.cleanup_error = str(e)
        if cfg.dictation.streaming:
            try:
                rec.live = LiveDictation(mic, lambda a: self.stt.submit(a, PRIORITY_INTERACTIVE),
                                         PauseCutter(webrtc_is_speech(), self.stt.cut_policy))
                rec.live.start()
            except Exception:
                log.exception("Live-Erkennung nicht startbar")
        self._later(READY_TIMEOUT_S, lambda: None if rec.mic.ready else post(
            lambda: self.discard("Das Mikrofon liefert kein Signal", "error")))
        self._later(MAX_RECORD_S, lambda: post(self.stop_recording))

    @staticmethod
    def _later(seconds: float, fn) -> None:
        t = threading.Timer(seconds, fn)
        t.daemon = True
        t.start()

    def _on_level(self, rms: float) -> None:
        db = 20 * np.log10(max(rms, 1e-6))
        self.emit({"ev": "level", "v": round(float(np.clip((db + 55) / 40, 0, 1)), 3)})

    def _resume(self, rec: Recording) -> None:
        """Wiedergabe fortsetzen; bei Bluetooth erst, wenn die Kopfhörer wieder im Musikmodus sind."""
        if rec.paused is None:
            return

        def run() -> None:
            names = rec.paused.get()
            if not names:
                return
            end = time.monotonic() + 6
            try:
                while rec.mic.mic["bluetooth"] and bluetooth_in_call_mode() and time.monotonic() < end:
                    time.sleep(0.2)
            except Exception:
                log.exception("Bluetooth-Modus nicht abfragbar")
            desktop.resume_media(names)

        threading.Thread(target=run, name="media-resume", daemon=True).start()

    def discard(self, reason: str, kind: str = "info") -> None:
        rec, self.rec = self.rec, None
        assert rec is not None
        rec.mic.stop(tail=False)
        if rec.live is not None:
            rec.live.cancel()
        if rec.session is not None:
            rec.session.kill()
        self._resume(rec)
        self.changed()
        self.flash(kind, reason)

    def stop_recording(self) -> None:
        rec = self.rec
        assert rec is not None
        if not rec.mic.ready:
            self.discard("Mikrofon war noch nicht bereit – kurz auf das Leuchten warten")
            return
        audio = rec.mic.stop()
        if len(audio) < MIN_RECORD_S * SAMPLE_RATE:
            self.discard("Zu kurz")
            return
        self.rec = None
        if self.store.config.linux.sounds:
            desktop.play(self._sounds["stop"])
        self._resume(rec)
        self.busy += 1
        self.phase = "Transkribiere …"
        self.changed()
        if rec.live is not None:
            rec.live.close(audio)
        self.jobs.put((rec, audio))

    # ---- Verarbeitung -------------------------------------------------------
    def _worker(self) -> None:
        while True:
            rec, audio = self.jobs.get()
            result = ("error", "Diktat fehlgeschlagen – siehe Protokoll")
            try:
                result = self._process(rec, audio)
            except Exception as e:
                log.exception("Diktat fehlgeschlagen")
                result = ("error", f"Diktat fehlgeschlagen: {e}")
                if rec.session is not None:
                    rec.session.kill()
            self.events.put(lambda r=result: self._finished(*r))

    def _finished(self, kind: str, text: str) -> None:
        self.busy -= 1
        self.phase = ""
        self.changed()
        self.flash(kind, text)

    def _process(self, rec: Recording, audio: np.ndarray) -> tuple[str, str]:
        cfg, t0 = self.store.config, time.monotonic()
        if rec.live is not None:
            live = rec.live.collect(audio)
            raw, live_info = live.text.strip(), live.describe()
        else:
            raw, live_info = self.stt.submit(audio, PRIORITY_INTERACTIVE).result().strip(), "live=aus"
        t_stt, levels = time.monotonic(), level_stats(audio)
        if not raw:
            log.info('dictation: nichts erkannt, rec=%.1fs %s mic="%s"', len(audio) / SAMPLE_RATE, levels.describe(),
                     rec.mic.device_name)
            if rec.session is not None:
                rec.session.kill()
            return "info", "Nichts erkannt"
        text, cleanup, rejected, problem = raw, "aus", "", ""
        if rec.cleanup:
            self.phase = "Claude …"
            self.changed()
            try:
                if rec.session is None:
                    raise ClaudeError(rec.cleanup_error or "Claude nicht verfügbar")
                cleaned = clean_text(rec.session, raw, cfg.dictation.timeout_s)
                if cleaned and not deviation(raw, cleaned, cfg.dictation.style).too_large:
                    text, cleanup = cleaned, "ok"
                else:
                    cleanup, rejected = "verworfen", cleaned
            except ClaudeError as e:
                cleanup, problem = "FEHLER", f"Rohtext eingefügt, Nachbearbeitung fehlgeschlagen: {e}"
            finally:
                if rec.session is not None:
                    threading.Thread(target=rec.session.close, name="claude-close", daemon=True).start()
        t_llm = time.monotonic()
        self.recent.appendleft({"ts": datetime.now().isoformat(timespec="seconds"), "raw": raw, "final": text, "cleanup": cleanup})
        self.emit({"ev": "recent"})
        desktop.paste_text(text)
        t_end = time.monotonic()
        log.info('dictation rec=%.1fs stt=%.2fs llm=%.2fs paste=%.2fs words=%d->%d cleanup=%s %s %s mic="%s"',
                 len(audio) / SAMPLE_RATE, t_stt - t0, t_llm - t_stt, t_end - t_llm, len(raw.split()), len(text.split()),
                 cleanup, live_info, levels.describe(), rec.mic.device_name)
        if cfg.dictation.history:
            DictationHistory(paths.history_dir(), cfg.dictation.history_keep).add(audio, {
                "raw": raw, "final": text, "cleanup": cleanup, "rejected": rejected,
                "stt_model": f"{cfg.stt.model}/{cfg.stt.quantization or 'fp32'}",
                "rec_s": round(len(audio) / SAMPLE_RATE, 2), "stt_s": round(t_stt - t0, 2), "llm_s": round(t_llm - t_stt, 2),
                "peak_db": round(levels.peak_db, 1), "speech_db": round(levels.speech_db, 1), "live": live_info,
                "mic": rec.mic.device_name,
            })
        return ("error", problem) if problem else ("done", "")

    # ---- Einstellungen --------------------------------------------------------
    def set_values(self, values: dict) -> None:
        old = self.store.config
        if "hotkeys.dictation" in values and str(values["hotkeys.dictation"]).strip():
            desktop.hypr_chord(str(values["hotkeys.dictation"]))  # vor dem Speichern prüfen
        cfg = self.store.set_many(values)
        self._apply(old, cfg)

    def _apply(self, old, cfg) -> None:
        if (cfg.stt, cfg.general.language) != (old.stt, old.general.language) or (
            cfg.stt.backend == "faster-whisper" and cfg.general.vocabulary != old.general.vocabulary
        ):
            self.stt.load(cfg.stt, cfg.general)
        if cfg.hotkeys.dictation != old.hotkeys.dictation:
            desktop.write_hotkey(cfg.hotkeys.dictation, CLI)
        self.emit({"ev": "config"})
        self.changed()

    # ---- Socket ---------------------------------------------------------------
    def _handle(self, req: dict) -> dict:
        cmd = req.get("cmd")
        if cmd in ("press", "release", "toggle", "start", "stop", "cancel"):
            self.events.put(getattr(self, f"on_{cmd}"))
            return {}
        if cmd == "status":
            return self.snapshot()
        if cmd == "config":
            return {"config": asdict(self.store.config), "path": str(self.store.path),
                    "load_error": str(self.store.load_error or "")}
        if cmd == "set":
            self.set_values(req["values"])
            return {}
        if cmd == "mics":
            return {"mics": list_mics()}
        if cmd == "recent":
            return {"recent": list(self.recent)}
        if cmd == "history":
            items = DictationHistory(paths.history_dir(), self.store.config.dictation.history_keep).entries()
            return {"history": items[::-1], "folder": str(paths.history_dir())}
        if cmd == "copy":
            desktop.copy_text(str(req["text"]))
            return {}
        if cmd == "log":
            return {"log": "\n".join(paths.log_path().read_text(encoding="utf-8", errors="replace").splitlines()[-200:])}
        raise ValueError(f"unbekanntes Kommando {cmd!r}")

    def _client(self, conn: socket.socket) -> None:
        with conn, conn.makefile("rw", encoding="utf-8") as f:
            try:
                req = json.loads(f.readline() or "{}")
                if req.get("cmd") == "subscribe":
                    self._stream(f)
                    return
                try:
                    reply = {"ok": True, **self._handle(req)}
                except ConfigError as e:
                    reply = {"ok": False, "error": e.message}
                except Exception as e:  # noqa: BLE001 - dem Aufrufer melden statt Thread sterben lassen
                    log.warning("Kommando %s fehlgeschlagen: %s", req.get("cmd"), e)
                    reply = {"ok": False, "error": str(e)}
                f.write(json.dumps(reply, ensure_ascii=False) + "\n")
                f.flush()
            except (OSError, ValueError):
                pass  # Gegenseite weg oder keine gültige Anfrage

    def _stream(self, f) -> None:
        q: queue.Queue = queue.Queue(maxsize=200)
        with self._lock:
            self._subs.append(q)
        try:
            q.put(self.snapshot())
            while True:
                try:
                    ev = q.get(timeout=20)
                except queue.Empty:
                    ev = {"ev": "ping"}  # erkennt getrennte Abnehmer
                f.write(json.dumps(ev, ensure_ascii=False) + "\n")
                f.flush()
        finally:
            with self._lock:
                self._subs.remove(q)

    def _serve(self, srv: socket.socket) -> None:
        while True:
            conn, _ = srv.accept()
            threading.Thread(target=self._client, args=(conn,), daemon=True).start()

    # ---- Leuchtrand-Prozess -----------------------------------------------------
    def _keep_glow(self) -> None:
        env = {**os.environ, "LD_PRELOAD": "/usr/lib/libgtk4-layer-shell.so",  # muss vor libwayland-client geladen sein
               "GSK_RENDERER": "gl"}  # Vulkan ist auf älteren Intel-GPUs unvollständig
        env.pop("VIRTUAL_ENV", None)
        env.pop("PYTHONPATH", None)
        delay = 1.0
        while not self._stopping.is_set():
            t0 = time.monotonic()
            self._glow = subprocess.Popen(["/usr/bin/python3", str(HERE / "glow.py")], env=env)
            self._glow.wait()
            if self._stopping.is_set():
                return
            delay = 1.0 if time.monotonic() - t0 > 60 else min(delay * 2, 60)
            log.warning("Leuchtrand beendet (%s), Neustart in %.0f s", self._glow.returncode, delay)
            self._stopping.wait(delay)

    # ---- Lebenszyklus -------------------------------------------------------------
    def run(self) -> None:
        path = ipc.socket_path()
        try:
            ipc.connect(1.0).close()
            log.info("läuft bereits")
            return
        except OSError:
            path.unlink(missing_ok=True)
        srv = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        old = os.umask(0o177)
        try:
            srv.bind(str(path))
        finally:
            os.umask(old)
        srv.listen(16)
        cfg = self.store.config
        if self.store.load_error is not None:
            desktop.notify(f"config.toml fehlerhaft: {self.store.load_error} – Standardwerte aktiv")
        try:
            desktop.write_hotkey(cfg.hotkeys.dictation, CLI)
        except (ValueError, OSError, subprocess.SubprocessError) as e:
            desktop.notify(f"Tastenkürzel nicht gesetzt: {e}")
        self.stt.load(cfg.stt, cfg.general)
        for target, name in ((lambda: self._serve(srv), "socket"), (self._worker, "dictation-worker"), (self._keep_glow, "glow")):
            threading.Thread(target=target, name=name, daemon=True).start()
        log.info("SelfWhisper läuft")
        try:
            while True:
                fn = self.events.get()
                try:
                    fn()
                except Exception:
                    log.exception("Fehler bei Ereignis")
        finally:
            self._stopping.set()
            if self.rec is not None:
                self.discard("Beendet")
            if self._glow is not None:
                self._glow.terminate()
            path.unlink(missing_ok=True)


def main() -> None:
    import signal

    os.umask(0o077)
    root = logging.getLogger()
    root.setLevel(logging.INFO)
    fh = logging.handlers.RotatingFileHandler(paths.log_path(), maxBytes=1_000_000, backupCount=3, encoding="utf-8")
    fh.setFormatter(logging.Formatter("%(asctime)s %(levelname)s %(threadName)s %(name)s: %(message)s"))
    root.addHandler(fh)
    logging.getLogger("httpx").setLevel(logging.WARNING)
    logging.getLogger("httpx2").setLevel(logging.WARNING)
    os.environ.setdefault("HF_HUB_DISABLE_PROGRESS_BARS", "1")

    def _term(*_):
        raise SystemExit(0)

    signal.signal(signal.SIGTERM, _term)
    try:
        Service(ConfigStore(tolerant=True)).run()
    except KeyboardInterrupt:
        pass


if __name__ == "__main__":
    main()
