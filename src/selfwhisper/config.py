"""Konfiguration (TOML, kommentarerhaltend über tomlkit)."""
from __future__ import annotations

import copy
import logging
import sys
import threading
import tomllib
from dataclasses import dataclass, field, fields
from pathlib import Path
from typing import Any

import tomlkit

from . import paths

log = logging.getLogger(__name__)

DEFAULT_CONFIG_TOML = r'''# SelfWhisper – Konfiguration. Änderungen wirken nach Tray › „Einstellungen neu laden“.
[general]
language = "de"        # Cohere und Whisper: "de", "en", … oder "auto". Parakeet erkennt die Sprache selbst.
autostart = true
# Namen und Fachbegriffe in der gewünschten Schreibweise; die Beispiele durch eigene ersetzen. Die Claude-Nachbearbeitung
# ersetzt klanglich ähnliche Wörter durch diese Schreibweise; Whisper bekommt sie als Hotwords. Parakeet und Cohere selbst
# kennen keine Wortliste.
vocabulary = [
    "Claude", "Obsidian", "Ollama", "OpenCode", "Qwen", "Perplexity", "WSL", "Omarchy", "Hyprland", "Worktree", "Subagents",
]

[audio]
mic = ""               # leer = Windows-Standardmikrofon, sonst Teil des Gerätenamens
speaker = ""           # leer = Standard-Ausgabegerät (Meeting-Systemaudio)

[hotkeys]
# Tasten mit "+" verbinden. Modifier: ctrl shift alt win (oder _l/_r-Varianten, alt_gr). Tasten: a–z 0–9 f1–f24 space enter tab esc
# backspace insert delete home end page_up page_down left right up down pause scroll_lock caps_lock print_screen menu vk:<Zahl>
dictation = "ctrl+shift+space"
dictation_mode = "push_to_talk"   # push_to_talk | toggle
agent = "ctrl+alt+space"
agent_mode = "push_to_talk"
meeting = "ctrl+alt+shift+m"      # immer an/aus, "" = kein Hotkey

[stt]
backend = "onnx-asr"              # onnx-asr | transcribe-cpp | faster-whisper
model = "parakeet-ultra-tdt-0.6b-v3"
quantization = "int8"             # onnx-asr: "int8" | "" (fp32, nur für nemo-parakeet-tdt-0.6b-v3); transcribe-cpp: "Q8_0"
compute_type = "int8"             # faster-whisper
device = "cpu"                    # faster-whisper: cpu | cuda
beam_size = 1                     # faster-whisper: 1 schnell, 5 genauer
models_dir = 'C:\ProgramData\SelfWhisper\models'

[[stt_presets]]
label = "Parakeet v3 (schnell)"
backend = "onnx-asr"
model = "nemo-parakeet-tdt-0.6b-v3"
quantization = "int8"
compute_type = "int8"

[[stt_presets]]
label = "Parakeet Ultra (genauer, ca. 2× langsamer)"
backend = "onnx-asr"
model = "parakeet-ultra-tdt-0.6b-v3"
quantization = "int8"
compute_type = "int8"

[[stt_presets]]
label = "Cohere Transcribe 2 (am genauesten, braucht Grafikkarte)"
backend = "transcribe-cpp"
model = "cohere-transcribe-2.0"
quantization = "Q8_0"
compute_type = "int8"

[[stt_presets]]
label = "Whisper large-v3-turbo (genauer, langsamer)"
backend = "faster-whisper"
model = "large-v3-turbo"
quantization = ""
compute_type = "int8"

[[stt_presets]]
label = "Whisper small (klein)"
backend = "faster-whisper"
model = "small"
quantization = ""
compute_type = "int8"

[claude]
path = ""                         # leer = "claude" aus PATH
models = ["claude-haiku-5-5", "claude-sonnet-5-5", "claude-opus-5-5"]

[dictation]
cleanup = true                    # false = Rohtext ohne LLM
model = "claude-haiku-5-5"
effort = "low"                    # "" = Flag weglassen
timeout_s = 20
history = false                   # true = jedes Diktat (Audio, Roh- und Endtext) lokal speichern, zur Fehleranalyse
history_keep = 100                # so viele letzte Diktate bleiben erhalten
streaming = true                  # fertige Satzabschnitte schon während der Aufnahme erkennen (kürzere Wartezeit)
style = "literal"                 # literal = wörtlich, nur Schreibweisen und Fachbegriffe korrigieren | smooth = bereinigt und geglättet (Füllwörter, Abbrüche, Wiederholungen raus)

[agent]
model = "claude-sonnet-5-5"
effort = "low"
vault = ""                        # beim ersten Start gesetzt
screenshot = true
timeout_s = 300

[meeting]
output_dir = ""                   # beim ersten Start gesetzt
summary = true
summary_model = "claude-sonnet-5-5"
summary_effort = "low"
vault_folder = "Inbox"            # Ordner im Vault, in dem die Notiz landet
template = "Templates/Meeting_Note.md"   # Notizvorlage im Vault; fehlt die Datei, gilt die eingebaute Vorlage
keep_audio = false
timeout_s = 300

[linux]
glow = "window"                   # Leuchtrand beim Diktieren: window = Fenster, in das eingefügt wird | screen = Bildschirmrand | off
glow_strength = 100               # Helligkeit des Leuchtrands in Prozent (20-100)
pause_media = true                # Musik und Videos während der Aufnahme anhalten und danach fortsetzen
sounds = true                     # kurzer Ton, sobald das Mikrofon wirklich aufnimmt, und beim Ende
'''
if sys.platform != "win32":  # leer = Standardordner der Plattform (paths.default_models_dir)
    DEFAULT_CONFIG_TOML = DEFAULT_CONFIG_TOML.replace(r"'C:\ProgramData\SelfWhisper\models'", '""')

