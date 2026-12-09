#!/bin/sh
# Installs fukugen by symlinking this project into the places GNOME/systemd look.
set -e
P="$(cd "$(dirname "$0")" && pwd)"
UUID=fukugen@fkg.local
mkdir -p ~/.local/share/gnome-shell/extensions ~/.local/bin ~/.config/systemd/user
ln -sfn "$P/extension/$UUID" ~/.local/share/gnome-shell/extensions/$UUID
ln -sf "$P/bin/fukugen" ~/.local/bin/fukugen
chmod +x "$P/bin/fukugen" "$P/daemon/fukugen.py"
sed "s|%h/.local/lib/fukugen/fukugen.py|$P/daemon/fukugen.py|" "$P/systemd/fukugen.service" > ~/.config/systemd/user/fukugen.service
systemctl --user daemon-reload
systemctl --user enable --now fukugen.service
# Wayland cannot hot-load a new extension: add it to the enabled list; it activates at next login.
CUR=$(gsettings get org.gnome.shell enabled-extensions)
case "$CUR" in *"$UUID"*) ;; *) gsettings set org.gnome.shell enabled-extensions "$(echo "$CUR" | sed "s/\]$/, '$UUID']/; s/^@as \[\], /[/; s/^@as \[\]/['$UUID']/")" ;; esac
echo "Installed. Log out and back in once to load the GNOME extension."
