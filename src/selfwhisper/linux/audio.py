"""Mikrofon-Aufnahme über PipeWire (`parec`); gleiche Schnittstelle wie `selfwhisper.audio.MicRecorder`."""
from __future__ import annotations

import json
import logging
import subprocess
import threading
import time
from typing import Callable

import numpy as np

log = logging.getLogger(__name__)

SAMPLE_RATE = 16000
BLOCK = 800  # 50 ms: flüssige Pegelanzeige
TAIL_S = 0.15  # so lange läuft die Aufnahme nach dem Loslassen weiter, damit das letzte Wort nicht abreißt


def _pactl(*args: str) -> str:
    return subprocess.run(["pactl", *args], capture_output=True, text=True, timeout=3, check=True).stdout


def list_mics() -> list[dict]:
    """Echte Eingänge (keine Monitor-Quellen): name, label, bluetooth, available, default."""
    default = _pactl("get-default-source").strip()
    out = []
    for s in json.loads(_pactl("--format=json", "list", "sources")):
        if s["name"].endswith(".monitor"):
            continue
        port = next((p for p in s.get("ports", []) if p["name"] == s.get("active_port")), None)
        out.append({
            "name": s["name"],
            "label": s.get("description") or s["name"],
            "bluetooth": s["name"].startswith("bluez"),
            "available": port is None or port.get("availability") != "not available",
            "default": s["name"] == default,
        })
    return out


def resolve_mic(wanted: str) -> dict:
    """`wanted`: leer = Standardmikrofon, sonst Gerätename oder ein Teil der Bezeichnung."""
    mics = list_mics()
    for m in mics:
        if m["default"] if not wanted else (wanted == m["name"] or wanted.lower() in m["label"].lower()):
            return m
    raise RuntimeError(f"Mikrofon „{wanted}“ nicht gefunden" if wanted else "kein Mikrofon angeschlossen")


def bluetooth_in_call_mode() -> bool:
    cards = json.loads(_pactl("--format=json", "list", "cards"))
    return any(c["name"].startswith("bluez") and "headset" in str(c.get("active_profile")) for c in cards)


class LinuxMic:
    """Sammelt Audio bis stop(). Bluetooth-Kopfhörer brauchen 1–2 s bis zum Anrufmodus und liefern so lange exakte
    Nullen: die werden verworfen, und `on_ready` meldet erst den ersten Block mit echtem Signal."""

    def __init__(self, device: str, on_ready: Callable[[], None], on_level: Callable[[float], None],
                 on_error: Callable[[str], None]) -> None:
        self.mic = resolve_mic(device)
        self.device_name = self.mic["label"]
        self.ready = False
        self._on_ready, self._on_level, self._on_error = on_ready, on_level, on_error
        self._blocks: list[np.ndarray] = []
        self._stopping = False
        self._proc: subprocess.Popen | None = None
        self._thread = threading.Thread(target=self._run, name="capture-mic", daemon=True)

    def start(self) -> None:
        self._proc = subprocess.Popen(
            ["parec", f"--device={self.mic['name']}", "--format=float32le", f"--rate={SAMPLE_RATE}", "--channels=1",
             "--latency-msec=40", "--raw", "--client-name=SelfWhisper", "--stream-name=Diktat"],
            stdout=subprocess.PIPE, stderr=subprocess.PIPE,
        )
        self._thread.start()

    def _run(self) -> None:
        assert self._proc is not None and self._proc.stdout is not None
        while True:
            data = self._proc.stdout.read(BLOCK * 4)
            data = data[: len(data) // 4 * 4]
            if not data:
                break
            block = np.frombuffer(data, np.float32).copy()
            if not self.ready:
                if not block.any():
                    continue
                self.ready = True
                self._on_ready()
            self._blocks.append(block)
            self._on_level(float(np.sqrt(np.mean(block * block))))
        if not self._stopping:
            err = self._proc.stderr.read().decode(errors="replace").strip() if self._proc.stderr else ""
            self._on_error(err or "Aufnahme unerwartet beendet")

    def stop(self, tail: bool = True) -> np.ndarray:
        if self._proc is not None:
            if tail and self.ready:
                time.sleep(TAIL_S)
            self._stopping = True
            self._proc.terminate()
            self._thread.join(2.0)
            self._proc.wait(2)
        return np.concatenate(self._blocks) if self._blocks else np.zeros(0, np.float32)

    def blocks_since(self, n: int) -> list[np.ndarray]:
        return self._blocks[n:]
