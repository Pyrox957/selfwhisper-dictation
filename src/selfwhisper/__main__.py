"""Einstiegspunkt: pythonw -m selfwhisper"""
from __future__ import annotations

import ctypes
import logging
import logging.handlers
import os
import sys
import threading
import warnings


def _setup_logging() -> None:
    from . import paths

    fmt = logging.Formatter("%(asctime)s %(levelname)s %(threadName)s %(name)s: %(message)s")
    root = logging.getLogger()
    root.setLevel(logging.INFO)
    fh = logging.handlers.RotatingFileHandler(
        paths.log_path(), maxBytes=1_000_000, backupCount=3, encoding="utf-8"
    )
    fh.setFormatter(fmt)
    root.addHandler(fh)
    if sys.__stdout__ is not None and sys.__stdout__.isatty():
        sh = logging.StreamHandler(sys.__stdout__)
        sh.setFormatter(fmt)
        root.addHandler(sh)
    logging.getLogger("selfwhisper").setLevel(logging.DEBUG)

    log = logging.getLogger("selfwhisper")

    def _hook(exc_type, exc, tb):
        log.critical("Unbehandelte Exception", exc_info=(exc_type, exc, tb))

    def _thread_hook(args):
        log.critical("Unbehandelte Exception in Thread %s", args.thread.name if args.thread else "?",
                     exc_info=(args.exc_type, args.exc_value, args.exc_traceback))

    sys.excepthook = _hook
    threading.excepthook = _thread_hook


def main() -> None:
    if sys.stdout is None:
        sys.stdout = open(os.devnull, "w")
    if sys.stderr is None:
        sys.stderr = open(os.devnull, "w")
    os.environ.setdefault("HF_HUB_DISABLE_SYMLINKS_WARNING", "1")
    os.environ.setdefault("HF_HUB_DISABLE_PROGRESS_BARS", "1")
    try:
        ctypes.windll.shcore.SetProcessDpiAwareness(1)
    except Exception:
        pass
    _setup_logging()
    warnings.filterwarnings("ignore", message="data discontinuity in recording")
    log = logging.getLogger("selfwhisper")

    from . import single_instance

    if not single_instance.acquire():
        log.info("already running")
        return

    code = 0
    try:
        from .config import ConfigStore
        from .app import App

        store = ConfigStore(tolerant=True)
        if store.load_error is not None:
            log.error("config.toml fehlerhaft: %s", store.load_error)
        App(store).run()
    except BaseException:
        log.critical("SelfWhisper abgebrochen", exc_info=True)
        code = 1
    log.info("SelfWhisper beendet")
    logging.shutdown()
    # pystray startet seinen Thread nicht-daemonisch: bliebe er hängen, würde der Prozess ohne Tray-Icon
    # weiterleben und den Single-Instance-Mutex halten. Alles Eigene ist hier schon aufgeräumt.
    os._exit(code)


if __name__ == "__main__":
    main()
