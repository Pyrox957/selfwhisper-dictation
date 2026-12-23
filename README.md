<div align="center">

<img src="packaging/selfwhisper.svg" width="88" alt="SelfWhisper logo">

# SelfWhisper

**Press a key, speak, and your words are written.**

Free, private dictation for your computer. Your voice never leaves it.

[Get started](#get-started) · [Accuracy](#accuracy) · [Privacy](#privacy) · [Questions](#questions)

<img src="docs/demo.webp" alt="Dictating a message: the window glows while SelfWhisper listens, then the finished text appears.">

<sub>The window glows while SelfWhisper listens (Linux). On Windows, a small label at the bottom of the screen shows it instead.</sub>

</div>

## Write by talking

Emails, chats, notes, documents, AI prompts: SelfWhisper works almost anywhere you can type.

1. **Hold `Ctrl+Shift+Space`.**
2. **Speak** as you normally would.
3. **Let go.** The text appears at your cursor, with punctuation and capital letters.

There is no extra window and nothing to copy. If you would rather not hold the key, switch to one press to start and one to stop.

## Why SelfWhisper

- **Private.** Your voice is turned into text on your own computer. No recording is ever uploaded. Only the finished text goes to Claude for cleanup, and you can turn that off.
- **Accurate.** In a test with German recordings, 97 of 100 words were right with a graphics card and 95 without one.
- **Fast.** It starts working while you are still speaking. With a graphics card, recognition is done about half a second after you let go. Without one, it usually takes one to three seconds.
- **True to your words.** Optional cleanup with Claude fixes spelling, names and technical terms from your own word list in about a second. If it changes too much, SelfWhisper keeps what you said.
- **Free.** Open source, no subscription, no word limit.

**Even more on Windows:** give Claude a task by voice and it works with your Obsidian notes, or record a meeting and get a transcript with a summary.

## Accuracy

Wrong words per 100 spoken words, lower is better:

| Your computer | Clean recording | Noisy headset | Time for 10 s of speech |
|---|---|---|---|
| **With a graphics card** (Cohere Transcribe 2) | **3.0** | **2.8** | **0.3 s** |
| **Without one** (Parakeet Ultra, the default) | 4.8 | 5.4 | 2.6 s |
| For comparison: Whisper large-v3 with a graphics card | 3.9 | 4.6 | 0.8 s |

Measured with 80 German recordings (17 minutes) from the public [FLEURS](https://huggingface.co/datasets/google/fleurs) collection, on a PC with an Intel i7-4790 from 2014 and a Radeon RX 5700 XT. For the headset column, noise and Bluetooth compression were added. The sentences are read aloud; free speech with many names is harder. All measurements are in [docs/technik.md](docs/technik.md) (German).

## Privacy

| Your data | Where it goes |
|---|---|
| Your voice | Stays on your computer. |
| The recognized text | Goes to Anthropic while cleanup with Claude is on, which is the default. With cleanup off, it stays on your computer. |
| Voice tasks (Windows) | Your task, the window title, a screenshot and the notes Claude reads go to Anthropic. The screenshot can be turned off. Claude can also search the web and change your notes without asking first. |
| Meeting notes (Windows) | The transcript goes to Anthropic for the summary, which can be turned off. |

Dictations are not saved unless you turn on the history. With cleanup off, dictation even works without internet once the speech model is downloaded.

## Get started

The menus are in German for now, so the names below are too.

### Windows

1. Install Git and uv, then open a new terminal:

   ```powershell
   winget install --id Git.Git -e
   winget install --id astral-sh.uv -e
   ```

2. Download and start SelfWhisper:

   ```powershell
   git clone https://github.com/Pyrox957/selfwhisper-dictation.git
   cd selfwhisper-dictation
   .\setup.cmd
   .venv\Scripts\pythonw.exe -m selfwhisper
   ```

3. Wait for the speech model to download (about 670 MB, only the first time). Then hold `Ctrl+Shift+Space` and speak.

Right-click the tray icon to change settings. SelfWhisper starts together with Windows from then on; "Mit Windows starten" turns that off.

| More shortcuts | |
|---|---|
| Voice task for Claude | hold `Ctrl+Alt+Space` |
| Meeting recording, on and off | `Ctrl+Alt+Shift+M` |

Ask everyone for consent before you record a meeting. In Germany, recording people secretly is a criminal offence (§ 201 StGB).

### Linux

The Linux version currently needs [Omarchy](https://github.com/omacom/omarchy) 4.

```bash
sudo pacman -S --needed uv python-gobject python-cairo libadwaita gtk4-layer-shell
git clone https://github.com/Pyrox957/selfwhisper-dictation.git
cd selfwhisper-dictation
./setup.sh
```

The setup adds a background service that starts when you log in, and one line in `~/.config/hypr/bindings.lua` for the shortcut (it makes a backup first). The first start downloads the speech model (about 670 MB). Then hold `Ctrl+Shift+Space` and speak.

Run `selfwhisper` to open the settings:

![Settings window with the latest dictations](docs/settings.png)

### Make it yours

| You want to | Windows (tray menu) | Linux (settings window) |
|---|---|---|
| Use your graphics card | "Sprachmodell", then "Cohere Transcribe 2" | "Spracherkennung", then "Cohere Transcribe 2" |
| Turn cleanup off | "Diktat-Nachbearbeitung", then "Aus" | "Diktat", then "Nachbearbeitung" |
| Press once instead of holding | "Diktat-Modus", then "Umschalten" | "Diktat", then "Verhalten" |
| Add names and terms | "Einstellungen öffnen", then edit `vocabulary` | "Wortliste" |

- **Cleanup** is on by default and needs [Claude Code](https://claude.com/product/claude-code), installed and signed in. If you do not use it, turn cleanup off. Otherwise you see an error message after every dictation, although your text still arrives.
- **The graphics card model** is a 2.4 GB download and uses a little over 2 GB of graphics memory. It has been tested with an AMD card on Linux.
- **Keep the folder.** SelfWhisper runs from it.

## Questions

**Do I need a graphics card?** No. SelfWhisper also runs on processors that are more than ten years old. A graphics card makes it faster and more accurate.

**Which languages does it understand?** It is made for German first. The default model also recognizes English, French, Spanish and 21 other European languages by itself.

**How long can I speak?** Up to 10 minutes per dictation.

**Does it cost anything?** No. Only the optional Claude features use your own Claude account.

**Does it run on my Linux?** Only on Omarchy so far, because pasting and the shortcut rely on its tools.

## Under the hood

```mermaid
flowchart LR
  mic[Microphone] --> cut[Cut into sections]
  cut --> stt[Local speech model]
  stt --> claude[Claude corrects spelling]
  claude --> check{Changed too much?}
  check -->|no| paste[Paste at the cursor]
  check -->|yes| raw[Use the original text]
  raw --> paste
```

Three findings that shaped the code:

- **Do not cut at every pause.** The graphics card model needs context for punctuation and capital letters. Cutting longer recordings at every pause raised its error rate, punctuation and capitals included, from 9.1 % to 15.8 %. Each model therefore brings its own cutting rule.
- **Silence at the edges matters.** The compressed (int8) version of Parakeet v3 made twice as many mistakes on tightly cut recordings: 12.0 % instead of 6.0 %. Adding 0.4 s of silence on both sides fixed it.
- **Quiet microphones break pause detection.** Quiet speech was taken for a pause, so sentences were cut in half. Pause detection now hears every recording at a normal level.

| Part | File |
|---|---|
| Speech models and their cutting rules | `src/selfwhisper/stt.py` |
| Recognition during the recording | `src/selfwhisper/live.py` |
| Cleanup and the check against rewriting | `src/selfwhisper/dictation.py`, `prompts.py` |
| Windows: tray app, voice tasks, meeting notes | `src/selfwhisper/app.py`, `agent.py`, `meeting.py` |
| Linux: service, glow, settings window | `src/selfwhisper/linux/` |

Run the tests with `uv run pytest -q`. Code comments are in German.

## License

[MIT](LICENSE). The speech models are downloaded separately and have their own licenses: Parakeet CC BY 4.0, Cohere Transcribe 2 Apache 2.0, Whisper MIT.
