"""Diktat-Nachbearbeitung über einen Warm-Prozess von Claude Code."""
from __future__ import annotations

from dataclasses import dataclass

import numpy as np

from .claude import ClaudeSession, build_command, dictation_args, resolve_claude
from .config import Config
from .paths import claude_cwd
from .prompts import render_dictation_system, render_dictation_user, write_prompt_file

# Die Nachbearbeitung soll Schreibweisen korrigieren, nicht formulieren. Ändert sie mehr Buchstaben als diesen festen
# Betrag plus diesen Anteil des Rohtexts, wird der Rohtext eingefügt. Gemessen an Haiku-Antworten auf eigene Diktate:
# Von 387 Antworten des Prompts „literal“ fallen 3 durch (zwei davon hatten ein Wort gestrichen), von 96 Antworten
# des früheren Prompts auf lange Diktate 22 (die umformulierten), dazu jede ausgeführte oder gekürzte Anweisung
# („Übersetze ins Englische: …“ – 18 von 18 in den Testfällen).
MAX_CHANGED_BASE = 5
MAX_CHANGED_SHARE = 0.03


def spawn_cleanup_session(cfg: Config) -> ClaudeSession:
    """Startet Claude ohne Tools im leeren cwd; bootet, während noch gesprochen wird."""
    prompt_file = write_prompt_file(
        "dictation_system.md",
        render_dictation_system(cfg.general.vocabulary, cfg.dictation.style),
    )
    command = build_command(
        resolve_claude(cfg.claude.path),
        dictation_args(cfg.dictation.model, cfg.dictation.effort, prompt_file),
    )
    return ClaudeSession.spawn(command, claude_cwd())


def clean_text(session: ClaudeSession, raw: str, timeout_s: float) -> str:
    """Bereinigt ein Roh-Transkript."""
    return session.ask(render_dictation_user(raw), timeout_s).text.strip()


@dataclass(frozen=True)
class Deviation:
    changed: int  # Buchstaben und Ziffern, die die Nachbearbeitung gegenüber dem Rohtext geändert hat
    total: int  # Buchstaben und Ziffern im Rohtext

    @property
    def too_large(self) -> bool:
        return self.changed > MAX_CHANGED_BASE + MAX_CHANGED_SHARE * self.total


def _letters(text: str) -> np.ndarray:
    """Nur Buchstaben und Ziffern, ohne Groß-/Kleinschreibung (als Codepoints)."""
    return np.frombuffer("".join(ch for ch in text.casefold() if ch.isalnum()).encode("utf-32-le"), np.uint32)


def _edit_distance(a: np.ndarray, b: np.ndarray, delete_cost: int) -> int:
    """Levenshtein-Distanz von a nach b: Einfügen und Ersetzen kosten 1, Streichen aus a kostet delete_cost."""
    cols = np.arange(len(b) + 1)
    row = cols.copy()
    for i, ch in enumerate(a, 1):
        row = np.concatenate(([i * delete_cost], np.minimum(row[1:] + delete_cost, row[:-1] + (b != ch))))
        row = np.minimum.accumulate(row - cols) + cols  # Einfügen: row[j] = min(row[j], row[j-1] + 1)
    return int(row[-1])


def deviation(raw: str, cleaned: str, style: str = "literal") -> Deviation:
    """Wie stark die Nachbearbeitung vom Rohtext abweicht: Editierdistanz über Buchstaben und Ziffern.

    Leerzeichen, Bindestriche, Groß-/Kleinschreibung und Satzzeichen zählen nicht; ein korrigierter Begriff kostet
    wenige Buchstaben, ein ersetztes, erfundenes oder gestrichenes Wort seine ganze Länge. Im Stil „smooth“ ist
    Streichen frei (dafür ist er da); gezählt wird dort nur neuer Text.
    """
    a, b = _letters(raw), _letters(cleaned)
    if a.tobytes() == b.tobytes():
        return Deviation(0, len(a))
    return Deviation(_edit_distance(a, b, 0 if style == "smooth" else 1), len(a))
