"""Screenshot des Monitors, auf dem ein Fenster liegt (für den Voice-Agent)."""
from __future__ import annotations

import ctypes
import io

import win32api
from PIL import Image, ImageGrab

_MONITOR_DEFAULTTONEAREST = 2
_DPI_PER_MONITOR_AWARE_V2 = -4

_user32 = ctypes.windll.user32
_user32.SetThreadDpiAwarenessContext.argtypes = [ctypes.c_void_p]
_user32.SetThreadDpiAwarenessContext.restype = ctypes.c_void_p


def capture_window_monitor(hwnd: int, max_side: int = 1568, quality: int = 85) -> bytes:
    """JPEG des gesamten Monitors von `hwnd`, längste Seite höchstens `max_side` Pixel."""
    # Thread-lokal: Monitor-Rechteck und Grab müssen in physischen Pixeln übereinstimmen.
    previous = _user32.SetThreadDpiAwarenessContext(ctypes.c_void_p(_DPI_PER_MONITOR_AWARE_V2))
    try:
        mon = win32api.MonitorFromWindow(hwnd or 0, _MONITOR_DEFAULTTONEAREST)
        rect = tuple(win32api.GetMonitorInfo(mon)["Monitor"])
        image = ImageGrab.grab(bbox=rect, all_screens=True)
    finally:
        if previous:
            _user32.SetThreadDpiAwarenessContext(ctypes.c_void_p(previous))
    image = image.convert("RGB")
    image.thumbnail((max_side, max_side), Image.LANCZOS)
    buf = io.BytesIO()
    image.save(buf, format="JPEG", quality=quality)
    return buf.getvalue()
