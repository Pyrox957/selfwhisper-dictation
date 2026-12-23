import pytest

from selfwhisper import paths
from selfwhisper.config import ConfigError, ConfigStore, load_config


def test_first_start_creates_file_with_defaults(tmp_path):
    p = tmp_path / "config.toml"
    cfg = load_config(p)
    assert p.exists()
    assert cfg.hotkeys.dictation == "ctrl+shift+space"
    assert cfg.stt.model == "parakeet-ultra-tdt-0.6b-v3"
    assert cfg.agent.vault == str(paths.default_vault())
    assert cfg.meeting.output_dir == str(paths.default_meetings_dir())
    assert [x.label for x in cfg.stt_presets][0].startswith("Parakeet")
    assert cfg.general.vocabulary[0] == "Claude"
    assert 'vault = "' in p.read_text(encoding="utf-8")


def test_set_keeps_comments(tmp_path):
    p = tmp_path / "config.toml"
    store = ConfigStore(p)
    cfg = store.set("hotkeys.dictation_mode", "toggle")
    assert cfg.hotkeys.dictation_mode == "toggle"
    text = p.read_text(encoding="utf-8")
    assert any(l.startswith('# Tasten mit "+" verbinden.') for l in text.splitlines())
    assert 'dictation_mode = "toggle"' in text


def test_invalid_mode(tmp_path):
    p = tmp_path / "config.toml"
    store = ConfigStore(p)
    with pytest.raises(ConfigError) as e:
        store.set("hotkeys.dictation_mode", "hold")
    assert e.value.key == "hotkeys.dictation_mode"
    # fehlerhafter Wert wurde nicht gespeichert
    assert 'dictation_mode = "push_to_talk"' in p.read_text(encoding="utf-8")


def test_duplicate_hotkeys(tmp_path):
    store = ConfigStore(tmp_path / "config.toml")
    with pytest.raises(ConfigError) as e:
        store.set("hotkeys.agent", "ctrl+shift+space")
    assert e.value.key == "hotkeys.agent"


def test_missing_keys_filled_and_unknown_ignored(tmp_path):
    p = tmp_path / "config.toml"
    p.write_text('[general]\nlanguage = "en"\nbogus = 1\n', encoding="utf-8")
    cfg = load_config(p)
    assert cfg.general.language == "en"
    assert cfg.dictation.model == "claude-haiku-5-5"
    assert cfg.agent.vault == str(paths.default_vault())


def test_tolerant_store_survives_broken_file(tmp_path):
    p = tmp_path / "config.toml"
    p.write_text("[general\n", encoding="utf-8")
    store = ConfigStore(p, tolerant=True)
    assert store.load_error is not None
    assert store.config.hotkeys.dictation == "ctrl+shift+space"
    with pytest.raises(ConfigError):
        store.set("agent.screenshot", False)
