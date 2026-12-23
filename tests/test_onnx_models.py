from pathlib import Path

import pytest

from selfwhisper import onnx_models


@pytest.fixture
def hub(monkeypatch):
    """Simulierter Hub: schreibt Dateien nach local_dir/<Repo-Pfad>; optional bricht der n-te Abruf ab."""
    calls: list[tuple[str, str]] = []
    state = {"fail_at": None}

    def fake(repo, src, local_dir):
        if state["fail_at"] is not None and len(calls) == state["fail_at"]:
            raise OSError("Netzwerk weg")
        calls.append((repo, src))
        p = Path(local_dir) / src
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_bytes(b"x")
        return str(p)

    monkeypatch.setattr("huggingface_hub.hf_hub_download", fake)
    return calls, state


def _touch(folder: Path, *names: str) -> None:
    folder.mkdir(parents=True, exist_ok=True)
    for n in names:
        (folder / n).write_bytes(b"x")


def test_switching_to_fp32_downloads_only_missing_files(tmp_path, hub):
    calls, _ = hub
    target = tmp_path / "m"
    _touch(target, "config.json", "vocab.txt", "encoder-model.int8.onnx", "decoder_joint-model.int8.onnx")

    onnx_models.ensure_files("nemo-parakeet-tdt-0.6b-v3", "", target)

    assert sorted(src for _, src in calls) == sorted(
        ["encoder-model.onnx", "encoder-model.onnx.data", "decoder_joint-model.onnx"]
    )
    assert (target / "encoder-model.onnx.data").is_file()
    assert (target / "encoder-model.int8.onnx").is_file()  # vorhandenes int8 bleibt erhalten
    assert not (target / ".download").exists()


def test_subfolder_layout_is_flattened(tmp_path, hub):
    calls, _ = hub
    onnx_models.ensure_files("parakeet-ultra-tdt-0.6b-v3", "int8", tmp_path)

    # onnx-asr sucht per Glob im Ordner selbst, nicht in int8/
    assert (tmp_path / "encoder-model.int8.onnx").is_file()
    assert (tmp_path / "decoder_joint-model.int8.onnx").is_file()
    assert not (tmp_path / "int8").exists()
    assert {repo for repo, _ in calls} == {"Olicorne/parakeet-tdt-0.6b-v3-ultra-onnx"}


def test_complete_directory_needs_no_network(tmp_path, hub):
    calls, _ = hub
    _touch(tmp_path, "config.json", "vocab.txt", "encoder-model.int8.onnx", "decoder_joint-model.int8.onnx")
    onnx_models.ensure_files("nemo-parakeet-tdt-0.6b-v3", "int8", tmp_path)
    assert calls == []


def test_unavailable_quantization_is_an_error(tmp_path, hub):
    with pytest.raises(ValueError, match="quantization"):
        onnx_models.ensure_files("parakeet-ultra-tdt-0.6b-v3", "", tmp_path)


def test_interrupted_download_leaves_no_partial_final_file(tmp_path, hub):
    calls, state = hub
    state["fail_at"] = 2  # config.json und vocab.txt kommen an, dann bricht der Encoder-Abruf ab
    with pytest.raises(OSError):
        onnx_models.ensure_files("nemo-parakeet-tdt-0.6b-v3", "int8", tmp_path)

    assert (tmp_path / "config.json").is_file()
    assert not (tmp_path / "encoder-model.int8.onnx").exists()
    assert not (tmp_path / ".download").exists()

    # Neuer Versuch holt nur noch das Fehlende
    state["fail_at"] = None
    calls.clear()
    onnx_models.ensure_files("nemo-parakeet-tdt-0.6b-v3", "int8", tmp_path)
    assert sorted(src for _, src in calls) == ["decoder_joint-model.int8.onnx", "encoder-model.int8.onnx"]
