"""App-Kern: verdrahtet Hotkeys, Tray, STT, Diktat, Voice-Agent und Meeting.

Threads: Tk-Hauptthread (UI), pystray, pynput-Hook (nur Queue-Put), `app-control` (konsumiert `events`
sequentiell), `stt-worker`, `dictation-worker` (FIFO), je ein Thread pro Agent-Sprachauftrag.
"""
from __future__ import annotations

import logging
import queue
import subprocess
import threading
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import TYPE_CHECKING, Literal

import numpy as np

from . import autostart, paths
from .agent import AgentError, AgentManager, AgentRun, start_run
from .audio import SAMPLE_RATE, MicRecorder
from .claude import ClaudeError, ClaudeSession
from .config import Config, ConfigError, ConfigStore
from .dictation import clean_text, deviation, spawn_cleanup_session
from .history import DictationHistory
from .hotkeys import HotkeyEvent, HotkeyListener, parse_hotkey
from .levels import LevelStats, level_stats
from .live import LiveDictation, PauseCutter
from .meeting import MeetingSession
from .paste import foreground_window, paste_text
from .segmenter import webrtc_is_speech
from .stt import PRIORITY_INTERACTIVE, SttService
from .tray import Tray, TrayCommand
from .ui import COLOR_AGENT, COLOR_DICTATION, COLOR_INFO, COLOR_PROCESSING, Ui

if TYPE_CHECKING:
    from .agent_window import AgentWindow

log = logging.getLogger(__name__)

TOAST_TITLE = "SelfWhisper"
MAX_RECORD_S = 600.0
MIN_PTT_S = 0.3
STATUS = {
    "idle": "Bereit",
    "recording": "Aufnahme …",
    "processing": "Verarbeite …",
    "loading": "Modell lädt …",
    "error": "Fehler: Sprachmodell",
}


@dataclass
class Recording:
    kind: Literal["dictation", "agent", "refine"]
    mode: str
    recorder: MicRecorder
    cleanup: bool = False
    session: ClaudeSession | None = None
    cleanup_error: str | None = None
    run: AgentRun | None = None
    window: "AgentWindow | None" = None
    timer: threading.Timer | None = None
    live: LiveDictation | None = None
    started: float = field(default_factory=time.monotonic)

    @property
    def owner(self) -> str:
        """Welcher Hotkey diese Aufnahme besitzt."""
        return "dictation" if self.kind == "dictation" else "agent"


@dataclass
class _AutoStop:
    rec: Recording


def _mmss(seconds: float) -> str:
    s = max(0, int(seconds))
    return f"{s // 60:02d}:{s % 60:02d}"


def _stt_settings(cfg: Config) -> tuple:
    return (cfg.stt, cfg.general.language, tuple(cfg.general.vocabulary))


