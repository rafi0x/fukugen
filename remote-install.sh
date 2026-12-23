#!/bin/sh
# Installs or updates fukugen without a clone:
#   curl -fsSL https://raw.githubusercontent.com/rafi0x/fukugen/main/remote-install.sh | sh
# FUKUGEN_REF picks a branch, tag or commit (default: main).

# Everything is inside main, called on the last line, so a cut off download runs nothing.
main() {
  set -e
  REF="${FUKUGEN_REF:-main}"
  # install.sh symlinks into this folder, so it has to stay after the install.
  DEST="$HOME/.local/share/fukugen"
  command -v gnome-shell >/dev/null 2>&1 || command -v cinnamon >/dev/null 2>&1 \
    || { echo "fukugen needs GNOME or Cinnamon" >&2; exit 1; }
  if [ -e "$DEST" ] && [ ! -f "$DEST/daemon/fukugen.py" ]; then
    echo "$DEST exists and is not a fukugen install, leaving it alone" >&2
    exit 1
  fi
  TMP=$(mktemp -d)
  trap 'rm -rf "$TMP"' EXIT
  trap 'exit 1' INT TERM
  URL="https://github.com/rafi0x/fukugen/archive/$REF.tar.gz"
  echo "Downloading fukugen ($REF)"
  if command -v curl >/dev/null 2>&1; then
    curl -fsSL -o "$TMP/fukugen.tar.gz" "$URL"
  else
    wget -qO "$TMP/fukugen.tar.gz" "$URL"
  fi
  mkdir "$TMP/src"
  tar -xzf "$TMP/fukugen.tar.gz" -C "$TMP/src" --strip-components=1
  [ -f "$TMP/src/install.sh" ] || { echo "the download has no install.sh" >&2; exit 1; }
  # Replace the old copy whole, so files removed upstream do not linger.
  mkdir -p "$HOME/.local/share"
  rm -rf "$DEST"
  mv "$TMP/src" "$DEST"
  sh "$DEST/install.sh"
}

main
