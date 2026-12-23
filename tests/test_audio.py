"""Regression: Mikrofon-Aufnahme muss mehrfach hintereinander starten (Fehler 0x800401F0 ab der 2. Aufnahme)."""
import os
import subprocess
import sys
import textwrap
from pathlib import Path

import pytest

SRC = Path(__file__).resolve().parents[1] / "src"

# Läuft in einem frischen Prozess, dessen Hauptthread soundcard NICHT importiert: soundcard initialisiert COM nur
# im importierenden Thread (hier: der erste Aufnahme-Thread, der nach stop() endet).
SCRIPT = textwrap.dedent(
    """
    import sys, time
    from selfwhisper.audio import MicRecorder

    for i in range(3):
        rec = MicRecorder("")
        try:
            rec.start()
        except Exception as e:
            print(f"Aufnahme {i + 1} fehlgeschlagen: {e}")
            sys.exit(3 if i == 0 and "0x80070490" in str(e) else 1)  # E_NOTFOUND: kein Standard-Mikrofon
        if not rec.device_name:
            print(f"Aufnahme {i + 1}: Name des Mikrofons fehlt")
            sys.exit(4)
        time.sleep(0.6)
        audio = rec.stop()
        if len(audio) == 0:
            print(f"Aufnahme {i + 1} lieferte keine Samples")
            sys.exit(2)
    print("ok")
    """
)


@pytest.mark.skipif(sys.platform != "win32", reason="WASAPI/COM gibt es nur unter Windows")
def test_mic_recorder_starts_repeatedly():
    proc = subprocess.run(
        [sys.executable, "-c", SCRIPT],
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        timeout=90,
        env={**os.environ, "PYTHONPATH": str(SRC), "PYTHONUTF8": "1"},
    )
    if proc.returncode == 3:
        pytest.skip("kein Standard-Mikrofon vorhanden")
    assert proc.returncode == 0, proc.stdout + proc.stderr