class App:
    def __init__(self, store: ConfigStore):
        self.store = store
        self.events: queue.Queue = queue.Queue()
        self.ui = Ui()
        self.tray = Tray(self)
        self.stt = SttService(on_state=self._on_stt_state)
        self.agents = AgentManager(self.ui, lambda: self.store.config, self.tray.notify)
        self.listener: HotkeyListener | None = None
        self.interactive: Recording | None = None
        self.meeting: MeetingSession | None = None
        self.dictation_jobs: queue.Queue = queue.Queue()
        self._press_mode: dict[str, str] = {}
        self._armed: set[str] = set()
        self._busy = 0
        self._lock = threading.Lock()
        self._sessions: set[ClaudeSession] = set()
        self._quitting = False

    # ---- TrayHost -------------------------------------------------------
    def config(self) -> Config:
        return self.store.config

    def post(self, cmd: TrayCommand) -> None:
        self.events.put(cmd)

    def tray_state(self) -> str:
        if self.stt.state == "error":
            return "error"
        if self.stt.state == "loading":
            return "loading"
        if self.interactive is not None:
            return "recording"
        m = self.meeting
        if self._busy > 0 or (m is not None and m.phase == "finishing"):
            return "processing"
        return "idle"

    def status_text(self) -> str:
        text = STATUS[self.tray_state()]
        m = self.meeting
        if m is not None and m.phase == "recording":
            text += f" · Meeting läuft ({_mmss(m.elapsed_s)})"
        elif m is not None and m.phase == "finishing":
            text += f" · Meeting wird abgeschlossen ({m.pending} offen)"
        return text

    def meeting_label(self) -> tuple[str, bool]:
        m = self.meeting
        if m is not None and m.phase == "recording":
            return f"Meeting beenden ({_mmss(m.elapsed_s)})", True
        if m is not None and m.phase == "finishing":
            return f"Meeting wird abgeschlossen ({m.pending} offen)", False
        return "Meeting starten", True

    def _update_tray(self) -> None:
        m = self.meeting
        self.tray.set_state(self.tray_state(), m is not None and m.phase == "recording")

    def _notify(self, msg: str) -> None:
        self.tray.notify(TOAST_TITLE, msg)

    # ---- Lebenszyklus ---------------------------------------------------
    def run(self) -> None:
        cfg = self.store.config
        try:
            autostart.set_autostart(cfg.general.autostart)
        except OSError:
            log.exception("Autostart konnte nicht synchronisiert werden")
        self.tray.start()
        if self.store.load_error is not None:
            e = self.store.load_error
            self._notify(f"config.toml fehlerhaft ({e.key}): {e.message} – Standardwerte aktiv")
        self.stt.load(cfg.stt, cfg.general)
        self._restart_listener()
        threading.Thread(target=self._control_loop, name="app-control", daemon=True).start()
        threading.Thread(target=self._dictation_worker, name="dictation-worker", daemon=True).start()
        self._update_tray()
        log.info("SelfWhisper läuft")
        self.ui.run()

    def _restart_listener(self) -> None:
        if self.listener is not None:
            self.listener.stop()
            self.listener = None
        hk = self.store.config.hotkeys
        specs = [s for s in (parse_hotkey(n, getattr(hk, n)) for n in ("dictation", "agent", "meeting")) if s]
        self.listener = HotkeyListener(specs, self.events.put_nowait)
        self.listener.start()

    def _on_stt_state(self, state: str, error: str | None) -> None:
        if state == "error":
            self._notify(f"Sprachmodell konnte nicht geladen werden: {error}")
        self._update_tray()

    # ---- Event-Schleife -------------------------------------------------
    def _control_loop(self) -> None:
        while True:
            ev = self.events.get()
            try:
                if isinstance(ev, HotkeyEvent):
                    self._on_hotkey(ev)
                elif isinstance(ev, TrayCommand):
                    self._on_tray(ev)
                elif isinstance(ev, _AutoStop):
                    if self.interactive is ev.rec:
                        log.info("Aufnahme nach %.0f s automatisch beendet", MAX_RECORD_S)
                        self._stop_interactive()
                elif callable(ev):
                    ev()
            except Exception:
                log.exception("Fehler bei Ereignis %r", ev)
            if self._quitting:
                return

    # ---- Hotkeys --------------------------------------------------------
    def _on_hotkey(self, ev: HotkeyEvent) -> None:
        name = ev.name
        if ev.kind == "down":
            mode = "toggle" if name == "meeting" else getattr(self.store.config.hotkeys, f"{name}_mode")
            self._press_mode[name] = mode
            if mode == "push_to_talk":
                self._start(name)
            else:
                self._armed.add(name)
            return
        mode = self._press_mode.get(name, "toggle")
        if ev.kind == "up":
            if mode == "push_to_talk":
                if self.interactive is not None and self.interactive.owner == name:
                    self._stop_interactive()
            elif name in self._armed:
                self._armed.discard(name)
                self._toggle(name)
        elif ev.kind == "cancel":
            self._armed.discard(name)
            if mode == "push_to_talk" and self.interactive is not None and self.interactive.owner == name:
                self._discard(self.interactive_take())

    def _start(self, name: str) -> None:
        """Interaktive Aufnahme (Diktat/Agent) starten; Modus = der des auslösenden Tastendrucks."""
        if self.interactive is not None:
            log.info("Hotkey %s ignoriert: Aufnahme läuft bereits", name)
            return
        mode = self._press_mode.get(name, "toggle")
        if name == "dictation":
            self._start_dictation(mode)
        elif name == "agent":
            self._start_agent(mode)

    def _toggle(self, name: str) -> None:
        if name == "meeting":
            self._toggle_meeting()
        elif self.interactive is None:
            self._start(name)
        elif self.interactive.owner == name:
            self._stop_interactive()

    # ---- Aufnahme-Grundlagen --------------------------------------------
    def _stt_blocked(self) -> bool:
        if self.stt.state == "loading":
            self.ui.overlay_flash("Modell lädt noch …", COLOR_INFO)
            return True
        if self.stt.state == "error":
            self.ui.overlay_flash("Sprachmodell-Fehler – siehe Log", COLOR_INFO)
            return True
        return False

    def _open_mic(self) -> MicRecorder | None:
        rec = MicRecorder(self.store.config.audio.mic)
        try:
            rec.start()
        except Exception as e:
            log.exception("Mikrofon konnte nicht geöffnet werden")
            self._notify(f"Mikrofon nicht verfügbar: {e or 'unbekannter Fehler'}")
            return None
        return rec

    def _track(self, session: ClaudeSession) -> ClaudeSession:
        with self._lock:
            self._sessions = {s for s in self._sessions if s.alive}
            self._sessions.add(session)
        return session

    def _begin(self, rec: Recording) -> None:
        rec.timer = threading.Timer(MAX_RECORD_S, self.events.put, args=(_AutoStop(rec),))
        rec.timer.daemon = True
        rec.timer.start()
        self.interactive = rec
        self._update_tray()

    def interactive_take(self) -> Recording:
        """Aktive Aufnahme aus dem Zustand lösen (Timer stoppen)."""
        rec = self.interactive
        assert rec is not None
        self.interactive = None
        if rec.timer is not None:
            rec.timer.cancel()
        return rec

    def _busy_add(self, n: int) -> None:
        with self._lock:
            self._busy += n
        self._update_tray()

    def _discard(self, rec: Recording) -> None:
        rec.recorder.stop()
        if rec.live is not None:
            rec.live.cancel()
        for session in (rec.session, rec.run.session if rec.run else None):
            if session is not None:
                session.kill()
        self.ui.overlay_hide()
        self._update_tray()

    def _stop_interactive(self) -> None:
        rec = self.interactive_take()
        audio = rec.recorder.stop()
        seconds = len(audio) / SAMPLE_RATE
        if rec.mode == "push_to_talk" and seconds < MIN_PTT_S:
            log.info("Aufnahme verworfen (%.2f s)", seconds)
            self._discard(rec)
            return
        self._busy_add(1)
        if rec.kind == "dictation":
            if rec.live is not None:
                rec.live.close(audio)  # Rest sofort anstoßen, auch wenn der Worker noch beim vorigen Diktat steckt
            self.dictation_jobs.put((rec, audio))
        else:
            threading.Thread(target=self._agent_job, args=(rec, audio), name="agent-stt", daemon=True).start()

    # ---- Diktat ---------------------------------------------------------
    def _start_dictation(self, mode: str) -> None:
        if self._stt_blocked():
            return
        cfg = self.store.config
        recorder = self._open_mic()
        if recorder is None:
            return
        self.ui.overlay_show("● Diktat", COLOR_DICTATION)
        rec = Recording("dictation", mode, recorder, cleanup=cfg.dictation.cleanup)
        if rec.cleanup:
            try:
                rec.session = self._track(spawn_cleanup_session(cfg))
            except (ClaudeError, OSError) as e:
                log.error("Cleanup-Session nicht startbar: %s", e)
                rec.cleanup_error = str(e)
        if cfg.dictation.streaming:
            rec.live = self._start_live(recorder)
        self._begin(rec)

    def _dictation_worker(self) -> None:
        while True:
            rec, audio = self.dictation_jobs.get()
            try:
                self._run_dictation(rec, audio)
            except Exception:
                log.exception("Diktat-Pipeline fehlgeschlagen")
                self.ui.overlay_hide()
                self._notify("Diktat fehlgeschlagen – siehe Log")
            finally:
                self._busy_add(-1)

    @staticmethod
    def _close_async(session: ClaudeSession | None) -> None:
        """close() wartet bis 3 s auf den Prozess; das darf das Einfügen nicht verzögern."""
        if session is not None:
            threading.Thread(target=session.close, name="claude-close", daemon=True).start()

    def _start_live(self, recorder: MicRecorder) -> LiveDictation | None:
        """Erkennung fertiger Abschnitte schon während der Aufnahme; bei Fehlern erkennt die App wie früher erst danach."""
        try:
            live = LiveDictation(
                recorder,
                lambda audio: self.stt.submit(audio, PRIORITY_INTERACTIVE),
                PauseCutter(webrtc_is_speech(), self.stt.cut_policy),
            )
            live.start()
            return live
        except Exception:
            log.exception("Live-Erkennung nicht startbar – erkenne erst nach dem Loslassen")
            return None

    def _recognise(self, rec: Recording, audio: np.ndarray) -> tuple[str, str]:
        """Text der Aufnahme und ein Kurzvermerk fürs Log; mit Live-Erkennung ist das meiste beim Loslassen fertig."""
        if rec.live is None:
            return self.stt.submit(audio, PRIORITY_INTERACTIVE).result().strip(), "live=aus"
        result = rec.live.collect(audio)
        return result.text.strip(), result.describe()

    def _run_dictation(self, rec: Recording, audio: np.ndarray) -> None:
        cfg = self.store.config
        t0 = time.monotonic()
        levels = level_stats(audio)
        mic = rec.recorder.device_name
        self.ui.overlay_show("Transkribiere …", COLOR_PROCESSING)
        try:
            raw, live_info = self._recognise(rec, audio)
        except Exception as e:
            log.exception("STT fehlgeschlagen")
            if rec.session is not None:
                rec.session.kill()
            self.ui.overlay_hide()
            self._notify(f"Spracherkennung fehlgeschlagen: {e}")
            return
        t_stt = time.monotonic()
        if not raw:
            log.info(
                'dictation: nichts erkannt, rec=%.1fs %s %s mic="%s"',
                len(audio) / SAMPLE_RATE, live_info, levels.describe(), mic,
            )
            self._record_history(cfg, audio, rec, "", "", levels, t_stt - t0, 0.0, "aus", live_info)
            if rec.session is not None:
                rec.session.kill()
            self.ui.overlay_flash("Nichts erkannt", COLOR_INFO)
            return
        text = raw
        cleanup, diff, rejected = "aus", "", ""
        if rec.cleanup:
            self.ui.overlay_show("Claude …", COLOR_PROCESSING)
            try:
                if rec.session is None:
                    raise ClaudeError(rec.cleanup_error or "Claude nicht verfügbar")
                cleaned = clean_text(rec.session, raw, cfg.dictation.timeout_s)
                dev = deviation(raw, cleaned, cfg.dictation.style)
                diff = f" diff={dev.changed}/{dev.total}"
                if cleaned and not dev.too_large:
                    text, cleanup = cleaned, "ok"
                else:  # umformuliert, gekürzt, ergänzt oder leer: dann gilt der Rohtext
                    cleanup, rejected = "verworfen", cleaned
            except ClaudeError as e:
                cleanup = "FEHLER"
                msg = str(e)
                if "authenticate" in msg:
                    msg += " → 'claude auth login' ausführen"
                self._notify(f"Nachbearbeitung fehlgeschlagen – Rohtext eingefügt: {msg}")
            finally:
                self._close_async(rec.session)
        t_llm = time.monotonic()
        try:
            paste_text(text)
        finally:
            self.ui.overlay_hide()
        t_end = time.monotonic()
        log.info(
            'dictation rec=%.1fs stt=%.2fs llm=%.2fs paste=%.2fs words=%d->%d cleanup=%s%s %s %s mic="%s"',
            len(audio) / SAMPLE_RATE, t_stt - t0, t_llm - t_stt, t_end - t_llm,
            len(raw.split()), len(text.split()), cleanup, diff, live_info, levels.describe(), mic,
        )
        self._record_history(cfg, audio, rec, raw, text, levels, t_stt - t0, t_llm - t_stt, cleanup, live_info, rejected)

    def _record_history(
        self, cfg: Config, audio: np.ndarray, rec: Recording, raw: str, final: str,
        levels: LevelStats, stt_s: float, llm_s: float, cleanup: str, live_info: str = "", rejected: str = "",
    ) -> None:
        """cleanup: ok | verworfen | FEHLER | aus; rejected: die verworfene Antwort der Nachbearbeitung."""
        if not cfg.dictation.history:
            return
        try:
            DictationHistory(paths.history_dir(), cfg.dictation.history_keep).add(audio, {
                "raw": raw, "final": final, "cleanup": cleanup, "rejected": rejected,
                "stt_model": f"{cfg.stt.model}/{cfg.stt.quantization or 'fp32'}",
                "cleanup_model": cfg.dictation.model if rec.cleanup else "",
                "rec_s": round(len(audio) / SAMPLE_RATE, 2), "stt_s": round(stt_s, 2), "llm_s": round(llm_s, 2),
                "peak_db": round(levels.peak_db, 1), "speech_db": round(levels.speech_db, 1),
                "onset_ms": levels.onset_ms, "tail_ms": levels.tail_ms, "live": live_info,
                "mic": rec.recorder.device_name,
            })
        except Exception:
            log.exception("Diktat-Protokoll fehlgeschlagen")

    # ---- Voice-Agent ----------------------------------------------------
    def _start_agent(self, mode: str) -> None:
        if self._stt_blocked():
            return
        cfg = self.store.config
        fg = foreground_window()
        window = self.agents.window_for_hwnd(fg)
        if window is not None:  # Fall A: Nachbessern per Sprache
            if window.busy or not window.can_refine:
                self.ui.overlay_flash("Agent arbeitet noch …" if window.busy else "Nachbessern nicht möglich", COLOR_INFO)
                return
            recorder = self._open_mic()
            if recorder is None:
                return
            self.ui.overlay_show("● Nachbessern", COLOR_AGENT)
            self._begin(Recording("refine", mode, recorder, window=window))
            return
        recorder = self._open_mic()  # Fall B: neuer Lauf
        if recorder is None:
            return
        try:
            run = start_run(cfg, fg)
        except AgentError as e:
            recorder.stop()
            self._notify(str(e))
            return
        self._track(run.session)
        self.ui.overlay_show("● Agent", COLOR_AGENT)
        self._begin(Recording("agent", mode, recorder, run=run))

    def _agent_job(self, rec: Recording, audio: np.ndarray) -> None:
        try:
            self.ui.overlay_show("Transkribiere …", COLOR_PROCESSING)
            text = self.stt.submit(audio, PRIORITY_INTERACTIVE).result().strip()
            if not text:
                if rec.run is not None:
                    rec.run.session.kill()
                self.ui.overlay_flash("Nichts erkannt", COLOR_INFO)
                return
            self.ui.overlay_hide()
            if rec.kind == "refine":
                assert rec.window is not None
                rec.window.submit_refinement(text)
            else:
                assert rec.run is not None
                self.agents.open_window(rec.run, text)
        except Exception as e:
            log.exception("Agent-Auftrag fehlgeschlagen")
            if rec.run is not None:
                rec.run.session.kill()
            self.ui.overlay_hide()
            self._notify(f"Agent-Auftrag fehlgeschlagen: {e}")
        finally:
            self._busy_add(-1)

    # ---- Meeting --------------------------------------------------------
    def _toggle_meeting(self) -> None:
        m = self.meeting
        if m is not None and m.phase == "recording":
            m.stop(summarize=True)
            self._update_tray()
            return
        if m is not None and m.phase == "finishing":
            self._notify("Das vorherige Meeting wird noch abgeschlossen")
            return
        if self.stt.state == "error":
            self._notify("Meeting nicht startbar: Sprachmodell nicht verfügbar")
            return
        session = MeetingSession(self.store.config, self.stt, self.tray.notify, self._meeting_finished)
        try:
            session.start()
        except RuntimeError as e:
            log.exception("Meeting-Start fehlgeschlagen")
            self._notify(f"Meeting konnte nicht gestartet werden: {e}")
            return
        self.meeting = session
        self._update_tray()

    def _meeting_finished(self) -> None:
        def done() -> None:
            self.meeting = None
            self._update_tray()

        self.events.put(done)

    # ---- Tray-Kommandos -------------------------------------------------
    def _set(self, values: dict[str, object]) -> Config | None:
        try:
            return self.store.set_many(values)
        except ConfigError as e:
            self._notify(f"Einstellung nicht gespeichert ({e.key}): {e.message}")
        except OSError as e:
            self._notify(f"config.toml nicht beschreibbar: {e}")
        return None

    def _on_tray(self, cmd: TrayCommand) -> None:
        name, value = cmd.name, cmd.value
        if name in ("dictation_mode", "agent_mode"):
            self._set({f"hotkeys.{name}": value})
        elif name == "stt_preset":
            presets = self.store.config.stt_presets
            if not isinstance(value, int) or not 0 <= value < len(presets):
                return
            p = presets[value]
            cfg = self._set({
                "stt.backend": p.backend,
                "stt.model": p.model,
                "stt.quantization": p.quantization,
                "stt.compute_type": p.compute_type,
            })
            if cfg is not None:
                self.stt.load(cfg.stt, cfg.general)
                self._update_tray()
        elif name == "cleanup_model":
            if value == "":
                self._set({"dictation.cleanup": False})
            else:
                self._set({"dictation.cleanup": True, "dictation.model": value})
        elif name == "style":
            self._set({"dictation.style": value})
        elif name == "streaming":
            self._set({"dictation.streaming": bool(value)})
        elif name == "agent_model":
            self._set({"agent.model": value})
        elif name == "screenshot":
            self._set({"agent.screenshot": bool(value)})
        elif name == "meeting_toggle":
            self._toggle_meeting()
        elif name == "open_meetings":
            folder = Path(self.store.config.meeting.output_dir)
            folder.mkdir(parents=True, exist_ok=True)
            paths.open_path(folder)
        elif name == "history":
            self._set({"dictation.history": bool(value)})
        elif name == "open_history":
            folder = paths.history_dir()
            folder.mkdir(parents=True, exist_ok=True)
            paths.open_path(folder)
        elif name == "autostart":
            if self._set({"general.autostart": bool(value)}) is not None:
                try:
                    autostart.set_autostart(bool(value))
                except OSError as e:
                    self._notify(f"Autostart nicht änderbar: {e}")
        elif name == "open_config":
            subprocess.Popen(["notepad.exe", str(self.store.path)])
        elif name == "open_log":
            subprocess.Popen(["notepad.exe", str(paths.log_path())])
        elif name == "reload":
            self._reload()
        elif name == "quit":
            self._quit()
        else:
            log.warning("Unbekanntes Tray-Kommando %s", name)

    def _reload(self) -> None:
        old = self.store.config
        try:
            cfg = self.store.reload()
        except ConfigError as e:
            self._notify(f"config.toml fehlerhaft ({e.key}): {e.message} – alte Einstellungen bleiben aktiv")
            return
        except OSError as e:
            self._notify(f"config.toml nicht lesbar: {e}")
            return
        self._restart_listener()  # stellt zugleich einen vom System entfernten Hook wieder her
        if _stt_settings(cfg) != _stt_settings(old):
            self.stt.load(cfg.stt, cfg.general)
        try:
            autostart.set_autostart(cfg.general.autostart)
        except OSError:
            log.exception("Autostart konnte nicht synchronisiert werden")
        self._update_tray()
        log.info("Einstellungen neu geladen")

    def _quit(self) -> None:
        log.info("Beende SelfWhisper")
        self._quitting = True
        if self.interactive is not None:
            self._discard(self.interactive_take())
        m = self.meeting
        if m is not None:
            if m.phase == "recording":
                m.stop(summarize=False).join(120)
            elif m.phase == "finishing":
                m.kill()
        for session in list(self._sessions):
            session.kill()
        self.agents.kill_all()
        if self.listener is not None:
            self.listener.stop()
        self.stt.close()
        self.tray.stop()
        self.ui.quit()
