"""Claude-Code-CLI als langlebiger stream-json-Prozess (Multi-Turn)."""

from __future__ import annotations

import json
import logging
import os
import queue
import re
import shutil
import signal
import subprocess
import threading
import time
from collections import deque
from dataclasses import dataclass, field
from pathlib import Path
from typing import Callable

log = logging.getLogger(__name__)

_NO_WINDOW = getattr(subprocess, "CREATE_NO_WINDOW", 0)


class ClaudeError(Exception):
    pass


class ClaudeTimeout(ClaudeError):
    pass


@dataclass
class ClaudeReply:
    text: str
    session_id: str
    duration_ms: int
    permission_denials: list = field(default_factory=list)


def resolve_claude(path_cfg: str) -> str:
    """config-Pfad, dann PATH, dann ~/.local/bin/claude.exe."""
    if path_cfg:
        found = shutil.which(path_cfg)
        if found:
            return found
        if Path(path_cfg).is_file():
            return path_cfg
    found = shutil.which("claude")
    if found:
        return found
    fallback = Path.home() / ".local" / "bin" / ("claude.exe" if os.name == "nt" else "claude")
    if fallback.is_file():
        return str(fallback)
    raise ClaudeError("Claude Code CLI nicht gefunden – [claude].path in config.toml setzen")


STREAM = [
    "-p",
    "--safe-mode",
    "--input-format",
    "stream-json",
    "--output-format",
    "stream-json",
    "--verbose",
    "--no-session-persistence",
]

AGENT_TOOLS = "Read,Glob,Grep,Write,Edit,WebSearch,WebFetch"
AGENT_ALLOWED = "Edit(/**) WebSearch WebFetch"
AGENT_DISALLOWED = "Edit(/.obsidian/**) Edit(/.smart-env/**) Edit(/.claude/**) Edit(/.agents/**)"


def _model_args(model: str, effort: str) -> list[str]:
    args = ["--model", model]
    if effort:
        args += ["--effort", effort]
    return args


def dictation_args(model: str, effort: str, prompt_file: Path | str) -> list[str]:
    """Argumente ohne Executable: keine Tools, eigener Systemprompt."""
    return [
        *STREAM,
        *_model_args(model, effort),
        "--tools",
        "",
        "--system-prompt-file",
        str(prompt_file),
    ]


def summary_args(model: str, effort: str, prompt_file: Path | str) -> list[str]:
    return dictation_args(model, effort, prompt_file)


def agent_args(model: str, effort: str, prompt_file: Path | str) -> list[str]:
    return [
        *STREAM,
        *_model_args(model, effort),
        "--permission-mode",
        "dontAsk",
        "--tools",
        AGENT_TOOLS,
        "--allowedTools",
        AGENT_ALLOWED,
        "--disallowedTools",
        AGENT_DISALLOWED,
        "--append-system-prompt-file",
        str(prompt_file),
    ]


def build_command(exe: str, args: list[str]) -> list[str]:
    return [exe, *args]


