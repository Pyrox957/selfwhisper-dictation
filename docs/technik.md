# Technik und Messungen

Ergänzt die [Startseite](../README.md) um Aufbau, Messwerte und Fehlersuche.

## Aufbau unter Linux

`./setup.sh` richtet alles ohne sudo ein: venv, Dienst `selfwhisper.service`, Befehl `selfwhisper`, Eintrag im
App-Launcher und das Tastenkürzel. Unter Linux gibt es nur das Diktat; Agent und Meeting sind nicht portiert.

- `linux/service.py`: Hintergrunddienst in der venv. Nutzt Erkennung, Live-Schnitt und Nachbearbeitung unverändert.
- `linux/glow.py`: Leuchtrand um das fokussierte Fenster (Layer-Shell), eigener Prozess mit dem System-Python.
- `linux/gui.py`: Einstellungsfenster (GTK4/libadwaita). `linux/ipc.py`: JSON-Zeilen über `$XDG_RUNTIME_DIR/selfwhisper.sock`.
- `linux/audio.py`, `linux/desktop.py`: Aufnahme (PipeWire), Einfügen, Musikpause (MPRIS), Töne, Tastenkürzel.

## Aufbau unter Windows

Der erste Start legt die `config.toml` aus der Vorlage an (`DEFAULT_CONFIG_TOML` in `config.py`, samt Beispiel-Wortliste)
und lädt das Sprachmodell. Der Agent arbeitet im Obsidian-Vault aus `[agent] vault` und liest dort die `AGENTS.md`. Fehlt
der Vault, läuft das Diktat trotzdem; der Agent meldet „Vault nicht gefunden“, Meeting-Notizen landen im Meeting-Ordner.
Meeting-Notizen folgen der Vorlage aus `[meeting] template` oder, wenn die Datei fehlt, der eingebauten.

Python 3.11 liest `.pth`-Dateien in der ANSI-Codepage. Enthält der Projektpfad Umlaute, funktioniert die übliche
editierbare Installation deshalb nicht; `setup.cmd` schreibt stattdessen eine `.pth` mit relativem Pfad. Nach jedem
Neuanlegen der venv muss es erneut laufen.

## Orte

| Was | Linux | Windows |
|---|---|---|
| Konfiguration | `~/.config/selfwhisper/config.toml` | `%APPDATA%\SelfWhisper\config.toml` |
| Log | `~/.local/share/selfwhisper/logs/selfwhisper.log` | `%LOCALAPPDATA%\SelfWhisper\logs\selfwhisper.log` |
| Sprachmodelle | `~/.local/share/selfwhisper/models` | `C:\ProgramData\SelfWhisper\models` |
| Diktat-Protokoll (optional) | `~/.local/share/selfwhisper/history` | `%LOCALAPPDATA%\SelfWhisper\history` |
| Meeting-Protokolle | – | `Documents\SelfWhisper\Meetings` |

Kommentare in der `config.toml` bleiben beim Speichern erhalten. Der Modellordner unter Windows hat absichtlich einen
ASCII-Pfad: Ordner mit Umlauten machen CTranslate2 Probleme. Nach Codeänderungen den Dienst neu starten
(`systemctl --user restart selfwhisper`), unter Windows die App über Tray › Beenden schließen und neu öffnen.

## Spracherkennung

Das Standardmodell läuft auf dem Prozessor. Gemessen wurde es auf einem Laptop mit i7-10510U, mit 160 deutschen Clips
der FLEURS-Validierung (3 064 Referenzwörter, vorgelesene Sätze). Echte Diktate mit Fachbegriffen und Raummikrofon sind
schwieriger; die Rangfolge der Modelle sollte aber gelten.

