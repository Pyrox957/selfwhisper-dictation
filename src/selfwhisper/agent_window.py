"""Ergebnisfenster des Voice-Agents: Anzeige ohne Fokusraub, Nachbessern, Einfügen."""
from __future__ import annotations

import base64
import logging
import threading
import time
import tkinter as tk
from datetime import datetime
from tkinter import ttk
from typing import TYPE_CHECKING, Any, Callable

from .claude import ClaudeError, ClaudeTimeout, strip_single_code_fence, tool_activity
from .config import Config
from .paste import focus_window, foreground_window, paste_text, set_clipboard_text
from .prompts import agent_user_text, refinement_text
from .ui import COLOR_AGENT, WS_EX_NOACTIVATE, Ui, modify_ex_style, toplevel_hwnd, work_area

if TYPE_CHECKING:
    from .agent import AgentRun

log = logging.getLogger(__name__)

_WIDTH, _HEIGHT, _MARGIN = 620, 460, 24
_COLOR_ERROR = "#a4262c"
_COLOR_TEXT = "#323130"


def _one_line(msg: str, limit: int = 300) -> str:
    msg = " ".join(msg.split())
    return msg if len(msg) <= limit else msg[: limit - 1] + "…"


class AgentWindow:
    """Tk-Toplevel. Konstruktion und alle `_`-Methoden laufen im Tk-Thread; Turns in eigenen Threads."""

    def __init__(
        self,
        ui: Ui,
        run: "AgentRun",
        instruction: str,
        get_config: Callable[[], Config],
        notify: Callable[[str, str], None],
        on_closed: Callable[["AgentWindow"], None],
    ) -> None:
        self._ui = ui
        self.run = run
        self._instruction = instruction
        self._get_config = get_config
        self._notify = notify
        self._on_closed = on_closed

        self._lock = threading.Lock()
        self._busy = True  # erster Turn läuft sofort an
        self._dead = False  # Timeout, Abbruch oder Prozess beendet
        self._cancelled = False
        self._closed = False
        self._inserting = False
        self._turn_started = time.monotonic()
        self.hwnd = 0

        self._build()

    # -- thread-sicher lesbar -------------------------------------------
    @property
    def busy(self) -> bool:
        with self._lock:
            return self._busy

    @property
    def can_refine(self) -> bool:
        return self.run.session.alive and not self._dead

    # -- Aufbau (Tk-Thread) ---------------------------------------------
    def _build(self) -> None:
        title_instr = " ".join(self._instruction.split())[:40]
        win = tk.Toplevel(self._ui.root)
        self._win = win
        win.title("SelfWhisper Agent – " + title_instr)
        win.attributes("-topmost", True)
        win.minsize(420, 300)
        left, top, right, bottom = work_area(self.run.target_hwnd)
        x = max(left, right - _MARGIN - _WIDTH)
        y = max(top, bottom - _MARGIN - _HEIGHT)
        win.geometry(f"{_WIDTH}x{_HEIGHT}+{x}+{y}")
        win.protocol("WM_DELETE_WINDOW", self._close)

        self._status = ttk.Label(win, text="Agent arbeitet …", foreground=COLOR_AGENT, wraplength=_WIDTH - 24, justify="left")
        self._status.pack(side="top", fill="x", padx=12, pady=(10, 4))

        # Unten zuerst packen, damit der Text den Rest füllt.
        btn_row = ttk.Frame(win)
        btn_row.pack(side="bottom", fill="x", padx=12, pady=(4, 12))
        self._btn_insert = ttk.Button(btn_row, text="Einfügen", command=self._insert)
        self._btn_insert.pack(side="left")
        self._btn_copy = ttk.Button(btn_row, text="Kopieren", command=self._copy)
        self._btn_copy.pack(side="left", padx=(6, 0))
        self._btn_close = ttk.Button(btn_row, text="Schließen", command=self._close)
        self._btn_close.pack(side="right")
        self._btn_cancel = ttk.Button(btn_row, text="Abbrechen", command=self._cancel)
        self._btn_cancel.pack(side="right", padx=(0, 6))

        refine_row = ttk.Frame(win)
        refine_row.pack(side="bottom", fill="x", padx=12, pady=(6, 0))
        ttk.Label(refine_row, text="Nachbessern:").pack(side="left")
        self._entry = ttk.Entry(refine_row)
        self._entry.pack(side="left", fill="x", expand=True, padx=6)
        self._btn_send = ttk.Button(refine_row, text="Senden", command=self._send_entry)
        self._btn_send.pack(side="left")

        text_frame = ttk.Frame(win)
        text_frame.pack(side="top", fill="both", expand=True, padx=12)
        scroll = ttk.Scrollbar(text_frame, orient="vertical")
        scroll.pack(side="right", fill="y")
        self._text = tk.Text(
            text_frame, wrap="word", font=("Segoe UI", 10), undo=True, relief="solid", borderwidth=1,
            yscrollcommand=scroll.set, padx=6, pady=6,
        )
        self._text.pack(side="left", fill="both", expand=True)
        scroll.configure(command=self._text.yview)

        win.bind("<Control-Return>", self._on_insert_key)
        self._text.bind("<Control-Return>", self._on_insert_key)
        self._entry.bind("<Control-Return>", self._on_insert_key)
        self._entry.bind("<Return>", lambda _e: self._send_entry() or "break")
        win.bind("<Escape>", lambda _e: self._close())

        self._apply_state()

        # Anzeigen ohne Fokusraub.
        prev_fg = foreground_window()
        win.withdraw()
        win.update_idletasks()
        hwnd = toplevel_hwnd(win)
        modify_ex_style(hwnd, add=WS_EX_NOACTIVATE)
        win.deiconify()
        self.hwnd = hwnd
        # Tk aktiviert das Fenster beim Einblenden trotzdem (Kontingenz laut Plan): Fokus zurückgeben.
        # Solange unser Prozess Vordergrund hat, ist SetForegroundWindow erlaubt.
        for delay in (0, 40, 120, 300):
            win.after(delay, self._give_focus_back, prev_fg)
        win.after(400, self._allow_activation)

    def _give_focus_back(self, prev_fg: int) -> None:
        if not self._closed and prev_fg and prev_fg != self.hwnd and foreground_window() == self.hwnd:
            focus_window(prev_fg)

    def _allow_activation(self) -> None:
        if not self._closed:
            modify_ex_style(self.hwnd, remove=WS_EX_NOACTIVATE)

    # -- Zustand (Tk-Thread) --------------------------------------------
    @staticmethod
    def _enable(widget: Any, on: bool) -> None:
        if isinstance(widget, tk.Text):
            widget.configure(state="normal" if on else "disabled")
        else:
            widget.state(["!disabled"] if on else ["disabled"])

    def _apply_state(self) -> None:
        busy = self._busy
        refine_ok = not busy and self.can_refine
        self._enable(self._text, not busy)
        self._enable(self._entry, refine_ok)
        self._enable(self._btn_send, refine_ok)
        self._enable(self._btn_insert, not busy)
        self._enable(self._btn_cancel, busy)

    def _set_busy(self, busy: bool) -> None:
        with self._lock:
            self._busy = busy
        self._apply_state()

    def _set_status(self, text: str, color: str = _COLOR_TEXT) -> None:
        if self._closed:
            return
        self._status.configure(text=text, foreground=color)

    def _get_text(self) -> str:
        return self._text.get("1.0", "end-1c")

    def _set_text(self, text: str) -> None:
        was_disabled = str(self._text.cget("state")) == "disabled"
        if was_disabled:
            self._text.configure(state="normal")
        self._text.delete("1.0", "end")
        self._text.insert("1.0", text)
        self._text.edit_reset()
        self._text.yview_moveto(0)
        if was_disabled:
            self._text.configure(state="disabled")

    # -- Turns ----------------------------------------------------------
    def start_first_turn(self, instruction: str) -> None:
        """Aus beliebigem Thread aufrufbar; der Fensteraufbau hat den busy-Zustand schon gesetzt."""

        def build() -> list[dict]:
            shot = self.run.screenshot_jpeg
            content: list[dict] = [
                {
                    "type": "text",
                    "text": agent_user_text(instruction, self.run.window_title, datetime.now(), bool(shot)),
                }
            ]
            if shot:
                content.append(
                    {
                        "type": "image",
                        "source": {
                            "type": "base64",
                            "media_type": "image/jpeg",
                            "data": base64.b64encode(shot).decode("ascii"),
                        },
                    }
                )
            return content

        self._turn_started = time.monotonic()
        self._spawn_turn(build)

    def submit_refinement(self, text: str) -> None:
        """Thread-sicher: neuer Turn mit Änderungswunsch und aktuellem Fensterinhalt."""
        self._ui.call(self._refine, text)

    def _refine(self, text: str) -> None:
        if self._closed or self._inserting:
            return
        text = text.strip()
        if not text:
            return
        if self._busy or not self.can_refine:
            log.info("Nachbessern ignoriert (busy=%s, can_refine=%s)", self._busy, self.can_refine)
            return
        content = refinement_text(text, self._get_text())
        self._set_busy(True)
        self._set_status("Agent arbeitet …", COLOR_AGENT)
        self._turn_started = time.monotonic()
        self._spawn_turn(lambda: content)

    def _send_entry(self) -> None:
        if self._busy or self._closed:
            return
        text = self._entry.get().strip()
        if not text:
            return
        if not self.can_refine:
            self._set_status("Nachbessern nicht mehr möglich – Agent beendet", _COLOR_ERROR)
            return
        self._entry.delete(0, "end")
        self._refine(text)

    def _spawn_turn(self, build: Callable[[], str | list[dict]]) -> None:
        threading.Thread(target=self._turn, args=(build,), name="agent-turn", daemon=True).start()

    def _turn(self, build: Callable[[], str | list[dict]]) -> None:
        session = self.run.session
        started = self._turn_started
        try:
            content = build()
            reply = session.ask(content, self._get_config().agent.timeout_s, on_event=self._on_event)
        except ClaudeTimeout as e:
            self._ui.call(self._turn_failed, str(e), True)
        except ClaudeError as e:
            self._ui.call(self._turn_failed, str(e), None)
        except Exception as e:
            log.exception("Agent-Turn fehlgeschlagen")
            self._ui.call(self._turn_failed, f"{type(e).__name__}: {e}", None)
        else:
            text = strip_single_code_fence(reply.text.strip())
            self._ui.call(self._turn_done, text, len(reply.permission_denials), time.monotonic() - started)

    def _on_event(self, event: dict) -> None:
        activity = tool_activity(event, cwd=self.run.session.cwd)
        if activity:
            self._ui.call(self._activity, activity)

    def _activity(self, text: str) -> None:
        if self._busy:
            self._set_status(text, COLOR_AGENT)

    def _turn_done(self, text: str, denials: int, elapsed: float) -> None:
        if self._closed:
            return
        self._set_text(text)
        status = f"Fertig ({elapsed:.1f} s)"
        if denials:
            status += f" · {denials} Aktion(en) verweigert"
        self._set_busy(False)
        self._set_status(status)

    def _turn_failed(self, msg: str, fatal: bool | None) -> None:
        """fatal=None: tot, wenn der Prozess nicht mehr lebt."""
        if self._closed:
            return
        if self._cancelled:
            self._dead = True
            status, color = "Abgebrochen", _COLOR_TEXT
        else:
            if fatal or (fatal is None and not self.run.session.alive):
                self._dead = True
            status, color = "Fehler: " + _one_line(msg or "Unbekannter Fehler"), _COLOR_ERROR
        self._set_busy(False)
        self._set_status(status, color)

    # -- Aktionen (Tk-Thread) -------------------------------------------
    def _on_insert_key(self, _event: Any) -> str:
        self._insert()
        return "break"

    def _insert(self) -> None:
        if self._busy or self._closed or self._inserting:
            return
        text = self._get_text()
        if not text.strip():
            self._set_status("Kein Text zum Einfügen")
            return
        # Solange unser Prozess Vordergrund hat, darf er den Fokus zurückgeben.
        if not focus_window(self.run.target_hwnd):
            self._set_status("Zielfenster nicht erreichbar – Ergebnis in Zwischenablage", _COLOR_ERROR)
            threading.Thread(target=self._clipboard_fallback, args=(text,), name="agent-clipboard", daemon=True).start()
            return
        self._inserting = True
        self._win.withdraw()
        threading.Thread(target=self._paste_worker, args=(text,), name="agent-paste", daemon=True).start()

    def _clipboard_fallback(self, text: str) -> None:
        try:
            set_clipboard_text(text)
        except Exception:
            log.exception("Zwischenablage nicht beschreibbar")
            self._notify("SelfWhisper", "Zielfenster nicht erreichbar und Zwischenablage nicht verfügbar")
            return
        self._notify("SelfWhisper", "Zielfenster nicht erreichbar – Ergebnis in Zwischenablage")

    def _paste_worker(self, text: str) -> None:
        time.sleep(0.1)
        try:
            paste_text(text)
        except Exception as e:
            log.exception("Einfügen fehlgeschlagen")
            self._ui.call(self._paste_failed, str(e))
            return
        try:
            self.run.session.close()
        except Exception:
            log.exception("Agent-Session konnte nicht beendet werden")
        self._ui.call(self._destroy)

    def _paste_failed(self, msg: str) -> None:
        if self._closed:
            return
        self._inserting = False
        self._win.deiconify()
        self._set_status("Fehler beim Einfügen: " + _one_line(msg), _COLOR_ERROR)
        self._notify("SelfWhisper", "Einfügen fehlgeschlagen: " + _one_line(msg))

    def _copy(self) -> None:
        if self._closed:
            return
        try:
            set_clipboard_text(self._get_text())
        except Exception as e:
            log.exception("Kopieren fehlgeschlagen")
            self._set_status("Fehler beim Kopieren: " + _one_line(str(e)), _COLOR_ERROR)
            return
        self._set_status("Kopiert")

    def _cancel(self) -> None:
        if not self._busy or self._closed:
            return
        self._cancelled = True
        self._dead = True
        self._set_status("Abbrechen …")
        threading.Thread(target=self.run.session.kill, name="agent-kill", daemon=True).start()

    def _close(self) -> None:
        if self._closed or self._inserting:
            return
        busy = self._busy
        self._dead = True
        session = self.run.session
        threading.Thread(
            target=session.kill if busy else session.close, name="agent-session-end", daemon=True
        ).start()
        self._destroy()

    def _destroy(self) -> None:
        if self._closed:
            return
        self._closed = True
        try:
            self._win.destroy()
        except tk.TclError:
            log.debug("Agent-Fenster war schon zerstört", exc_info=True)
        try:
            self._on_closed(self)
        except Exception:
            log.exception("on_closed fehlgeschlagen")

    # -- App-Ende (beliebiger Thread) -----------------------------------
    def shutdown(self) -> None:
        """Session hart beenden und Fenster zerstören."""
        self._dead = True
        self.run.session.kill()
        self._ui.call(self._destroy)
