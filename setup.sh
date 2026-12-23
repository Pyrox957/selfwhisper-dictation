#!/bin/bash
# Richtet SelfWhisper unter Omarchy/Hyprland für diesen Benutzer ein. Wiederholbar; braucht kein sudo.
set -euo pipefail
cd "$(dirname "$(readlink -f "$0")")"

for c in uv parec wl-copy hyprctl busctl pw-play notify-send; do
  command -v "$c" >/dev/null || { echo "Fehlt: $c" >&2; exit 1; }
done
/usr/bin/python3 -c 'import gi, cairo; gi.require_version("Adw","1"); gi.require_version("Gtk4LayerShell","1.0")' ||
  { echo "Fehlt: sudo pacman -S python-gobject python-cairo libadwaita gtk4-layer-shell" >&2; exit 1; }

uv sync
chmod +x packaging/selfwhisper packaging/omarchy-dictation-selfwhisper
data=${XDG_DATA_HOME:-$HOME/.local/share}
mkdir -p ~/.local/bin ~/.config/systemd/user "$data/applications" "$data/icons/hicolor/scalable/apps"
ln -sfn "$PWD/packaging/selfwhisper" ~/.local/bin/selfwhisper
ln -sfn "$PWD/packaging/omarchy-dictation-selfwhisper" ~/.local/bin/omarchy-dictation-selfwhisper
cp packaging/selfwhisper.service ~/.config/systemd/user/
cp packaging/de.selfwhisper.App.desktop "$data/applications/"
cp packaging/selfwhisper.svg "$data/icons/hicolor/scalable/apps/"
gtk-update-icon-cache -qtf "$data/icons/hicolor" 2>/dev/null || true
update-desktop-database "$data/applications" 2>/dev/null || true

# Der Dienst schreibt das Kürzel in selfwhisper.lua; bindings.lua muss die Datei nur laden.
bindings=~/.config/hypr/bindings.lua
if ! grep -q 'selfwhisper.lua' "$bindings"; then
  cp "$bindings" "$bindings.bak.$(date +%s)"
  printf '\n-- SelfWhisper: Tastenkürzel (Datei wird vom Dienst geschrieben)\npcall(dofile, os.getenv("HOME") .. "/.config/hypr/selfwhisper.lua")\n' >>"$bindings"
fi

systemctl --user daemon-reload
systemctl --user enable selfwhisper.service
systemctl --user restart selfwhisper.service
echo "Fertig. Einstellungen: selfwhisper (oder im App-Launcher)."
echo "Als Omarchy-Diktat festlegen (AltGr halten): omarchy-dictation-use selfwhisper && hyprctl reload"