| Preset (`[[stt_presets]]`) | Wortfehler | Rechenzeit (RTF) | RAM |
|---|---|---|---|
| Parakeet v3, int8 (istupakov-Export) | 6,4 % | ≈ 0,11 | 1,0 GB |
| Parakeet v3, fp32 (`quantization = ""`) | 5,3 % | ≈ 0,40 | 2,8 GB |
| **Parakeet Ultra, int8** (Standard der Vorlage) | **4,7 %** | ≈ 0,22 | 1,1 GB |

Mit Grafikkarte ist **Cohere Transcribe 2** (Q8_0, 2,4 GB, `backend = "transcribe-cpp"`) genauer und schneller. Gemessen
auf 80 deutschen FLEURS-Clips (17 Minuten) mit i7-4790 und Radeon RX 5700 XT über Vulkan. „Headset“ sind dieselben Clips
durch den Bluetooth-Sprachcodec mSBC mit Rauschen (12 dB Abstand), „samt Satzzeichen“ zählt auch Groß-/Kleinschreibung
und Satzzeichen.

| Modell | Wortfehler | Headset | Headset samt Satzzeichen | Rechenzeit (RTF) |
|---|---|---|---|---|
| Parakeet Ultra, int8 (Prozessor) | 4,8 % | 5,4 % | 8,7 % | ≈ 0,26 |
| Whisper large-v3, Q8_0 (Grafikkarte) | 3,9 % | 4,6 % | 8,4 % | ≈ 0,08 |
| **Cohere Transcribe 2, Q8_0** (Grafikkarte) | **3,0 %** | **2,8 %** | **5,7 %** | ≈ 0,03 |

Dieses Modell braucht den Zusammenhang: Schneidet die Live-Erkennung an jeder Sprechpause, steigt die Abweichung samt
Satzzeichen auf längeren Aufnahmen von 9,1 % auf 15,8 %. `TranscribeCppStt.cut_policy` schneidet deshalb erst ab 25 s;
kürzere Diktate gehen als Ganzes ans Modell. Ohne passende Grafikkarte rechnet es auf dem Prozessor und ist dort für
Diktate zu langsam (RTF ≈ 3,5 auf dem i7-4790).

Drei Befunde zu Parakeet stecken im Code:

- **Der istupakov-int8-Export reagiert stark auf eng geschnittene Aufnahmen.** Ohne Rand vor und hinter der Sprache
  (Push-to-Talk, VAD-Segmente) steigt der Wortfehler von 6,0 % auf 12,0 %. `stt.pad_edges` setzt deshalb 0,4 s digitale
  Stille an beide Enden; Rauschen mit −50 dB wäre schlechter (8,6 %), eine Seite allein lässt 8–9 % übrig.
  Parakeet Ultra zeigt den Effekt nicht (4,6 % ohne, 4,8 % mit Polster) und wird nicht gepolstert (`pad_edges` im Katalog).
- **Lange Aufnahmen werden zerlegt** (`segmenter.split_for_asr`, höchstens 19 s je Stück). Eine einzige Runde über
  45–60 s verliert mit dem istupakov-int8 6,6 % der Wörter; mit der Zerlegung entspricht das Ergebnis dem von Einzelclips.
- **Ein leises Mikrofon zerschneidet das Diktat.** Die Pausenerkennung (webrtcvad) überhört leise Sprache und meldet
  Pausen mitten im Satz. Dort wird geschnitten, und jedes Stück geht ohne Zusammenhang ans Modell.
  `segmenter.webrtc_is_speech` hört deshalb jede Aufnahme so, als wäre sie auf −3 dBFS ausgesteuert, und
  `stt.raise_level` hebt leise Stücke vor der Erkennung auf denselben Pegel. Auf 58 eigenen Aufnahmen vom
  Laptop-Mikrofon (Sprache um −32 dBFS) sinkt die Zahl der Abschnitte von 189 auf 146 und die Abweichung vom
  Transkript eines Cloud-Dienstes, der dieselben Aufnahmen erkannt hat, mit Parakeet Ultra von 19,4 % auf 16,9 %,
  mit Parakeet v3 int8 von 30,8 % auf 27,0 %. Fast der ganze Gewinn kommt von den Schnitten. Das Anheben vor dem Modell
  zählt erst bei noch leiseren Aufnahmen (12 dB leiser: Ultra 21,0 % ohne, 19,5 % mit).

