"""Audio-Aufnahme (WASAPI über soundcard): Mikrofon und System-Loopback."""
from __future__ import annotations

import contextlib
import ctypes
import functools
import threading
from typing import Callable, Iterator, Literal

import numpy as np

SAMPLE_RATE = 16000
BLOCK = 1600  # 100 ms

_COINIT_MULTITHREADED = 0x0
_S_OK, _S_FALSE = 0, 1
_RPC_E_CHANGED_MODE = 0x80010106


@functools.cache
def _ole32():
    lib = ctypes.WinDLL("ole32")
    lib.CoInitializeEx.argtypes = [ctypes.c_void_p, ctypes.c_ulong]
    lib.CoInitializeEx.restype = ctypes.c_long
    lib.CoUninitialize.argtypes = []
    lib.CoUninitialize.restype = None
    return lib


@contextlib.contextmanager
def com_apartment() -> Iterator[None]:
    """COM (MTA) für den aufrufenden Thread.

    soundcard initialisiert COM nur in dem Thread, der das Modul importiert. Jeder andere Thread läuft nur so
    lange mit, wie irgendein Thread die MTA am Leben hält. Endet der erste Aufnahme-Thread, scheitert jeder
    spätere mit 0x800401F0 (CO_E_NOTINITIALIZED). Darum initialisiert jeder Aufnahme-Thread COM selbst.
    """
    ole32 = _ole32()
    hr = ole32.CoInitializeEx(None, _COINIT_MULTITHREADED) & 0xFFFFFFFF
    if hr not in (_S_OK, _S_FALSE, _RPC_E_CHANGED_MODE):
        raise OSError(f"COM-Initialisierung fehlgeschlagen (0x{hr:08X})")
    try:
        yield
    finally:
        if hr != _RPC_E_CHANGED_MODE:  # Thread war schon STA: nutzbar, aber nichts auszugleichen
            ole32.CoUninitialize()


def _soundcard():
    # Immer VOR com_apartment(): Der erste Import ruft selbst CoInitializeEx auf und wirft, wenn der Thread
    # COM schon initialisiert hat (S_FALSE). Lazy, weil der importierende Thread COM als MTA bekommt.
    import soundcard as sc

    return sc


def resolve_mic(name: str):
    sc = _soundcard()
    return sc.default_microphone() if not name else sc.get_microphone(name)


def resolve_loopback(name: str):
    sc = _soundcard()
    sp = sc.default_speaker() if not name else sc.get_speaker(name)
    return sc.get_microphone(sp.id, include_loopback=True)


class StreamCapture(threading.Thread):
    """Nimmt einen Stream in 100-ms-Blöcken auf (float32 mono 16 kHz)."""

    def __init__(
        self,
        source: Literal["mic", "loopback"],
        device: str,
        on_block: Callable[[np.ndarray], None],
        on_error: Callable[[BaseException], None] | None = None,
    ) -> None:
        super().__init__(name=f"capture-{source}", daemon=True)
        self.source = source
        self.device = device
        self.on_block = on_block
        self.on_error = on_error
        self.error: BaseException | None = None
        self.samples_captured = 0
        self.device_name = ""  # Name des aufnehmenden Geräts, sobald `ready` gesetzt ist
        self.ready = threading.Event()  # gesetzt, sobald das Gerät offen ist oder ein Fehler auftrat
        self._stop_event = threading.Event()

    def run(self) -> None:
        try:
            _soundcard()
            with com_apartment():
                self._record()
        except BaseException as e:  # noqa: BLE001 - Fehler melden statt Thread sterben lassen
            self.error = e
            if self.on_error is not None:
                self.on_error(e)
        finally:
            self.ready.set()

    def _record(self) -> None:
        # Eigene Methode: Gerät und Recorder sind weg, bevor com_apartment() CoUninitialize aufruft.
        dev = resolve_mic(self.device) if self.source == "mic" else resolve_loopback(self.device)
        self.device_name = str(dev.name)
        with dev.recorder(samplerate=SAMPLE_RATE, channels=1) as rec:
            self.ready.set()
            while not self._stop_event.is_set():
                block = rec.record(numframes=BLOCK)[:, 0].copy()
                self.samples_captured += len(block)
                self.on_block(block)

    def stop(self) -> None:
        self._stop_event.set()


class MicRecorder:
    """Sammelt Mikrofon-Audio bis stop()."""

    def __init__(self, device: str = "") -> None:
        self._blocks: list[np.ndarray] = []
        self._capture = StreamCapture("mic", device, self._blocks.append)

    def start(self, open_timeout_s: float = 5.0) -> None:
        """Startet die Aufnahme; wirft RuntimeError, wenn das Gerät nicht geöffnet werden kann."""
        self._capture.start()
        self._capture.ready.wait(open_timeout_s)
        if self._capture.error is not None:
            raise RuntimeError(str(self._capture.error)) from self._capture.error

    def stop(self) -> np.ndarray:
        self._capture.stop()
        if self._capture.is_alive():
            self._capture.join(2.0)
        if not self._blocks:
            return np.zeros(0, np.float32)
        return np.concatenate(self._blocks).astype(np.float32, copy=False)

    def blocks_since(self, n: int) -> list[np.ndarray]:
        """Bisher aufgenommene Blöcke ab Index n (für die Live-Erkennung; der Capture-Thread hängt nur an)."""
        return self._blocks[n:]

    @property
    def duration_s(self) -> float:
        return self._capture.samples_captured / SAMPLE_RATE

    @property
    def device_name(self) -> str:
        """Name des Mikrofons, das tatsächlich aufnimmt (bei leerer Konfiguration das Windows-Standardgerät)."""
        return self._capture.device_name
