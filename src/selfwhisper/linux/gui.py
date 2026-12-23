"""Einstellungsfenster (GTK4/libadwaita, System-Python). Jede Änderung wirkt sofort; der Dienst speichert sie."""
from __future__ import annotations

import subprocess
import sys
import threading
from datetime import datetime
from pathlib import Path
from typing import Callable

import gi

gi.require_version("Gtk", "4.0")
gi.require_version("Adw", "1")
from gi.repository import Adw, Gio, GLib, Gtk  # noqa: E402

sys.path.insert(0, str(Path(__file__).resolve().parent))
import ipc  # noqa: E402

UNIT = "selfwhisper.service"
LANGUAGES = [("de", "Deutsch"), ("en", "Englisch"), ("fr", "Französisch"), ("es", "Spanisch"), ("it", "Italienisch"),
             ("auto", "Automatisch")]
STATES = {
    "loading": ("Sprachmodell lädt …", "Beim ersten Mal wird es heruntergeladen (0,7 bis 2,4 GB)."),
    "error": ("Sprachmodell-Fehler", ""),
    "idle": ("Bereit", ""),
    "arming": ("Mikrofon wird vorbereitet …", "Bluetooth-Kopfhörer brauchen dafür ein bis zwei Sekunden."),
    "recording": ("Ich höre zu …", "Text erscheint im fokussierten Fenster."),
    "processing": ("Verarbeite …", ""),
    "offline": ("Dienst läuft nicht", "Ohne den Hintergrunddienst funktioniert das Diktat nicht."),
}


def esc(text: str) -> str:
    return GLib.markup_escape_text(text)