class ClaudeSession:
    """Ein Claude-Prozess; mehrere Turns nacheinander über stdin/stdout."""

    def __init__(self, proc: subprocess.Popen, cwd: Path):
        self.proc = proc
        self.cwd = Path(cwd)
        self._lines: queue.Queue[str | None] = queue.Queue()
        self._stderr_tail: deque[str] = deque(maxlen=20)
        self._reader = threading.Thread(target=self._read_stdout, name="claude-out", daemon=True)
        self._err_reader = threading.Thread(target=self._read_stderr, name="claude-err", daemon=True)
        self._reader.start()
        self._err_reader.start()

    @classmethod
    def spawn(cls, command: list[str], cwd: Path) -> ClaudeSession:
        try:
            proc = subprocess.Popen(
                command,
                cwd=cwd,
                stdin=subprocess.PIPE,
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                text=True,
                encoding="utf-8",
                bufsize=1,
                creationflags=_NO_WINDOW,
                start_new_session=os.name != "nt",  # eigene Prozessgruppe, damit kill() auch Kindprozesse trifft
            )
        except OSError as e:
            raise ClaudeError(f"Claude konnte nicht gestartet werden: {e}") from e
        return cls(proc, Path(cwd))

    # -- Reader-Threads -------------------------------------------------
    def _read_stdout(self) -> None:
        try:
            for line in self.proc.stdout:
                self._lines.put(line)
        except (OSError, ValueError):
            pass
        finally:
            self._lines.put(None)

    def _read_stderr(self) -> None:
        try:
            for line in self.proc.stderr:
                line = line.rstrip("\r\n")
                log.debug("claude stderr: %s", line)
                self._stderr_tail.append(line)
        except (OSError, ValueError):
            pass

    # -- API ------------------------------------------------------------
    @property
    def alive(self) -> bool:
        return self.proc.poll() is None

    def ask(
        self,
        content: str | list[dict],
        timeout_s: float,
        on_event: Callable[[dict], None] | None = None,
    ) -> ClaudeReply:
        msg = {"type": "user", "message": {"role": "user", "content": content}}
        try:
            self.proc.stdin.write(json.dumps(msg, ensure_ascii=False) + "\n")
            self.proc.stdin.flush()
        except (OSError, ValueError) as e:
            raise ClaudeError("Claude beendet: " + self._tail()) from e

        deadline = time.monotonic() + timeout_s
        while True:
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                self.kill()
                raise ClaudeTimeout(f"Claude hat nicht innerhalb von {timeout_s:g} s geantwortet")
            try:
                line = self._lines.get(timeout=remaining)
            except queue.Empty:
                continue  # Restzeit wird oben neu geprüft
            if line is None:
                self._lines.put(None)  # EOF für spätere ask()-Aufrufe erhalten
                raise ClaudeError("Claude beendet: " + self._tail())
            line = line.strip()
            if not line:
                continue
            try:
                event = json.loads(line)
            except json.JSONDecodeError:
                continue
            if not isinstance(event, dict):
                continue
            if on_event is not None:
                try:
                    on_event(event)
                except Exception:
                    log.exception("on_event fehlgeschlagen")
            if event.get("type") == "result":
                if event.get("is_error"):
                    raise ClaudeError(str(event.get("result") or "Unbekannter Claude-Fehler"))
                return ClaudeReply(
                    text=str(event.get("result") or ""),
                    session_id=str(event.get("session_id") or ""),
                    duration_ms=int(event.get("duration_ms") or 0),
                    permission_denials=list(event.get("permission_denials") or []),
                )

    def _tail(self) -> str:
        time.sleep(0.05)  # stderr-Thread kurz zu Ende laufen lassen
        return "\n".join(self._stderr_tail)

    def close(self) -> None:
        try:
            self.proc.stdin.close()
        except (OSError, ValueError):
            pass
        try:
            self.proc.wait(3)
        except subprocess.TimeoutExpired:
            self.kill()

    def kill(self) -> None:
        if self.proc.poll() is not None:
            return
        if os.name != "nt":
            try:
                os.killpg(self.proc.pid, signal.SIGKILL)
                self.proc.wait(3)
            except (OSError, subprocess.TimeoutExpired):
                log.warning("Claude-Prozess %d nicht beendbar", self.proc.pid)
            return
        try:
            subprocess.run(
                ["taskkill", "/PID", str(self.proc.pid), "/T", "/F"],
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                creationflags=_NO_WINDOW,
                timeout=10,
            )
        except (OSError, subprocess.SubprocessError):
            log.exception("taskkill fehlgeschlagen")
        if self.proc.poll() is None:
            try:
                self.proc.kill()
            except OSError:
                pass


def tool_activity(event: dict, cwd: Path | str | None = None) -> str | None:
    """Kurzer Statustext für das letzte tool_use eines assistant-Events."""
    if event.get("type") != "assistant":
        return None
    blocks = (event.get("message") or {}).get("content")
    if not isinstance(blocks, list):
        return None
    result = None
    for block in blocks:
        if not isinstance(block, dict) or block.get("type") != "tool_use":
            continue
        name = block.get("name")
        inp = block.get("input") or {}
        if name in ("Grep", "Glob"):
            result = f"Suche: {inp.get('pattern', '')}"
        elif name == "Read":
            result = f"Lese: {_rel_path(inp.get('file_path', ''), cwd)}"
        elif name in ("Write", "Edit"):
            result = f"Schreibe: {_rel_path(inp.get('file_path', ''), cwd)}"
        elif name == "WebSearch":
            result = f"Web: {inp.get('query', '')}"
        elif name == "WebFetch":
            result = f"Web: {inp.get('url', '')}"
    return result


def _rel_path(path: str, cwd: Path | str | None) -> str:
    if not path or cwd is None:
        return path
    try:
        return os.path.relpath(path, cwd) if os.path.isabs(path) and Path(path).is_relative_to(cwd) else path
    except ValueError:
        return path


_FENCE_RE = re.compile(r"^\s*```[\w-]*\n(.*?)\n```\s*$", re.DOTALL)


def strip_single_code_fence(text: str) -> str:
    """Entfernt einen Zaun, der den ganzen Text umschließt; sonst unverändert."""
    m = _FENCE_RE.match(text)
    if not m or "```" in m.group(1):
        return text
    return m.group(1)
