"""Single-Instance über benannten Mutex."""
from __future__ import annotations

import ctypes

_ERROR_ALREADY_EXISTS = 183
_handle = None


def acquire(name: str = "Local\\SelfWhisper.SingleInstance") -> bool:
    global _handle
    k32 = ctypes.WinDLL("kernel32", use_last_error=True)
    k32.CreateMutexW.restype = ctypes.c_void_p
    k32.CreateMutexW.argtypes = [ctypes.c_void_p, ctypes.c_int, ctypes.c_wchar_p]
    handle = k32.CreateMutexW(None, False, name)
    if ctypes.get_last_error() == _ERROR_ALREADY_EXISTS:
        return False
    _handle = handle
    return True