class Window(Adw.ApplicationWindow):
    def __init__(self, app: Adw.Application) -> None:
        super().__init__(application=app, title="SelfWhisper", default_width=940, default_height=680)
        self.cfg: dict = {}
        self.filling = False  # Werte werden gerade gesetzt: keine Rückmeldung an den Dienst
        self.toasts = Adw.ToastOverlay()
        self.stack = Gtk.Stack(transition_type=Gtk.StackTransitionType.CROSSFADE)
        self.sidebar = Gtk.ListBox(css_classes=["navigation-sidebar"])
        self.content = Adw.NavigationPage(title="Übersicht")
        view = Adw.ToolbarView(content=self.stack)
        view.add_top_bar(Adw.HeaderBar())
        self.content.set_child(view)
        side = Adw.ToolbarView(content=self.sidebar)
        side.add_top_bar(Adw.HeaderBar())
        split = Adw.NavigationSplitView(content=self.content, min_sidebar_width=210, max_sidebar_width=230,
                                        sidebar=Adw.NavigationPage(title="SelfWhisper", child=side))
        self.toasts.set_child(split)
        self.set_content(self.toasts)
        self.loaders: dict[str, Callable[[], None]] = {}
        self.names: list[tuple[str, str]] = []
        for key, title, icon, build in (
            ("home", "Übersicht", "go-home-symbolic", self.page_home),
            ("dictation", "Diktat", "input-keyboard-symbolic", self.page_dictation),
            ("speech", "Spracherkennung", "audio-x-generic-symbolic", self.page_speech),
            ("audio", "Mikrofon und Ton", "audio-input-microphone-symbolic", self.page_audio),
            ("glow", "Leuchtrand", "display-brightness-symbolic", self.page_glow),
            ("vocab", "Wortliste", "accessories-dictionary-symbolic", self.page_vocab),
            ("history", "Verlauf", "document-open-recent-symbolic", self.page_history),
            ("system", "System", "emblem-system-symbolic", self.page_system),
        ):
            page = Adw.PreferencesPage()
            build(page)
            self.stack.add_named(page, key)
            box = Gtk.Box(spacing=12, margin_top=8, margin_bottom=8)
            box.append(Gtk.Image(icon_name=icon))
            box.append(Gtk.Label(label=title, xalign=0))
            self.sidebar.append(box)
            self.names.append((key, title))
        self.sidebar.connect("row-selected", self.on_page)
        self.sidebar.select_row(self.sidebar.get_row_at_index(0))
        self.show_state({"state": "offline"})
        threading.Thread(target=self.listen, daemon=True).start()

    # ---- Dienst ----------------------------------------------------------
    def toast(self, text: str) -> None:
        self.toasts.add_toast(Adw.Toast(title=esc(text), timeout=4))

    def call(self, cmd: str, **args) -> dict | None:
        try:
            return ipc.request(cmd, **args)
        except RuntimeError as e:
            self.toast(str(e))
        except OSError:
            self.toast("Der Dienst antwortet nicht")
        return None

    def save(self, key: str, value) -> bool:
        if self.filling:
            return True
        ok = self.call("set", values={key: value}) is not None
        if not ok:
            self.reload()  # abgelehnten Wert wieder durch den gültigen ersetzen
        return ok

    def listen(self) -> None:
        import time

        while True:
            try:
                for ev in ipc.events():
                    GLib.idle_add(self.on_event, ev)
            except (OSError, ValueError):
                pass
            GLib.idle_add(self.show_state, {"state": "offline"})
            time.sleep(1)

    def on_event(self, ev: dict) -> bool:
        if ev["ev"] == "state":
            if not self.cfg:
                self.reload()
            self.show_state(ev)
        elif ev["ev"] == "config":
            self.reload()
        elif ev["ev"] == "recent":
            self.load_recent()
        elif ev["ev"] == "level":
            self.meter.set_value(ev["v"])
        elif ev["ev"] == "flash" and ev["text"]:
            self.toast(ev["text"])
        return False

    def reload(self) -> None:
        reply = self.call("config")
        if reply is None:
            return
        self.cfg, self.cfg_path = reply["config"], reply["path"]
        self.filling = True
        try:
            for fill in self.loaders.values():
                fill()
        finally:
            self.filling = False
        self.load_recent()

    def on_page(self, _box, row) -> None:
        if row is None:
            return
        key, title = self.names[row.get_index()]
        self.stack.set_visible_child_name(key)
        self.content.set_title(title)
        if key == "history":
            self.load_history()
        elif key == "audio" and self.cfg:
            self.reload()  # inzwischen angeschlossene Mikrofone zeigen

    # ---- Bausteine -------------------------------------------------------
    @staticmethod
    def group(page, title: str = "", description: str = "") -> Adw.PreferencesGroup:
        g = Adw.PreferencesGroup(title=title, description=description)
        page.add(g)
        return g

    def value(self, key: str):
        section, name = key.split(".")
        return self.cfg[section][name]

    def switch(self, group, key: str, title: str, subtitle: str = "") -> Adw.SwitchRow:
        row = Adw.SwitchRow(title=title, subtitle=subtitle)
        row.connect("notify::active", lambda r, _p: self.save(key, r.get_active()))
        self.loaders[key] = lambda: row.set_active(self.value(key))
        group.add(row)
        return row

    def combo(self, group, key: str, title: str, options: Callable[[], list[tuple]], subtitle: str = "") -> Adw.ComboRow:
        """options liefert (Wert, Beschriftung); ein gespeicherter, unbekannter Wert wird als eigene Zeile gezeigt."""
        row = Adw.ComboRow(title=title, subtitle=subtitle)
        values: list = []

        def fill() -> None:
            opts = options()
            current = self.value(key)
            if current not in [v for v, _ in opts]:
                opts.append((current, str(current)))
            values[:] = [v for v, _ in opts]
            row.set_model(Gtk.StringList.new([label for _, label in opts]))
            row.set_selected(values.index(current))

        row.connect("notify::selected", lambda r, _p: values and r.get_selected() < len(values)
                    and not self.filling and self.save(key, values[r.get_selected()]))
        self.loaders[key] = fill
        group.add(row)
        return row

    # ---- Seiten ------------------------------------------------------------
    def page_home(self, page) -> None:
        g = self.group(page)
        box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=10, margin_top=12, margin_bottom=12)
        self.state_label = Gtk.Label(css_classes=["title-1"])
        self.state_hint = Gtk.Label(css_classes=["dim-label"], wrap=True, justify=Gtk.Justification.CENTER)
        self.meter = Gtk.LevelBar(min_value=0, max_value=1, width_request=260, halign=Gtk.Align.CENTER)
        self.start_button = Gtk.Button(label="Dienst starten", halign=Gtk.Align.CENTER, css_classes=["suggested-action", "pill"])
        self.start_button.connect("clicked", lambda _b: self.systemctl("start"))
        for w in (self.state_label, self.state_hint, self.meter, self.start_button):
            box.append(w)
        g.add(box)
        self.recent_group = self.group(page, "Letzte Diktate", "Nur im Arbeitsspeicher, nach einem Neustart weg.")
        self.recent_rows: list[Gtk.Widget] = []

    def show_state(self, ev: dict) -> bool:
        state = ev["state"]
        title, hint = STATES[state]
        if state == "processing" and ev.get("phase"):
            title = ev["phase"]
        if state == "error":
            hint = ev.get("error") or ""
        if state == "idle" and self.cfg:
            key = self.cfg["hotkeys"]["dictation"]
            hint = (f"{key} halten und sprechen, oder kurz antippen und zum Beenden noch einmal drücken." if key
                    else "Kein Tastenkürzel gesetzt (Seite „Diktat“).")
        self.state_label.set_label(title)
        self.state_hint.set_label(hint)
        self.meter.set_visible(state == "recording")
        self.start_button.set_visible(state == "offline")
        if state == "offline":
            self.cfg = {}
        return False

    def text_row(self, text: str, when: str, extra: str = "") -> Adw.ActionRow:
        try:
            when = datetime.fromisoformat(when).strftime("%d.%m. %H:%M")
        except ValueError:
            pass
        row = Adw.ActionRow(title=esc(text or "(nichts erkannt)"), subtitle=esc(" · ".join(x for x in (when, extra) if x)),
                            title_lines=4, title_selectable=True)
        copy = Gtk.Button(icon_name="edit-copy-symbolic", tooltip_text="Kopieren", valign=Gtk.Align.CENTER, css_classes=["flat"])
        copy.connect("clicked", lambda _b: self.call("copy", text=text) is not None and self.toast("Kopiert"))
        row.add_suffix(copy)
        return row

    @staticmethod
    def replace(group, rows: list, new: list) -> None:
        for r in rows:
            group.remove(r)
        rows[:] = new
        for r in new:
            group.add(r)

    def load_recent(self) -> None:
        reply = self.call("recent")
        if reply is None:
            return
        rows = [self.text_row(e["final"], e["ts"]) for e in reply["recent"]]
        self.replace(self.recent_group, self.recent_rows, rows or [Adw.ActionRow(title="Noch keine Diktate")])

    def page_dictation(self, page) -> None:
        g = self.group(page, "Bedienung")
        entry = Adw.EntryRow(title="Tastenkürzel (z. B. ctrl+shift+space, win+f9, f8)", show_apply_button=True)
        entry.connect("apply", lambda r: self.save("hotkeys.dictation", r.get_text().strip().lower())
                      and self.toast("Tastenkürzel übernommen"))
        self.loaders["hotkeys.dictation"] = lambda: entry.set_text(self.value("hotkeys.dictation"))
        g.add(entry)
        self.combo(g, "hotkeys.dictation_mode", "Verhalten",
                   lambda: [("push_to_talk", "Halten oder antippen"), ("toggle", "Nur antippen (an/aus)")])
        g = self.group(page, "Nachbearbeitung mit Claude",
                       "Die Aufnahme bleibt immer auf diesem Rechner. Ist die Nachbearbeitung an, geht der erkannte Text an "
                       "Claude. Für Vertrauliches ausschalten: Dann verlässt nichts den Rechner.")
        self.switch(g, "dictation.cleanup", "Nachbearbeitung", "Korrigiert Schreibweisen und Fachbegriffe, dauert etwa 1 Sekunde")
        self.combo(g, "dictation.style", "Stil", lambda: [("literal", "Wörtlich"), ("smooth", "Geglättet (ohne Ähms und Abbrüche)")])
        self.combo(g, "dictation.model", "Modell", lambda: [(m, m) for m in self.cfg["claude"]["models"]])

    def page_speech(self, page) -> None:
        g = self.group(page, "Sprachmodell", "Läuft lokal auf diesem Rechner. Ein neues Modell wird beim ersten Mal heruntergeladen.")
        row = Adw.ComboRow(title="Modell")
        g.add(row)

        def fill() -> None:
            presets, stt = self.cfg["stt_presets"], self.cfg["stt"]
            row.set_model(Gtk.StringList.new([p["label"] for p in presets]))
            hit = [i for i, p in enumerate(presets) if (p["model"], p["quantization"]) == (stt["model"], stt["quantization"])]
            row.set_selected(hit[0] if hit else Gtk.INVALID_LIST_POSITION)

        def changed(r, _p) -> None:
            i = r.get_selected()
            if self.filling or i >= len(self.cfg["stt_presets"]):
                return
            p = self.cfg["stt_presets"][i]
            self.call("set", values={f"stt.{k}": p[k] for k in ("backend", "model", "quantization", "compute_type")})

        row.connect("notify::selected", changed)
        self.loaders["stt"] = fill
        self.combo(g, "general.language", "Sprache", lambda: list(LANGUAGES), "Für Cohere und Whisper; Parakeet erkennt die Sprache selbst")
        self.switch(g, "dictation.streaming", "Schon beim Sprechen erkennen", "Verkürzt die Wartezeit bei langen Diktaten")

    def page_audio(self, page) -> None:
        g = self.group(page, "Mikrofon")

        def mics() -> list[tuple]:
            reply = self.call("mics") or {"mics": []}
            default = next((m["label"] for m in reply["mics"] if m["default"]), "keins")
            return [("", f"Standard ({default})")] + [
                (m["name"], m["label"] + ("" if m["available"] else " – nicht eingesteckt")) for m in reply["mics"]]

        self.combo(g, "audio.mic", "Eingang", mics, "Bluetooth-Kopfhörer wechseln beim Diktieren kurz in den Anrufmodus")
        g = self.group(page, "Während der Aufnahme")
        self.switch(g, "linux.pause_media", "Musik und Videos anhalten", "Laufen danach von selbst weiter")
        self.switch(g, "linux.sounds", "Töne", "Kurzer Ton, sobald das Mikrofon wirklich aufnimmt, und am Ende")

    def page_glow(self, page) -> None:
        g = self.group(page, "Leuchtrand", "Grau: Mikrofon wird vorbereitet · Violett: nimmt auf, pulsiert mit der Stimme · "
                       "Orange: verarbeitet · Grün: eingefügt · Rot: Fehler")
        self.combo(g, "linux.glow", "Wo", lambda: [("window", "Um das Fenster, in das diktiert wird"),
                                                    ("screen", "Um den ganzen Bildschirm"), ("off", "Aus")])
        row = Adw.SpinRow.new_with_range(20, 100, 10)
        row.set_title("Helligkeit in Prozent")
        row.connect("notify::value", lambda r, _p: self.save("linux.glow_strength", int(r.get_value())))
        self.loaders["linux.glow_strength"] = lambda: row.set_value(self.value("linux.glow_strength"))
        g.add(row)

    def page_vocab(self, page) -> None:
        g = self.group(page, "Neuer Begriff", "Namen und Fachbegriffe in der richtigen Schreibweise. Die Nachbearbeitung setzt sie "
                       "ein, wenn etwas ähnlich Klingendes erkannt wurde.")
        entry = Adw.EntryRow(title="Begriff", show_apply_button=True)
        g.add(entry)
        group, rows = self.group(page, "Wortliste"), []

        def store(words: list[str]) -> None:
            self.save("general.vocabulary", words)

        def add(r) -> None:
            word = r.get_text().strip()
            words = self.value("general.vocabulary")
            if word and word not in words:
                store([word, *words])
            r.set_text("")

        entry.connect("apply", add)

        def fill() -> None:
            new = []
            for word in self.value("general.vocabulary"):
                row = Adw.ActionRow(title=esc(word))
                b = Gtk.Button(icon_name="user-trash-symbolic", tooltip_text="Entfernen", valign=Gtk.Align.CENTER, css_classes=["flat"])
                b.connect("clicked", lambda _b, w=word: store([x for x in self.value("general.vocabulary") if x != w]))
                row.add_suffix(b)
                new.append(row)
            self.replace(group, rows, new)

        self.loaders["general.vocabulary"] = fill

    def page_history(self, page) -> None:
        g = self.group(page, "Diktat-Verlauf", "Speichert Aufnahme und Text jedes Diktats im Klartext auf diesem Rechner. "
                       "Hilfreich zur Fehlersuche, sonst besser aus.")
        self.switch(g, "dictation.history", "Diktate speichern")
        folder = Adw.ActionRow(title="Ordner öffnen", activatable=True)
        folder.add_suffix(Gtk.Image(icon_name="folder-open-symbolic"))
        folder.connect("activated", self.open_history)
        g.add(folder)
        self.history_group, self.history_rows = self.group(page, "Gespeicherte Diktate"), []

    def open_history(self, _row) -> None:
        reply = self.call("history")
        if reply:
            Path(reply["folder"]).mkdir(parents=True, exist_ok=True)
            Gio.AppInfo.launch_default_for_uri(Path(reply["folder"]).as_uri())

    def load_history(self) -> None:
        reply = self.call("history")
        if reply is None:
            return
        rows = [self.text_row(e["final"], e["ts"], f"{e['rec_s']} s") for e in reply["history"][:100]]
        self.replace(self.history_group, self.history_rows, rows or [Adw.ActionRow(title="Nichts gespeichert")])

    def systemctl(self, *args: str) -> None:
        r = subprocess.run(["systemctl", "--user", *args, UNIT], capture_output=True, text=True)
        if r.returncode:
            self.toast(r.stderr.strip() or "systemctl fehlgeschlagen")

    def page_system(self, page) -> None:
        g = self.group(page, "Dienst")
        auto = Adw.SwitchRow(title="Beim Anmelden starten")
        auto.set_active(subprocess.run(["systemctl", "--user", "is-enabled", "-q", UNIT], capture_output=True).returncode == 0)
        auto.connect("notify::active", lambda r, _p: self.systemctl("enable" if r.get_active() else "disable"))
        g.add(auto)
        restart = Adw.ActionRow(title="Dienst neu starten", activatable=True)
        restart.add_suffix(Gtk.Image(icon_name="view-refresh-symbolic"))
        restart.connect("activated", lambda _r: self.systemctl("restart"))
        g.add(restart)
        log = Adw.ActionRow(title="Protokoll anzeigen", subtitle="Zeiten, Pegel und Fehler, keine diktierten Texte", activatable=True)
        log.add_suffix(Gtk.Image(icon_name="go-next-symbolic"))
        log.connect("activated", self.show_log)
        g.add(log)

    def show_log(self, _row) -> None:
        reply = self.call("log")
        if reply is None:
            return
        text = Gtk.TextView(editable=False, monospace=True, left_margin=12, right_margin=12, top_margin=12, bottom_margin=12)
        text.get_buffer().set_text(reply["log"])
        view = Adw.ToolbarView(content=Gtk.ScrolledWindow(child=text, vexpand=True))
        view.add_top_bar(Adw.HeaderBar())
        Adw.Dialog(title="Protokoll", child=view, content_width=860, content_height=520).present(self)


def main() -> None:
    app = Adw.Application(application_id="de.selfwhisper.App")
    app.connect("activate", lambda a: (a.get_active_window() or Window(a)).present())
    app.run([])


if __name__ == "__main__":
    main()
