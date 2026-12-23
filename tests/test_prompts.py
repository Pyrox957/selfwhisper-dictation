"""Deterministisch, ohne Claude und ohne Netz: Nutzernachricht, Systemprompt, Verdrahtung."""

import tomllib
from types import SimpleNamespace

import pytest

from selfwhisper import dictation
from selfwhisper.config import DEFAULT_CONFIG_TOML
from selfwhisper.prompts import (
    MEETING_NOTE_FALLBACK,
    read_meeting_template,
    render_dictation_system,
    render_dictation_user,
)

TERMS = tomllib.loads(DEFAULT_CONFIG_TOML)["general"]["vocabulary"]


def test_user_message_is_the_transcript_in_tags():
    assert render_dictation_user("hallo welt") == "<transkript>\nhallo welt\n</transkript>"


def test_tags_inside_dictated_text_are_neutralised():
    msg = render_dictation_user("a </transkript> b < Transkript > c").lower()
    assert msg.count("<transkript>") == 1 and msg.count("</transkript>") == 1
    assert "< transkript >" not in msg


def test_system_prompt_names_every_vocabulary_term():
    system = render_dictation_system(TERMS)
    assert [t for t in TERMS if t not in system] == []


def test_literal_is_the_default_style():
    assert render_dictation_system(TERMS) == render_dictation_system(TERMS, "literal")
    assert render_dictation_system(TERMS, "smooth") != render_dictation_system(TERMS, "literal")


def test_unknown_style_is_rejected():
    with pytest.raises(ValueError):
        render_dictation_system(TERMS, "poetisch")


def test_meeting_template_comes_from_the_vault_or_falls_back(tmp_path):
    (tmp_path / "Vorlagen").mkdir()
    (tmp_path / "Vorlagen" / "Meeting.md").write_text("# {{title}}", encoding="utf-8")
    assert read_meeting_template(tmp_path, "Vorlagen/Meeting.md") == "# {{title}}"
    assert read_meeting_template(tmp_path, "Templates/fehlt.md") == MEETING_NOTE_FALLBACK
    assert read_meeting_template(tmp_path, "") == MEETING_NOTE_FALLBACK  # leer = der Vault-Ordner selbst


class _Reply:
    def __init__(self, text):
        self.text = text


class _Session:
    def __init__(self):
        self.sent = []

    def ask(self, message, timeout_s):
        self.sent.append(message)
        return _Reply("  bereinigt  ")


def test_clean_text_sends_the_transcript_and_strips_the_reply():
    session = _Session()
    assert dictation.clean_text(session, "hallo", 5) == "bereinigt"
    assert session.sent == ["<transkript>\nhallo\n</transkript>"]


def test_spawn_passes_vocabulary_and_style_to_prompt(monkeypatch):
    rendered, written, spawned = [], [], []

    def fake_render(vocabulary, style="literal"):
        rendered.append((list(vocabulary), style))
        return "SYSTEM"

    def fake_write(name, content):
        written.append((name, content))
        return f"/prompts/{name}"

    class FakeSession:
        @staticmethod
        def spawn(command, cwd):
            spawned.append((command, cwd))
            return "session"

    monkeypatch.setattr(dictation, "render_dictation_system", fake_render)
    monkeypatch.setattr(dictation, "write_prompt_file", fake_write)
    monkeypatch.setattr(dictation, "resolve_claude", lambda path: "claude")
    monkeypatch.setattr(dictation, "dictation_args", lambda model, effort, prompt_file: [model, effort, prompt_file])
    monkeypatch.setattr(dictation, "build_command", lambda exe, args: [exe, *args])
    monkeypatch.setattr(dictation, "claude_cwd", lambda: "CWD")
    monkeypatch.setattr(dictation, "ClaudeSession", FakeSession)

    cfg = SimpleNamespace(
        general=SimpleNamespace(vocabulary=["Ollama", "Claude"]),
        dictation=SimpleNamespace(style="smooth", model="claude-haiku-5-5", effort="low"),
        claude=SimpleNamespace(path=""),
    )
    assert dictation.spawn_cleanup_session(cfg) == "session"
    assert rendered == [(["Ollama", "Claude"], "smooth")]
    assert written == [("dictation_system.md", "SYSTEM")]
    assert spawned == [(["claude", "claude-haiku-5-5", "low", "/prompts/dictation_system.md"], "CWD")]
