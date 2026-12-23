"""Fake-Claude-CLI: spricht stream-json über stdin/stdout (für test_claude.py)."""

import json
import sys
import time


def emit(obj: dict) -> None:
    sys.stdout.write(json.dumps(obj) + "\n")
    sys.stdout.flush()


def text_of(content) -> str:
    if isinstance(content, str):
        return content
    return "".join(b.get("text", "") for b in content if b.get("type") == "text")


def main() -> None:
    sys.stdin.reconfigure(encoding="utf-8")
    sys.stdout.reconfigure(encoding="utf-8")
    emit({"type": "system", "subtype": "init", "session_id": "fake", "tools": [], "permissionMode": "dontAsk"})
    for line in sys.stdin:
        line = line.strip()
        if not line:
            continue
        msg = json.loads(line)
        text = text_of(msg["message"]["content"])
        if text == "EXIT":
            sys.exit(0)
        if text == "SLEEP":
            time.sleep(30)
            continue
        emit({"type": "system", "subtype": "init", "session_id": "fake"})
        emit(
            {
                "type": "assistant",
                "message": {
                    "role": "assistant",
                    "content": [{"type": "tool_use", "id": "t1", "name": "Grep", "input": {"pattern": "foo"}}],
                },
            }
        )
        if text == "ERROR":
            emit(
                {
                    "type": "result",
                    "subtype": "success",
                    "is_error": True,
                    "result": "Failed to authenticate: fake",
                    "session_id": "fake",
                    "duration_ms": 1,
                    "permission_denials": [],
                }
            )
            continue
        emit(
            {
                "type": "result",
                "subtype": "success",
                "is_error": False,
                "result": "ECHO: " + text,
                "session_id": "fake",
                "duration_ms": 12,
                "permission_denials": [],
                "total_cost_usd": 0,
            }
        )


if __name__ == "__main__":
    main()