Modelle und ihre Download-Dateien stehen in `onnx_models.CATALOG`. `ensure_files` lädt fehlende Dateien selbst nach,
weil onnx-asr bei vorhandenem Zielordner auf „offline“ schaltet und z. B. fp32-Gewichte neben vorhandenem int8 sonst nicht holt.
Ein Preset-Wechsel im Tray lädt das Modell neu (beim ersten Mal mit Download, Ultra ≈ 650 MB).

Gegen ein deutsches Feintuning (`primeline/parakeet-primeline`) spricht, dass es auf denselben Clips nicht besser war
(6,0 % gegen 5,3 % beim fp32-Original), Schweizer Rechtschreibung („grösste“, „einschliesst“) ausgibt und `<unk>` schreibt.

## Nachbearbeitung

Ein Claude-Prozess wird beim Tastendruck gestartet (bootet, während du sprichst) und bekommt den Rohtext. Es gibt zwei
Stile (Tray › Diktat-Stil, `[dictation] style`):

- **Wörtlich** (`literal`, Standard): korrigiert nur Schreibweisen, also Namen und Fachbegriffe (Wortliste
  `[general] vocabulary`), Rechtschreibung, Groß-/Kleinschreibung und Satzzeichen. Wortwahl, Satzbau, Füllwörter und
  Wiederholungen bleiben stehen, Absätze kommen nicht dazu.
- **Geglättet** (`smooth`): nimmt zusätzlich Füllwörter, Wiederholungen, Abbrüche und Floskeln heraus, wendet
  Selbstkorrekturen an („um drei, nein, um vier“) und setzt gesprochene Formatierung um („neuer Absatz“).

Weicht die Antwort zu stark vom Rohtext ab, wird der Rohtext eingefügt (`cleanup=verworfen` im Log). Gezählt werden
geänderte Buchstaben (`dictation.deviation`); Leerzeichen, Bindestriche, Groß-/Kleinschreibung und Satzzeichen zählen
nicht. Erlaubt sind 5 Buchstaben plus 3 % des Rohtexts: genug für korrigierte Begriffe („olama“ → „Ollama“ ist ein
Buchstabe), zu wenig für umformulierte, gekürzte oder ergänzte Sätze. Im Stil „Geglättet“ ist Streichen frei, dort
zählt nur neuer Text.

Gemessen mit Haiku an eigenen Diktaten (Dezember 2026):

| | früherer Prompt | „Wörtlich“ |
|---|---|---|
| 273 schon gute Rohtexte: Diktate mit geänderten Wörtern | 36 % | 15 % |
| Diktate ab 80 Wörtern mit geänderten Wörtern | 66 % | 17 % |
| Diktate ab 80 Wörtern mit Absätzen, die niemand diktiert hat | 46 % | 0 % |
| geänderte Wörter insgesamt | 4,6 % | 0,8 % |
| 58 Aufnahmen, Parakeet Ultra: Abweichung vom Cloud-Transkript durch die Nachbearbeitung | +1,2 Punkte | −0,3 Punkte |
| einzelne Eingriffe Richtung Referenz / weg davon | 22 / 36 | 10 / 4 |

Die Eingriffe von „Wörtlich“ sind fast nur Begriffe (Cloud → Claude, olama → Ollama, superbase → Supabase). Selten
streicht Haiku trotzdem ein einzelnes Wort oder setzt einen Begriff der Wortliste ein, der nicht gemeint war.

