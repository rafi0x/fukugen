#!/bin/sh
# Installs fukugen by symlinking this project into the places GNOME/systemd look.
set -e
P="$(cd "$(dirname "$0")" && pwd)"
UUID=fukugen@fkg.local
mkdir -p ~/.local/share/gnome-shell/extensions ~/.local/bin ~/.config/systemd/user
EXT="$P/extension/$UUID"
# GNOME 45 switched extensions to ES modules. Older versions (Ubuntu 22.04) get a converted copy.
GNOME=$(gnome-shell --version | sed 's/[^0-9]*\([0-9]*\).*/\1/')
if [ "$GNOME" -lt 45 ]; then
  "$P/extension/build-legacy.sh" "$P/build/$UUID"
  EXT="$P/build/$UUID"
fi
ln -sfn "$EXT" ~/.local/share/gnome-shell/extensions/$UUID
ln -sf "$P/bin/fukugen" ~/.local/bin/fukugen
chmod +x "$P/bin/fukugen" "$P/daemon/fukugen.py"
sed "s|%h/.local/lib/fukugen/fukugen.py|$P/daemon/fukugen.py|" "$P/systemd/fukugen.service" > ~/.config/systemd/user/fukugen.service
systemctl --user daemon-reload
systemctl --user enable fukugen.service
systemctl --user restart fukugen.service      # also moves a running daemon to the new code
# Wayland cannot hot-load a new extension: add it to the enabled list; it activates at next login.
CUR=$(gsettings get org.gnome.shell enabled-extensions)
case "$CUR" in
  *"$UUID"*) ;;
  "@as []"|"[]") gsettings set org.gnome.shell enabled-extensions "['$UUID']" ;;
  *) gsettings set org.gnome.shell enabled-extensions "${CUR%]}, '$UUID']" ;;
esac
# Companion extension that reopens terminals inside VS Code and its forks.
mkdir -p "$P/build"
python3 "$P/vscode/build-vsix.py" "$P/build/fukugen-terminals.vsix"
for editor in code code-insiders codium cursor windsurf; do
  command -v "$editor" >/dev/null 2>&1 || continue
  "$editor" --install-extension "$P/build/fukugen-terminals.vsix" --force >/dev/null 2>&1 \
    && echo "Terminal restore added to $editor" || echo "Could not add terminal restore to $editor"
done
echo "Installed. Log out and back in once to load the GNOME extension."
