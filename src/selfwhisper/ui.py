"""Tk-Hauptthread, thread-sichere Aufrufe und Aufnahme-Overlay (ohne Fokusraub)."""
from __future__ import annotations

import ctypes
import logging
import queue
import threading
import tkinter as tk
from concurrent.futures import Future
from typing import Any, Callable

import win32api

from .paste import foreground_window

log = logging.getLogger(__name__)

COLOR_DICTATION = "#d13438"
COLOR_AGENT = "#8764b8"
COLOR_PROCESSING = "#ca5010"
COLOR_INFO = "#605e5c"

WS_EX_LAYERED = 0x80000
WS_EX_TRANSPARENT = 0x20
WS_EX_TOOLWINDOW = 0x80
WS_EX_NOACTIVATE = 0x08000000
_GWL_EXSTYLE = -20
_GA_ROOT = 2
_HWND_TOPMOST = -1
_SWP_NOSIZE, _SWP_NOMOVE, _SWP_NOACTIVATE, _SWP_SHOWWINDOW = 0x1, 0x2, 0x10, 0x40
_MONITOR_DEFAULTTONEAREST = 2

_user32 = ctypes.windll.user32
_user32.GetAncestor.argtypes = [ctypes.c_void_p, ctypes.c_uint]
_user32.GetAncestor.restype = ctypes.c_void_p
_user32.GetWindowLongPtrW.argtypes = [ctypes.c_void_p, ctypes.c_int]
_user32.GetWindowLongPtrW.restype = ctypes.c_ssize_t
_user32.SetWindowLongPtrW.argtypes = [ctypes.c_void_p, ctypes.c_int, ctypes.c_ssize_t]
_user32.SetWindowLongPtrW.restype = ctypes.c_ssize_t
_user32.SetWindowPos.argtypes = [
    ctypes.c_void_p, ctypes.c_void_p, ctypes.c_int, ctypes.c_int, ctypes.c_int, ctypes.c_int, ctypes.c_uint,
]
_user32.SetWindowPos.restype = ctypes.c_int
_user32.ShowWindow.argtypes = [ctypes.c_void_p, ctypes.c_int]


def toplevel_hwnd(widget: tk.Misc) -> int:
    """Win32-HWND des Top-Level-Fensters (winfo_id() liefert nur das innere Tk-Fenster)."""
    return int(_user32.GetAncestor(widget.winfo_id(), _GA_ROOT) or 0)


def modify_ex_style(hwnd: int, add: int = 0, remove: int = 0) -> None:
    style = _user32.GetWindowLongPtrW(hwnd, _GWL_EXSTYLE)
    _user32.SetWindowLongPtrW(hwnd, _GWL_EXSTYLE, (style | add) & ~remove)


def work_area(hwnd: int) -> tuple[int, int, int, int]:
    """Work-Area (links, oben, rechts, unten) des Monitors, auf dem `hwnd` liegt."""
    mon = win32api.MonitorFromWindow(hwnd or 0, _MONITOR_DEFAULTTONEAREST)
    return tuple(win32api.GetMonitorInfo(mon)["Work"])  # type: ignore[return-value]


class Ui:
    """Besitzt die Tk-Wurzel. Alle Tk-Zugriffe anderer Threads laufen über `call`/`call_sync`."""

    def __init__(self) -> None:
        self._thread_id = threading.get_ident()
        self._q: queue.SimpleQueue[tuple[Callable[..., Any], tuple]] = queue.SimpleQueue()
        self.root = tk.Tk()
        self.root.withdraw()
        self._overlay: tk.Toplevel | None = None
        self._overlay_label: tk.Label | None = None
        self._overlay_stripe: tk.Frame | None = None
        self._overlay_hwnd = 0
        self._hide_job: str | None = None
        self.root.after(25, self._poll)

    # -- thread-sicherer Zugriff ---------------------------------------
    def call(self, fn: Callable[..., Any], *args: Any) -> None:
        self._q.put((fn, args))

    def call_sync(self, fn: Callable[..., Any], *args: Any, timeout: float = 5.0) -> Any:
        if threading.get_ident() == self._thread_id:
            return fn(*args)
        fut: Future = Future()

        def run() -> None:
            try:
                fut.set_result(fn(*args))
            except BaseException as e:  # an den Aufrufer weiterreichen
                fut.set_exception(e)

        self._q.put((run, ()))
        return fut.result(timeout)

    def _poll(self) -> None:
        while True:
            try:
                fn, args = self._q.get_nowait()
            except queue.Empty:
                break
            try:
                fn(*args)
            except Exception:
                log.exception("UI-Aufruf fehlgeschlagen")
        self.root.after(25, self._poll)

    def run(self) -> None:
        self.root.mainloop()

    def quit(self) -> None:
        self.call(self.root.quit)

    # -- Overlay -------------------------------------------------------
    def _ensure_overlay(self) -> None:
        if self._overlay is not None:
            return
        win = tk.Toplevel(self.root)
        win.overrideredirect(True)
        win.attributes("-topmost", True)
        win.attributes("-alpha", 0.92)
        win.configure(bg="#202020")
        stripe = tk.Frame(win, width=6, bg=COLOR_INFO)
        stripe.pack(side="left", fill="y")
        label = tk.Label(win, text="", font=("Segoe UI", 11, "bold"), fg="white", bg="#202020", padx=14, pady=6)
        label.pack(side="left")
        win.geometry("+-3000+-3000")
        win.deiconify()
        win.update_idletasks()
        hwnd = toplevel_hwnd(win)
        modify_ex_style(hwnd, add=WS_EX_NOACTIVATE | WS_EX_TOOLWINDOW | WS_EX_TRANSPARENT | WS_EX_LAYERED)
        _user32.ShowWindow(hwnd, 0)  # SW_HIDE
        self._overlay, self._overlay_label, self._overlay_stripe, self._overlay_hwnd = win, label, stripe, hwnd

    def _cancel_hide(self) -> None:
        if self._hide_job is not None:
            self.root.after_cancel(self._hide_job)
            self._hide_job = None

    def _overlay_show(self, text: str, color: str) -> None:
        self._ensure_overlay()
        self._cancel_hide()
        assert self._overlay and self._overlay_label and self._overlay_stripe
        self._overlay_label.configure(text=text)
        self._overlay_stripe.configure(bg=color)
        self._overlay.update_idletasks()
        w, h = self._overlay.winfo_reqwidth(), self._overlay.winfo_reqheight()
        left, _top, right, bottom = work_area(foreground_window())
        x = left + (right - left - w) // 2
        y = bottom - 80 - h
        _user32.SetWindowPos(
            self._overlay_hwnd, _HWND_TOPMOST, x, y, w, h, _SWP_NOACTIVATE | _SWP_SHOWWINDOW
        )

    def _overlay_hide(self) -> None:
        self._cancel_hide()
        if self._overlay is not None:
            _user32.ShowWindow(self._overlay_hwnd, 0)

    def _overlay_flash(self, text: str, color: str, seconds: float) -> None:
        self._overlay_show(text, color)
        self._hide_job = self.root.after(int(seconds * 1000), self._overlay_hide)

    def overlay_show(self, text: str, color: str = COLOR_INFO) -> None:
        self.call(self._overlay_show, text, color)

    def overlay_hide(self) -> None:
        self.call(self._overlay_hide)

    def overlay_flash(self, text: str, color: str = COLOR_INFO, seconds: float = 1.5) -> None:
        self.call(self._overlay_flash, text, color, seconds)