Diktate, die selbst wie eine Anweisung klingen („Übersetze ins Englische: …“), führt Haiku gelegentlich aus oder kürzt
sie um den Anweisungsteil: in 16 Testfällen, je zweimal, bei 6 von 32 mit „Wörtlich“ und bei 12 von 32 mit dem früheren
Prompt. Die Abweichungsprüfung hat alle diese Antworten verworfen; eingefügt wurde der Rohtext.

Sonnet (Tray › Diktat-Nachbearbeitung) braucht etwa 1 s länger (Median 2,2 s gegen 1,2 s) und ist mit „Wörtlich“ nicht
gemessen.

Fällt die Nachbearbeitung aus (Anmeldung abgelaufen, CLI-Fehler), wird der Rohtext eingefügt und ein Hinweis angezeigt, der
auch im Log steht. Parallel laufende Claude-Sitzungen können `.claude.json` kurz unlesbar machen („configuration file is
corrupted … Unexpected EOF“); das trat bei vier gleichzeitigen Starts einmal in rund 530 Starts auf, die Datei selbst
blieb unversehrt.

## Fehlersuche

Jedes Diktat schreibt eine Zeile ins Log:

```
dictation rec=5.8s stt=0.78s llm=1.33s paste=0.31s words=11->11 cleanup=ok diff=2/61 live=0/1 rest=5.8s peak=-9dB speech=-27dB onset=120ms tail=860ms mic="Mikrofonarray (Intel® Smart Sound Technologie)"
```

- `words=a->b`: Wörter im Rohtext und im eingefügten Text.
- `cleanup`: `ok` = Nachbearbeitung übernommen; `verworfen` = sie wich zu stark ab, Rohtext eingefügt; `FEHLER` = sie
  fiel aus, Rohtext eingefügt (der Grund steht als `Hinweis:` direkt davor); `aus` = ausgeschaltet.
- `diff=a/b`: Von b Buchstaben des Rohtexts hat die Nachbearbeitung a geändert.
- `live=a/b rest=…`: b Abschnitte gingen ans Sprachmodell, a davon schon während der Aufnahme; `rest` ist der Teil, der
  erst nach dem Loslassen erkannt wurde.
- `speech`: Pegel der Sprache (üblich −20 bis −30 dBFS; deutlich darunter = Mikrofon zu leise oder zu weit weg).
- `onset`/`tail`: Zeit bis zum ersten Laut und Stille am Ende. Nahe 0 heißt: Wortanfang oder -ende kann abgeschnitten sein.
- `mic`: das Mikrofon, das aufgenommen hat. Mit `[audio] mic = ""` ist das das Windows-Standardgerät, also auch ein
  Headset, sobald es verbunden ist.

Um Fehler dem Erkenner oder der Nachbearbeitung zuzuordnen, hilft das **Diktat-Protokoll** (Tray › „Diktate
protokollieren“ oder `[dictation] history = true`): Pro Diktat eine WAV-Datei und eine Zeile in `history.jsonl` mit Roh-
und Endtext, einer verworfenen Antwort der Nachbearbeitung, Zeiten, Pegeln und Mikrofon. Es speichert gesprochene
Inhalte im Klartext auf dem Rechner (nur die letzten `history_keep`) und ist standardmäßig aus. Mit den WAV-Dateien
lassen sich andere Modelle auf demselben Audio vergleichen.

## Tests

`uv run pytest -q`. Der Mikrofon-Test (`tests/test_audio.py`) läuft nur unter Windows. Er nimmt dreimal mit dem echten
Standardmikrofon auf und wird übersprungen, wenn keines vorhanden ist.

## Hinweise

- Nie `taskkill /IM claude.exe` zum Aufräumen: das beendet auch die eigenen Claude-Code-Sitzungen. Nur selbst gestartete PIDs beenden.
- Meeting-Aufnahmen brauchen die Einwilligung der Beteiligten (§ 201 StGB).
- Nur eine Instanz läuft (Mutex); ein zweiter Start beendet sich sofort und schreibt „already running“ ins Log.
