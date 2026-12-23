"""Voice-Agent: Lauf starten (Session + Screenshot) und Ergebnisfenster verwalten."""
from __future__ import annotations

import logging
import threading
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from typing import Callable

from .agent_window import AgentWindow
from .claude import ClaudeError, ClaudeSession, agent_args, build_command, resolve_claude
from .config import Config
from .paste import window_title
from .prompts import read_agents_md, render_agent_system, write_prompt_file
from .screenshot import capture_window_monitor
from .ui import Ui

log = logging.getLogger(__name__)


class AgentError(Exception):
    pass


@dataclass
class AgentRun:
    target_hwnd: int
    window_title: str
    session: ClaudeSession
    screenshot_jpeg: bytes | None
    started: datetime


def start_run(cfg: Config, target_hwnd: int) -> AgentRun:
    """Vault prüfen, Promptdatei schreiben, Claude warm starten, ggf. Screenshot aufnehmen."""
    vault = Path(cfg.agent.vault)
    if not vault.is_dir():
        raise AgentError(f"Vault nicht gefunden: {vault}")
    try:
        prompt_file = write_prompt_file("agent_system.md", render_agent_system(read_agents_md(vault)))
        command = build_command(
            resolve_claude(cfg.claude.path),
            agent_args(cfg.agent.model, cfg.agent.effort, prompt_file),
        )
        session = ClaudeSession.spawn(command, vault)
    except (ClaudeError, OSError) as e:
        raise AgentError(str(e)) from e

    screenshot: bytes | None = None
    if cfg.agent.screenshot:
        try:
            screenshot = capture_window_monitor(target_hwnd)
        except Exception:
            log.exception("Screenshot fehlgeschlagen – Agent läuft ohne")
    return AgentRun(
        target_hwnd=target_hwnd,
        window_title=window_title(target_hwnd),
        session=session,
        screenshot_jpeg=screenshot,
        started=datetime.now(),
    )


class AgentManager:
    """Verwaltet offene Agent-Fenster (mehrere parallel, je eigener Claude-Prozess)."""

    def __init__(self, ui: Ui, get_config: Callable[[], Config], notify: Callable[[str, str], None]) -> None:
        self._ui = ui
        self._get_config = get_config
        self._notify = notify
        self._lock = threading.Lock()
        self._windows: list[AgentWindow] = []

    def open_window(self, run: AgentRun, instruction: str) -> AgentWindow:
        """Fenster im Tk-Thread bauen, dann den ersten Turn in eigenem Thread starten."""
        try:
            window = self._ui.call_sync(self._create, run, instruction)
        except BaseException:
            run.session.kill()
            raise
        window.start_first_turn(instruction)
        return window

    def _create(self, run: AgentRun, instruction: str) -> AgentWindow:
        window = AgentWindow(self._ui, run, instruction, self._get_config, self._notify, self._on_closed)
        with self._lock:
            self._windows.append(window)
        return window

    def _on_closed(self, window: AgentWindow) -> None:
        with self._lock:
            if window in self._windows:
                self._windows.remove(window)

    def window_for_hwnd(self, hwnd: int) -> AgentWindow | None:
        if not hwnd:
            return None
        with self._lock:
            for window in self._windows:
                if window.hwnd == hwnd:
                    return window
        return None

    def kill_all(self) -> None:
        with self._lock:
            windows = list(self._windows)
        for window in windows:
            try:
                window.shutdown()
            except Exception:
                log.exception("Agent-Fenster konnte nicht beendet werden")
