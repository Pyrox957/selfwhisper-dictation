import sys
from pathlib import Path

import pytest

from selfwhisper.claude import (
    ClaudeError,
    ClaudeSession,
    ClaudeTimeout,
    agent_args,
    dictation_args,
    strip_single_code_fence,
    tool_activity,
)

FAKE = str(Path(__file__).with_name("fake_claude.py"))


@pytest.fixture
def session(tmp_path):
    s = ClaudeSession.spawn([sys.executable, FAKE], tmp_path)
    yield s
    s.kill()


def test_two_turns_same_process(session):
    pid = session.proc.pid
    assert session.ask("eins", 10).text == "ECHO: eins"
    reply = session.ask([{"type": "text", "text": "zwei"}], 10)
    assert reply.text == "ECHO: zwei"
    assert reply.session_id == "fake"
    assert reply.permission_denials == []
    assert session.proc.pid == pid and session.alive


def test_on_event_and_tool_activity(session):
    events = []
    session.ask("x", 10, on_event=events.append)
    types = [e["type"] for e in events]
    assert "assistant" in types and types[-1] == "result"
    acts = [a for a in (tool_activity(e) for e in events) if a]
    assert acts == ["Suche: foo"]


def test_timeout_kills_process(session):
    with pytest.raises(ClaudeTimeout):
        session.ask("SLEEP", 1)
    session.proc.wait(5)
    assert not session.alive


def test_error_result(session):
    with pytest.raises(ClaudeError) as ei:
        session.ask("ERROR", 10)
    assert not isinstance(ei.value, ClaudeTimeout)
    assert "authenticate" in str(ei.value)


def test_exit_without_result(session):
    with pytest.raises(ClaudeError) as ei:
        session.ask("EXIT", 10)
    assert not isinstance(ei.value, ClaudeTimeout)
    assert str(ei.value).startswith("Claude beendet")


def test_close_ends_process(session):
    session.ask("a", 10)
    session.close()
    assert not session.alive


def test_args_effort_optional():
    a = dictation_args("m", "low", "p.md")
    assert a[a.index("--effort") + 1] == "low"
    assert a[a.index("--tools") + 1] == ""
    assert "--effort" not in dictation_args("m", "", "p.md")
    ag = agent_args("m", "", "p.md")
    assert "--effort" not in ag
    assert ag[ag.index("--permission-mode") + 1] == "dontAsk"
    assert ag[ag.index("--allowedTools") + 1] == "Edit(/**) WebSearch WebFetch"
    assert ag[-2:] == ["--append-system-prompt-file", "p.md"]


def test_tool_activity_variants():
    def ev(name, **inp):
        return {"type": "assistant", "message": {"content": [{"type": "tool_use", "name": name, "input": inp}]}}

    assert tool_activity(ev("Glob", pattern="**/*.md")) == "Suche: **/*.md"
    assert tool_activity(ev("Read", file_path="a/b.md")) == "Lese: a/b.md"
    assert tool_activity(ev("Write", file_path="n.md")) == "Schreibe: n.md"
    assert tool_activity(ev("WebSearch", query="q")) == "Web: q"
    assert tool_activity(ev("WebFetch", url="http://x")) == "Web: http://x"
    assert tool_activity({"type": "assistant", "message": {"content": [{"type": "text", "text": "hi"}]}}) is None
    assert tool_activity({"type": "result"}) is None


def test_strip_single_code_fence():
    assert strip_single_code_fence("```sql\nSELECT 1;\nSELECT 2;\n```") == "SELECT 1;\nSELECT 2;"
    assert strip_single_code_fence("  ```\nabc\n```  \n") == "abc"
    plain = "Hallo\nWelt"
    assert strip_single_code_fence(plain) == plain
    two = "```a\nx\n```\ntext\n```b\ny\n```"
    assert strip_single_code_fence(two) == two
    partial = "Text\n```a\nx\n```"
    assert strip_single_code_fence(partial) == partial
