"""JSON-Zeilen über einen Unix-Socket. Nur Standardbibliothek: läuft auch im System-Python von GUI und Leuchtrand."""
from __future__ import annotations

import json
import os
import socket
from pathlib import Path
from typing import Iterator


def socket_path() -> Path:
    return Path(os.environ.get("XDG_RUNTIME_DIR") or f"/run/user/{os.getuid()}") / "selfwhisper.sock"


def connect(timeout: float | None = 5.0) -> socket.socket:
    s = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
    s.settimeout(timeout)
    try:
        s.connect(str(socket_path()))
    except OSError:
        s.close()
        raise
    return s


def request(cmd: str, timeout: float = 5.0, **args) -> dict:
    """Ein Kommando, eine Antwort. OSError, wenn der Dienst nicht läuft; RuntimeError bei gemeldetem Fehler."""
    with connect(timeout) as s:
        s.sendall(json.dumps({"cmd": cmd, **args}).encode() + b"\n")
        with s.makefile("r", encoding="utf-8") as f:
            line = f.readline()
    if not line:
        raise OSError("Verbindung vom Dienst beendet")
    reply = json.loads(line)
    if not reply.get("ok"):
        raise RuntimeError(reply.get("error") or "Unbekannter Fehler")
    return reply


def events() -> Iterator[dict]:
    """Ereignisstrom des Dienstes (state, level, flash, config, recent); endet, wenn der Dienst endet."""
    with connect() as s:
        s.sendall(b'{"cmd": "subscribe"}\n')
        s.settimeout(None)
        with s.makefile("r", encoding="utf-8") as f:
            for line in f:
                yield json.loads(line)