MODES = ("push_to_talk", "toggle")
BACKENDS = ("onnx-asr", "transcribe-cpp", "faster-whisper")
EFFORTS = ("", "low", "medium", "high", "xhigh", "max")
STYLES = ("literal", "smooth")
GLOWS = ("window", "screen", "off")


class ConfigError(Exception):
    def __init__(self, key: str, message: str):
        super().__init__(f"{key}: {message}")
        self.key = key
        self.message = message


@dataclass
class GeneralCfg:
    language: str = "de"
    autostart: bool = True
    vocabulary: list[str] = field(default_factory=list)


@dataclass
class AudioCfg:
    mic: str = ""
    speaker: str = ""


@dataclass
class HotkeyCfg:
    dictation: str = ""
    dictation_mode: str = "push_to_talk"
    agent: str = ""
    agent_mode: str = "push_to_talk"
    meeting: str = ""


@dataclass
class SttCfg:
    backend: str = "onnx-asr"
    model: str = ""
    quantization: str = "int8"
    compute_type: str = "int8"
    device: str = "cpu"
    beam_size: int = 1
    models_dir: str = ""


@dataclass
class SttPreset:
    label: str = ""
    backend: str = ""
    model: str = ""
    quantization: str = ""
    compute_type: str = ""


@dataclass
class ClaudeCfg:
    path: str = ""
    models: list[str] = field(default_factory=list)


@dataclass
class DictationCfg:
    cleanup: bool = True
    model: str = ""
    effort: str = ""
    timeout_s: int = 20
    history: bool = False
    history_keep: int = 100
    streaming: bool = True
    style: str = "literal"


@dataclass
class AgentCfg:
    model: str = ""
    effort: str = ""
    vault: str = ""
    screenshot: bool = True
    timeout_s: int = 300


@dataclass
class MeetingCfg:
    output_dir: str = ""
    summary: bool = True
    summary_model: str = ""
    summary_effort: str = ""
    vault_folder: str = "Inbox"
    template: str = ""
    keep_audio: bool = False
    timeout_s: int = 300


@dataclass
class LinuxCfg:
    glow: str = "window"
    glow_strength: int = 100
    pause_media: bool = True
    sounds: bool = True


@dataclass
class Config:
    general: GeneralCfg
    audio: AudioCfg
    hotkeys: HotkeyCfg
    stt: SttCfg
    stt_presets: list[SttPreset]
    claude: ClaudeCfg
    dictation: DictationCfg
    agent: AgentCfg
    meeting: MeetingCfg
    linux: LinuxCfg


