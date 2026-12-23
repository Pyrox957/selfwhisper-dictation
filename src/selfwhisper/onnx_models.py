"""Katalog der Spracherkennungsmodelle (ONNX und GGUF): welche Dateien aus welchem Hub-Repo, flach in einem Ordner.

onnx-asr schaltet auf „offline“, sobald der Zielordner existiert, und lädt fehlende Dateien dann nicht nach
(z. B. fp32-Gewichte neben vorhandenem int8). Darum lädt `ensure_files` fehlende Dateien selbst und legt
sie unter dem Namen ab, den onnx-asr per Glob sucht (`encoder-model.int8.onnx`, `encoder-model.onnx`, …).
"""
from __future__ import annotations

import logging
import os
import shutil
from dataclasses import dataclass
from pathlib import Path

log = logging.getLogger(__name__)

# (Pfad im Repo, Dateiname im Zielordner)
_Entry = tuple[str, str]


@dataclass(frozen=True)
class OnnxModel:
    repo: str
    files: dict[str, tuple[_Entry, ...]]  # Quantisierung ("int8" | "" = fp32 | GGUF-Name wie "Q8_0") -> Dateien
    pad_edges: bool = False  # 0,4 s Stille vor/hinter jede Aufnahme (siehe stt.pad_edges)


def _same(*names: str) -> tuple[_Entry, ...]:
    return tuple((n, n) for n in names)


CATALOG: dict[str, OnnxModel] = {
    # NVIDIA Parakeet TDT 0.6B v3, Export von istupakov. Gemessen auf deutschen FLEURS-Clips (Wortfehler):
    # int8 6,4 % gegen fp32 5,3 %; ohne Rand vor/hinter der Sprache sogar 12,0 % statt 6,0 % – darum pad_edges.
    "nemo-parakeet-tdt-0.6b-v3": OnnxModel(
        repo="istupakov/parakeet-tdt-0.6b-v3-onnx",
        files={
            "int8": _same("config.json", "vocab.txt", "encoder-model.int8.onnx", "decoder_joint-model.int8.onnx"),
            "": _same(
                "config.json", "vocab.txt", "encoder-model.onnx", "encoder-model.onnx.data", "decoder_joint-model.onnx"
            ),
        },
        pad_edges=True,
    ),
    # moondream/parakeet-ultra (nachtrainiertes Parakeet v3), ONNX-Export von Olicorne mit MatMulNBits-int8:
    # 4,7 % Wortfehler (gegen 6,4 %), unempfindlich für enge Aufnahmen (4,6 % ohne, 4,8 % mit Polster), dafür
    # etwa doppelt so lange Rechenzeit wie der istupakov-int8.
    "parakeet-ultra-tdt-0.6b-v3": OnnxModel(
        repo="Olicorne/parakeet-tdt-0.6b-v3-ultra-onnx",
        files={
            "int8": (
                ("config.json", "config.json"),
                ("vocab.txt", "vocab.txt"),
                ("int8/encoder-model.int8.onnx", "encoder-model.int8.onnx"),
                ("int8/decoder_joint-model.int8.onnx", "decoder_joint-model.int8.onnx"),
            ),
        },
    ),
    # Cohere Transcribe 2 (2,1 Mrd. Parameter) für transcribe.cpp: auf 80 deutschen FLEURS-Clips 3,0 % Wortfehler gegen
    # 4,8 % mit Parakeet Ultra, mit Bluetooth-Klang und Rauschen 2,8 gegen 5,4 %. Braucht eine Grafikkarte, um schnell zu sein.
    "cohere-transcribe-2.0": OnnxModel(
        repo="handy-computer/cohere-transcribe-2.0-gguf",
        files={"Q8_0": _same("cohere-transcribe-2.0-Q8_0.gguf")},
    ),
}


def ensure_files(model: str, quantization: str, target: Path) -> None:
    """Fehlende Modelldateien herunterladen. Fertige Dateien erscheinen erst unter ihrem Endnamen."""
    spec = CATALOG[model]
    if quantization not in spec.files:
        have = ", ".join(repr(q) for q in spec.files)
        raise ValueError(f"Modell '{model}' gibt es nicht mit quantization={quantization!r} (verfügbar: {have})")
    missing = [(src, dst) for src, dst in spec.files[quantization] if not (target / dst).is_file()]
    if not missing:
        return
    from huggingface_hub import hf_hub_download

    target.mkdir(parents=True, exist_ok=True)
    tmp = target / ".download"
    try:
        for src, dst in missing:
            log.info("Lade %s/%s …", spec.repo, src)
            done = hf_hub_download(spec.repo, src, local_dir=str(tmp))
            os.replace(done, target / dst)
    finally:
        shutil.rmtree(tmp, ignore_errors=True)
