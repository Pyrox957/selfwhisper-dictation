"""Diktat-Protokoll (optional): Audio sowie Roh- und Endtext lokal speichern, um Fehler zuzuordnen.

Pro Diktat eine WAV-Datei (16 kHz, 16 Bit) und eine Zeile in `history.jsonl`. Nur die letzten `keep` Einträge
bleiben erhalten. Die Daten verlassen den Rechner nicht; wer das Protokoll einschaltet, speichert aber
gesprochene Inhalte im Klartext (Tray: „Diktate protokollieren“ oder `[dictation] history`).
"""
from __future__ import annotations

import json
import logging
import re
import threading
import wave
from datetime import datetime
from pathlib import Path

import numpy as np

log = logging.getLogger(__name__)

SAMPLE_RATE = 16000
INDEX = "history.jsonl"
_OWN_WAV = re.compile(r"\d{8}-\d{6}-\d{3}(-\d+)?\.wav")


class DictationHistory:
    def __init__(self, folder: Path, keep: int):
        self.folder = Path(folder)
        self.keep = max(1, int(keep))
        self._lock = threading.Lock()

    def add(self, audio: np.ndarray, record: dict) -> str:
        """Speichert ein Diktat und gibt den Namen der WAV-Datei zurück."""
        now = datetime.now()
        stem = f"{now:%Y%m%d-%H%M%S-%f}"[:-3]  # die Windows-Uhr tickt nur etwa alle 15 ms: Namen können kollidieren
        pcm = (np.clip(np.asarray(audio, dtype=np.float32), -1.0, 1.0) * 32767.0).astype("<i2")
        with self._lock:
            self.folder.mkdir(parents=True, exist_ok=True)
            name, k = f"{stem}.wav", 1
            while (self.folder / name).exists():
                k += 1
                name = f"{stem}-{k}.wav"
            with wave.open(str(self.folder / name), "wb") as w:
                w.setnchannels(1)
                w.setsampwidth(2)
                w.setframerate(SAMPLE_RATE)
                w.writeframes(pcm.tobytes())
            entry = {"ts": now.isoformat(timespec="seconds"), "wav": name, **record}
            with open(self.folder / INDEX, "a", encoding="utf-8") as f:
                f.write(json.dumps(entry, ensure_ascii=False) + "\n")
            self._prune()
        return name

    def entries(self) -> list[dict]:
        path = self.folder / INDEX
        if not path.exists():
            return []
        out = []
        for line in path.read_text(encoding="utf-8").splitlines():
            try:
                out.append(json.loads(line))
            except json.JSONDecodeError:
                log.warning("Beschädigte Zeile in %s übersprungen", path)
        return out

    def _prune(self) -> None:
        entries = self.entries()
        kept = entries[-self.keep:]
        if len(kept) != len(entries):
            (self.folder / INDEX).write_text(
                "".join(json.dumps(e, ensure_ascii=False) + "\n" for e in kept), encoding="utf-8"
            )
        referenced = {e.get("wav") for e in kept}
        for wav in self.folder.glob("*.wav"):
            if _OWN_WAV.fullmatch(wav.name) and wav.name not in referenced:
                wav.unlink(missing_ok=True)
