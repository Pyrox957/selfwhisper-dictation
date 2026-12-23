"""Datenorte und Pfad-Helfer."""
from __future__ import annotations

import ctypes
import os
import subprocess
import sys
import threading
from pathlib import Path

APP_NAME = "SelfWhisper"
LINUX = sys.platform.startswith("linux")


def _mk(p: Path) -> Path:
    p.mkdir(parents=True, exist_ok=True)
    return p


def _xdg(var: str, default: str) -> Path:
    return Path(os.environ.get(var) or Path.home() / default)


def _appdata() -> Path:
    return Path(os.environ.get("APPDATA") or Path.home() / "AppData" / "Roaming")


def _localappdata() -> Path:
    return Path(os.environ.get("LOCALAPPDATA") or Path.home() / "AppData" / "Local")


def config_path() -> Path:
    if LINUX:
        return _mk(_xdg("XDG_CONFIG_HOME", ".config") / "selfwhisper") / "config.toml"
    return _mk(_appdata() / APP_NAME) / "config.toml"


def local_dir() -> Path:
    if LINUX:
        return _mk(_xdg("XDG_DATA_HOME", ".local/share") / "selfwhisper")
    return _mk(_localappdata() / APP_NAME)


def log_path() -> Path:
    return _mk(local_dir() / "logs") / "selfwhisper.log"


def runtime_dir() -> Path:
    return _mk(local_dir() / "runtime")


def claude_cwd() -> Path:
    return _mk(runtime_dir() / "claude-cwd")


def history_dir() -> Path:
    """Ordner des Diktat-Protokolls (wird erst beim ersten Eintrag angelegt)."""
    return local_dir() / "history"


def default_models_dir() -> Path:
    if LINUX:
        return local_dir() / "models"
    return Path(r"C:\ProgramData\SelfWhisper\models")


def default_meetings_dir() -> Path:
    return Path.home() / "Documents" / APP_NAME / "Meetings"


def default_vault() -> Path:
    return Path.home() / "Documents" / "Obsidian Vault"


def open_path(path: str | Path) -> None:
    """Datei/Ordner öffnen. Eigener STA-Thread, weil soundcard den Importthread zu MTA macht."""
    target = str(path)
    if LINUX:
        subprocess.Popen(["xdg-open", target], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        return

    def run() -> None:
        ole32 = ctypes.OleDLL("ole32")
        ole32.CoInitializeEx(None, 2)  # COINIT_APARTMENTTHREADED
        try:
            os.startfile(target)  # noqa: S606
        finally:
            ole32.CoUninitialize()

    t = threading.Thread(target=run, name="open-path", daemon=True)
    t.start()
