"""Zwischenablage, Fenster-Fokus und Einfügen per Strg+V (nur pywin32, kein OLE)."""
from __future__ import annotations

import ctypes
import logging
import struct
import time

import win32api
import win32clipboard
import win32con
import win32gui

log = logging.getLogger(__name__)

_user32 = ctypes.windll.user32
_MODIFIER_VKS = (0x10, 0x11, 0x12, 0x5B, 0x5C)  # Shift, Ctrl, Alt, LWin, RWin
_VK_V = 0x56


def foreground_window() -> int:
    return int(_user32.GetForegroundWindow() or 0)


def window_title(hwnd: int) -> str:
    try:
        return win32gui.GetWindowText(hwnd)
    except Exception:
        return ""


def focus_window(hwnd: int) -> bool:
    """Fenster in den Vordergrund holen (klappt, solange unser Prozess gerade Vordergrund hat)."""
    if not hwnd or not win32gui.IsWindow(hwnd):
        return False
    try:
        win32gui.SetForegroundWindow(hwnd)
        return True
    except Exception:
        pass
    try:
        win32gui.ShowWindow(hwnd, win32con.SW_RESTORE)
        win32gui.SetForegroundWindow(hwnd)
        return True
    except Exception:
        log.warning("SetForegroundWindow(%s) fehlgeschlagen", hwnd)
        return False


def wait_modifiers_released(timeout_s: float = 2.0) -> None:
    deadline = time.monotonic() + timeout_s
    while time.monotonic() < deadline:
        if not any(win32api.GetAsyncKeyState(vk) & 0x8000 for vk in _MODIFIER_VKS):
            return
        time.sleep(0.01)
    log.warning("Modifier nach %.1f s noch gedrückt – füge trotzdem ein", timeout_s)


def _open_clipboard() -> None:
    last: Exception | None = None
    for _ in range(10):
        try:
            win32clipboard.OpenClipboard()
            return
        except Exception as e:  # ein anderer Prozess hält die Zwischenablage
            last = e
            time.sleep(0.02)
    raise RuntimeError(f"Zwischenablage nicht verfügbar: {last}")


def set_clipboard_text(text: str) -> None:
    _open_clipboard()
    try:
        win32clipboard.EmptyClipboard()
        win32clipboard.SetClipboardData(win32con.CF_UNICODETEXT, text)
    finally:
        win32clipboard.CloseClipboard()


def _exclude_from_history() -> None:
    zero = struct.pack("<I", 0)
    for name in ("CanIncludeInClipboardHistory", "CanUploadToCloudClipboard"):
        win32clipboard.SetClipboardData(win32clipboard.RegisterClipboardFormat(name), zero)


def paste_text(text: str, restore_delay_s: float = 0.3) -> None:
    """Text per Zwischenablage + Strg+V ins aktive Fenster; vorherigen Text danach wiederherstellen."""
    from pynput.keyboard import Controller, Key, KeyCode

    previous: str | None = None
    _open_clipboard()
    try:
        if win32clipboard.IsClipboardFormatAvailable(win32con.CF_UNICODETEXT):
            previous = win32clipboard.GetClipboardData(win32con.CF_UNICODETEXT)
        win32clipboard.EmptyClipboard()
        win32clipboard.SetClipboardData(win32con.CF_UNICODETEXT, text)
        _exclude_from_history()
    finally:
        win32clipboard.CloseClipboard()

    wait_modifiers_released()
    kb = Controller()
    kb.press(Key.ctrl)
    try:
        kb.press(KeyCode.from_vk(_VK_V))
        kb.release(KeyCode.from_vk(_VK_V))
    finally:
        kb.release(Key.ctrl)
    time.sleep(restore_delay_s)

    if previous is not None:
        try:
            set_clipboard_text(previous)
        except Exception:
            log.exception("Zwischenablage konnte nicht wiederhergestellt werden")
