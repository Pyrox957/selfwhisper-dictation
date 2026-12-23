# SelfWhisper

Hold a key, speak, let go. The text appears in the window you are working in. Your voice never leaves your computer: speech recognition runs locally.

![Dictating into a message window. The glow around the window turns grey, violet and orange, then the text appears.](docs/demo.webp)

The glow shows where the text will land and what is happening: grey while the microphone starts, violet while it records, orange while it recognizes, green once the text is in.

SelfWhisper runs on [Omarchy](https://github.com/omacom/omarchy) (Arch Linux with Hyprland) and on Windows. It is built for German dictation and its interface is in German, but it also recognizes English and other European languages.

## Features

- **Local speech recognition.** Works on the CPU alone. With a graphics card you can switch to a larger, more accurate model.
- **Recognizes while you speak.** Long dictations are processed in sections during the recording, so after letting go you only wait for the last one.
- **Optional cleanup with a safety check.** Claude corrects spelling and technical terms from your own word list. If its answer changes more than 5 letters plus 3 % of the text, SelfWhisper discards it and pastes the original transcript. A second style also removes filler words and false starts.
- **Ready for Bluetooth headsets.** They need a second or two to switch to call mode. The glow turns violet only when the microphone really delivers sound, so your first words are not lost.
- **Pauses music and videos** while you dictate and resumes them afterwards (Omarchy).
- **Voice agent and meeting notes** (Windows). Speak a task and Claude works on it in your Obsidian vault, or record a meeting and get a transcript with a summary. The agent can change notes in the vault without asking first.

## Accuracy

Word error rate on 80 German clips (17 minutes) from the [FLEURS](https://huggingface.co/datasets/google/fleurs) development set. "Headset" means the same clips with added noise, sent through the Bluetooth speech codec mSBC.

| Model | Runs on | Clean | Headset | Time for 10 s of speech |
|---|---|---|---|---|
| Parakeet Ultra (default) | CPU | 4.8 % | 5.4 % | 2.6 s |
| Whisper large-v3 | Graphics card | 3.9 % | 4.6 % | 0.8 s |
| **Cohere Transcribe 2** | Graphics card | **3.0 %** | **2.8 %** | **0.3 s** |

Measured on an Intel i7-4790 and a Radeon RX 5700 XT (Vulkan). The clips are read aloud; free speech with names and jargon is harder.

Three findings that shaped the code:

- **Do not cut at every pause.** Cohere Transcribe 2 needs context for punctuation and capitalization. Cutting longer recordings at every pause raised the error rate, punctuation and capitalization included, from 9.1 % to 15.8 %. Each model therefore brings its own cutting rule.
- **Silence at the edges matters.** The compressed (int8) version of Parakeet v3 made twice as many mistakes on tightly cut recordings: 12.0 % instead of 6.0 %. Adding 0.4 s of silence on both sides fixed it.
- **Quiet microphones break pause detection.** Quiet speech was taken for a pause, so sentences were cut in half. Pause detection now hears every recording at a normal level.

The full measurements are in [docs/technik.md](docs/technik.md) (German).

## What leaves your computer

| Data | Where it goes |
|---|---|
| Your voice | Stays on your computer |
| Recognized text | With cleanup on, which is the default, it goes to Anthropic through Claude Code. With cleanup off, it stays on your computer. |
| Voice agent (Windows) | Your task, the window title, a screenshot and the vault files Claude reads go to Anthropic. The screenshot can be turned off. Claude can also search the web. |
| Meeting notes (Windows) | The transcript goes to Anthropic for the summary, which can be turned off. |

To turn cleanup off, open the settings and switch off "Nachbearbeitung" on the "Diktat" page, or set `cleanup = false` under `[dictation]` in `config.toml`. Dictations are not saved unless you turn on the history.

## Install on Omarchy

You need Omarchy 4 with its Lua configuration (tested with 4.6.2) and a few packages:

```bash
sudo pacman -S --needed uv python-gobject python-cairo libadwaita gtk4-layer-shell
git clone https://github.com/Pyrox957/selfwhisper-dictation.git
cd selfwhisper-dictation
./setup.sh
```

SelfWhisper runs from this folder, so keep it. The setup adds a background service that starts when you log in, and one line in `~/.config/hypr/bindings.lua` for the shortcut (it makes a backup first). The first start downloads the speech model (about 670 MB).

Hold `Ctrl+Shift+Space` and speak, or tap it once to start and once more to stop. Run `selfwhisper` to open the settings:

![Settings window with the latest dictations](docs/settings.png)

- **Cleanup** needs [Claude Code](https://claude.com/product/claude-code), installed and signed in. Without it, turn cleanup off as described above. Otherwise every dictation ends with an error message, although the text is still pasted.
- **Graphics card:** choose "Cohere Transcribe 2" on the "Spracherkennung" page. It downloads 2.4 GB and uses a little over 2 GB of graphics memory. Tested on AMD only.
- **Omarchy's own dictation key:** run `omarchy-dictation-use selfwhisper && hyprctl reload`.

## Install on Windows

You need git, [uv](https://docs.astral.sh/uv/) and [Claude Code](https://claude.com/product/claude-code).

```bat
git clone https://github.com/Pyrox957/selfwhisper-dictation.git
cd selfwhisper-dictation
setup.cmd
.venv\Scripts\pythonw.exe -m selfwhisper
```

All settings are in the tray menu. From then on SelfWhisper starts together with Windows; you can turn that off there too.

| Function | Shortcut |
|---|---|
| Dictation | hold `Ctrl+Shift+Space` |
| Voice agent | hold `Ctrl+Alt+Space` |
| Meeting notes, on and off | `Ctrl+Alt+Shift+M` |

Ask everyone for consent before you record a meeting. In Germany, recording people secretly is a criminal offence (§ 201 StGB).

## How it works

```mermaid
flowchart LR
  mic[Microphone] --> cut[Cut into sections]
  cut --> stt[Local speech model]
  stt --> claude[Claude corrects spelling]
  claude --> check{Changed too much?}
  check -->|no| paste[Paste into focused window]
  check -->|yes| raw[Use the original text]
  raw --> paste
```

| Part | File |
|---|---|
| Speech models and their cutting rules | `src/selfwhisper/stt.py` |
| Recognition during the recording | `src/selfwhisper/live.py` |
| Cleanup and the check against rewriting | `src/selfwhisper/dictation.py`, `prompts.py` |
| Omarchy: service, glow, settings window | `src/selfwhisper/linux/` |
| Windows: tray app, voice agent, meeting notes | `src/selfwhisper/app.py`, `agent.py`, `meeting.py` |

Run the tests with `uv run pytest -q`. Code comments are in German.

## Limits

- On Linux it needs Omarchy. Plain Hyprland is not enough, because pasting and the shortcut use Omarchy's helpers.
- The voice agent and meeting notes exist only on Windows.
- Cohere Transcribe 2 is too slow without a graphics card: 10 seconds of speech took 35 seconds on the i7-4790.

## License

[MIT](LICENSE). The speech models are downloaded separately and have their own licenses: Parakeet CC BY 4.0, Cohere Transcribe 2 Apache 2.0, Whisper MIT.
