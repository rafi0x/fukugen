#!/bin/sh
# Installs fukugen by symlinking this project into the places GNOME, Cinnamon and systemd look.
set -e
P="$(cd "$(dirname "$0")" && pwd)"
UUID=fukugen@fkg.local
has() { command -v "$1" >/dev/null 2>&1; }
has gnome-shell || has cinnamon || { echo "fukugen needs GNOME or Cinnamon" >&2; exit 1; }
# enable SCHEMA KEY ENTRY: add the entry to a list setting, unless our id is already in it
enable() {
  CUR=$(gsettings get "$1" "$2")
  case "$CUR" in
    *"$UUID"*) return 1 ;;
    "@as []"|"[]") gsettings set "$1" "$2" "['$3']" ;;
    *) gsettings set "$1" "$2" "${CUR%]}, '$3']" ;;
  esac
}
mkdir -p ~/.local/bin ~/.config/systemd/user
ln -sf "$P/bin/fkg" ~/.local/bin/fkg
[ -L ~/.local/bin/fukugen ] && rm ~/.local/bin/fukugen   # the CLI's old name
chmod +x "$P/bin/fkg" "$P/daemon/fukugen.py"
sed "s|%h/.local/lib/fukugen/fukugen.py|$P/daemon/fukugen.py|" "$P/systemd/fukugen.service" > ~/.config/systemd/user/fukugen.service
systemctl --user daemon-reload
systemctl --user enable fukugen.service
systemctl --user restart fukugen.service      # also moves a running daemon to the new code
if has gnome-shell; then
  EXT="$P/extension/$UUID"
  # GNOME 45 switched extensions to ES modules. Older versions (Ubuntu 22.04) get a converted copy.
  GNOME=$(gnome-shell --version | sed 's/[^0-9]*\([0-9]*\).*/\1/')
  if [ "$GNOME" -lt 45 ]; then
    "$P/extension/build-legacy.sh" "$P/build/$UUID"
    EXT="$P/build/$UUID"
  fi
  mkdir -p ~/.local/share/gnome-shell/extensions
  ln -sfn "$EXT" ~/.local/share/gnome-shell/extensions/$UUID
  # Wayland cannot hot-load a new extension: add it to the enabled list; it activates at next login.
  enable org.gnome.shell enabled-extensions "$UUID" || true
fi
if has cinnamon; then
  "$P/extension/build-cinnamon.sh" "$P/build/cinnamon/$UUID"
  mkdir -p ~/.local/share/cinnamon/applets ~/.config/autostart
  ln -sfn "$P/build/cinnamon/$UUID" ~/.local/share/cinnamon/applets/$UUID
  # Cinnamon does not start graphical-session.target, which starts the service on GNOME.
  cp "$P/systemd/fukugen-cinnamon.desktop" ~/.config/autostart/
  ID=$(gsettings get org.cinnamon next-applet-id)
  PANEL=$(gsettings get org.cinnamon panels-enabled | sed "s/[^0-9]*\([0-9]*\).*/\1/")
  if enable org.cinnamon enabled-applets "panel${PANEL:-1}:right:0:$UUID:$ID"; then
    gsettings set org.cinnamon next-applet-id $((ID + 1))
  fi
fi
# Companion extension that reopens terminals inside VS Code and its forks.
mkdir -p "$P/build"
python3 "$P/vscode/build-vsix.py" "$P/build/fukugen-terminals.vsix"
for editor in code code-insiders codium cursor windsurf; do
  has "$editor" || continue
  "$editor" --install-extension "$P/build/fukugen-terminals.vsix" --force >/dev/null 2>&1 \
    && echo "Terminal restore added to $editor" || echo "Could not add terminal restore to $editor"
done
echo "Installed and running: open apps and terminals are being recorded now."
echo "Log out and back in once to get the panel menu and window positions."
