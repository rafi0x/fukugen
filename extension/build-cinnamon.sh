#!/bin/sh
# Builds the Cinnamon applet from the GNOME extension and cinnamon/adapter.js. Usage: build-cinnamon.sh OUTPUT_DIR
set -e
HERE="$(cd "$(dirname "$0")" && pwd)"
SRC="$HERE/fukugen@fkg.local"
mkdir -p "$1"
cp -r "$SRC/icons" "$SRC/stylesheet.css" "$1/"
cp "$HERE/cinnamon/metadata.json" "$1/"
{
  cat "$HERE/cinnamon/adapter.js"
  sed -E -e '/^import /d' -e 's/^export default class/class/' "$SRC/extension.js"
} > "$1/applet.js"
if grep -nE '^(import|export) ' "$1/applet.js"; then
  echo "build-cinnamon.sh: the lines above were not converted" >&2
  exit 1
fi
