#!/bin/sh
# Removes everything fukugen installed, its saved sessions and settings included.
# Usage: uninstall.sh [--keep-data]    (also: fkg uninstall)

# Everything is inside main, because this script may delete the folder it is read from.
main() {
  P="$(cd "$(dirname "$0")" && pwd)"
  UUID=fukugen@fkg.local
  KEEP=
  case "$1" in
    "") ;;
    --keep-data) KEEP=1 ;;
    *) echo "usage: fkg uninstall [--keep-data]" >&2; exit 1 ;;
  esac
  has() { command -v "$1" >/dev/null 2>&1; }
  # disable SCHEMA KEY: take our entries out of a list setting
  disable() {
    CUR=$(gsettings get "$1" "$2" 2>/dev/null) || return 0
    case "$CUR" in *"$UUID"*) ;; *) return 0 ;; esac
    NEW=$(python3 -I -c 'import ast, sys
print([e for e in ast.literal_eval(sys.argv[1].replace("@as ", "")) if sys.argv[2] not in e])' "$CUR" "$UUID") \
      && gsettings set "$1" "$2" "$NEW"
  }
  systemctl --user disable --now fukugen.service 2>/dev/null
  rm -f ~/.config/systemd/user/fukugen.service
  systemctl --user daemon-reload
  has gnome-shell && disable org.gnome.shell enabled-extensions
  has cinnamon && disable org.cinnamon enabled-applets
  # Only links: a real folder here was not put there by install.sh.
  for link in ~/.local/bin/fukugen ~/.local/bin/fkg ~/.local/share/gnome-shell/extensions/$UUID \
      ~/.local/share/cinnamon/applets/$UUID; do
    [ -L "$link" ] && rm -f "$link"
  done
  rm -f ~/.config/autostart/fukugen-cinnamon.desktop
  for editor in code code-insiders codium cursor windsurf; do
    has "$editor" && "$editor" --uninstall-extension fukugen.fukugen-terminals >/dev/null 2>&1 \
      && echo "Terminal restore removed from $editor"
  done
  [ -n "$KEEP" ] || rm -rf ~/.local/state/fukugen ~/.config/fukugen
  # The copy made by remote-install.sh goes too. A clone stays where you put it.
  DEST="$HOME/.local/share/fukugen"
  [ -f "$DEST/daemon/fukugen.py" ] && [ ! -e "$DEST/.git" ] && rm -rf "$DEST"
  grep -qs 'fukugen\.zsh' "${ZDOTDIR:-$HOME}/.zshrc" && echo "Remove the fukugen.zsh line from your .zshrc."
  [ -d "$P/.git" ] && echo "Your clone at $P was left in place."
  if [ -n "$KEEP" ]; then echo "Uninstalled. Saved sessions and settings were kept."
  else echo "Uninstalled. Nothing of fukugen is left running; log out and back in to clear the panel menu."; fi
}

main "$@"