_SECTIONS: dict[str, type] = {
    "general": GeneralCfg,
    "audio": AudioCfg,
    "hotkeys": HotkeyCfg,
    "stt": SttCfg,
    "claude": ClaudeCfg,
    "dictation": DictationCfg,
    "agent": AgentCfg,
    "meeting": MeetingCfg,
    "linux": LinuxCfg,
}

_DEFAULTS: dict[str, Any] = tomllib.loads(DEFAULT_CONFIG_TOML)


def _type_ok(value: Any, default: Any) -> bool:
    if isinstance(default, bool):
        return isinstance(value, bool)
    if isinstance(default, int):
        return isinstance(value, int) and not isinstance(value, bool)
    if isinstance(default, list):
        return isinstance(value, list) and all(isinstance(v, str) for v in value)
    return isinstance(value, type(default))


def _build_section(name: str, cls: type, data: dict[str, Any], defaults: dict[str, Any]) -> Any:
    known = {f.name for f in fields(cls)}
    for k in data:
        if k not in known:
            log.warning("config: unbekannter Schlüssel %s.%s ignoriert", name, k)
    kwargs: dict[str, Any] = {}
    for f in fields(cls):
        default = defaults[f.name]
        value = data.get(f.name, default)
        if not _type_ok(value, default):
            raise ConfigError(f"{name}.{f.name}", f"erwartet {type(default).__name__}, gefunden {value!r}")
        kwargs[f.name] = copy.copy(value)
    return cls(**kwargs)


def _validate(cfg: Config) -> None:
    from .hotkeys import parse_hotkey

    for key, val in (("hotkeys.dictation_mode", cfg.hotkeys.dictation_mode),
                     ("hotkeys.agent_mode", cfg.hotkeys.agent_mode)):
        if val not in MODES:
            raise ConfigError(key, f"'{val}' ungültig (erlaubt: {', '.join(MODES)})")
    backends = [("stt.backend", cfg.stt.backend)] + [
        (f"stt_presets[{i}].backend", p.backend) for i, p in enumerate(cfg.stt_presets)
    ]
    for key, val in backends:
        if val not in BACKENDS:
            raise ConfigError(key, f"'{val}' ungültig (erlaubt: {', '.join(BACKENDS)})")
    for key, val in (("dictation.effort", cfg.dictation.effort),
                     ("agent.effort", cfg.agent.effort),
                     ("meeting.summary_effort", cfg.meeting.summary_effort)):
        if val not in EFFORTS:
            raise ConfigError(key, f"'{val}' ungültig (erlaubt: {', '.join(repr(e) for e in EFFORTS)})")
    if cfg.dictation.style not in STYLES:
        raise ConfigError("dictation.style", f"'{cfg.dictation.style}' ungültig (erlaubt: {', '.join(STYLES)})")
    if cfg.linux.glow not in GLOWS:
        raise ConfigError("linux.glow", f"'{cfg.linux.glow}' ungültig (erlaubt: {', '.join(GLOWS)})")
    if not 20 <= cfg.linux.glow_strength <= 100:
        raise ConfigError("linux.glow_strength", "muss zwischen 20 und 100 liegen")
    seen: dict[tuple, str] = {}
    for name in ("dictation", "agent", "meeting"):
        try:
            spec = parse_hotkey(name, getattr(cfg.hotkeys, name))
        except ValueError as e:
            raise ConfigError(f"hotkeys.{name}", str(e)) from e
        if spec is None:
            continue
        ident = (spec.groups, spec.trigger)
        if ident in seen:
            raise ConfigError(f"hotkeys.{name}", f"gleicher Hotkey wie '{seen[ident]}'")
        seen[ident] = name


