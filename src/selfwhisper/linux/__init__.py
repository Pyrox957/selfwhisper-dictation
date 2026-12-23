"""Linux-Oberfläche (Hyprland/Omarchy): Hintergrunddienst, Leuchtrand und Einstellungsfenster.

`service` läuft in der venv; `glow` und `gui` sind eigene Prozesse mit dem System-Python (GTK4 kommt aus den
Systempaketen). Alle sprechen über einen Unix-Socket miteinander (`ipc`).
"""