def parse_config(data: dict[str, Any]) -> Config:
    """Plain-dict (aus TOML) → validierte Config. Fehlende Schlüssel kommen aus der Vorlage."""
    for k in data:
        if k not in _SECTIONS and k != "stt_presets":
            log.warning("config: unbekannte Sektion %s ignoriert", k)
    sections: dict[str, Any] = {}
    for name, cls in _SECTIONS.items():
        raw = data.get(name, {})
        if not isinstance(raw, dict):
            raise ConfigError(name, "Sektion erwartet")
        sections[name] = _build_section(name, cls, raw, _DEFAULTS[name])
    raw_presets = data.get("stt_presets", _DEFAULTS["stt_presets"])
    if not isinstance(raw_presets, list):
        raise ConfigError("stt_presets", "Liste von Tabellen erwartet")
    presets = []
    for i, p in enumerate(raw_presets):
        if not isinstance(p, dict):
            raise ConfigError(f"stt_presets[{i}]", "Tabelle erwartet")
        base = {"label": "", "backend": "", "model": "", "quantization": "", "compute_type": "int8"}
        presets.append(_build_section(f"stt_presets[{i}]", SttPreset, p, base))
    cfg = Config(stt_presets=presets, **sections)
    if not cfg.agent.vault:
        cfg.agent.vault = str(paths.default_vault())
    if not cfg.meeting.output_dir:
        cfg.meeting.output_dir = str(paths.default_meetings_dir())
    _validate(cfg)
    return cfg


def _parse_text(text: str) -> tomlkit.TOMLDocument:
    try:
        return tomlkit.parse(text)
    except tomlkit.exceptions.TOMLKitError as e:
        raise ConfigError("config.toml", f"TOML-Syntaxfehler: {e}") from e


def _load_doc(path: Path) -> tomlkit.TOMLDocument:
    if path.exists():
        return _parse_text(path.read_text(encoding="utf-8"))
    doc = tomlkit.parse(DEFAULT_CONFIG_TOML)
    doc["agent"]["vault"] = str(paths.default_vault())  # type: ignore[index]
    doc["meeting"]["output_dir"] = str(paths.default_meetings_dir())  # type: ignore[index]
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(tomlkit.dumps(doc), encoding="utf-8")
    return doc


def load_config(path: Path | None = None) -> Config:
    path = path or paths.config_path()
    return parse_config(_load_doc(path).unwrap())


class ConfigStore:
    """Hält Dokument + Config. tolerant=True: bei fehlerhafter Datei mit Defaults starten (`load_error` gesetzt)."""

    def __init__(self, path: Path | None = None, tolerant: bool = False):
        self.path = path or paths.config_path()
        self.lock = threading.Lock()
        self.load_error: ConfigError | None = None
        try:
            self.doc = _load_doc(self.path)
            self.config = parse_config(self.doc.unwrap())
        except ConfigError as e:
            if not tolerant:
                raise
            self.load_error = e
            self.doc = tomlkit.parse(DEFAULT_CONFIG_TOML)
            self.config = parse_config({})

    def _commit(self, doc: tomlkit.TOMLDocument) -> Config:
        cfg = parse_config(doc.unwrap())
        self.path.write_text(tomlkit.dumps(doc), encoding="utf-8")
        self.doc = doc
        self.config = cfg
        return cfg

    @staticmethod
    def _assign(doc: tomlkit.TOMLDocument, dotted_key: str, value: object) -> None:
        section, _, key = dotted_key.partition(".")
        if not key or section not in _SECTIONS:
            raise ConfigError(dotted_key, "unbekannter Schlüssel")
        if section not in doc:
            doc[section] = tomlkit.table()
        doc[section][key] = value  # type: ignore[index]

    def set(self, dotted_key: str, value: object) -> Config:
        return self.set_many({dotted_key: value})

    def set_many(self, values: dict[str, object]) -> Config:
        with self.lock:
            if self.load_error is not None:
                raise ConfigError("config.toml", "Datei fehlerhaft – erst korrigieren und neu laden")
            doc = tomlkit.parse(tomlkit.dumps(self.doc))
            for k, v in values.items():
                self._assign(doc, k, v)
            return self._commit(doc)

    def reload(self) -> Config:
        with self.lock:
            doc = _parse_text(self.path.read_text(encoding="utf-8"))
            cfg = parse_config(doc.unwrap())
            self.doc = doc
            self.config = cfg
            self.load_error = None
            return cfg
